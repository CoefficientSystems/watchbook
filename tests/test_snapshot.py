"""The YAML snapshot and restore: byte-for-byte round trips, one-line
diffs, and a restore that refuses a broken snapshot before touching the store."""

import difflib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from watchbook.cli import app
from watchbook.cli.output import Exit
from watchbook.core import errors, lint_register
from watchbook.io.snapshot import (
    MANIFEST,
    SnapshotError,
    SnapshotInvalid,
    read_snapshot,
    restore,
    snapshot_after_export,
    write_snapshot,
)
from watchbook.schema import Project, load_project, read_yaml
from watchbook.schema.codes import CODES
from watchbook.store import RegisterNotEmpty, Store, open_store

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
TABLES = ["frameworks", "licences", "releases"]
START = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
runner = CliRunner()


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def new_project(folder: Path, config: str | None = None) -> Project:
    """A copy of the example project, with no store yet."""
    shutil.copytree(
        EXAMPLE, folder, ignore=shutil.ignore_patterns("data", "fixtures", "*.xlsx", "__pycache__")
    )
    if config is not None:
        (folder / "watchbook.yaml").write_text(config)
    return load_project(folder)


def example_records() -> list[tuple[str, str, dict[str, Any]]]:
    items: list[tuple[str, str, dict[str, Any]]] = []
    for table in TABLES:
        for row in read_yaml(EXAMPLE / "records" / f"{table}.yaml").data:
            rid = row.pop("id")
            items.append((table, rid, row))
    return items


def seeded(project: Project) -> Store:
    store = open_store(project, create=True, clock=Clock())
    store.seed_records(example_records(), actor="preethi")
    return store


def busy(store: Store) -> Store:
    """Every kind of row, and values that are easy to write wrongly."""
    django = store.get("F001")
    assert django is not None
    proposal = store.add_proposal(
        kind="set",
        table="frameworks",
        origin="cli",
        rid="F001",
        field="status",
        record_version=1,
        current_value="active",
        value="maintenance",
        confidence="high",
        reason="The README says so",
        evidence={"url": "https://example.org/django", "quote": "now in maintenance mode"},
        proposer_meta={"model": "test"},
    )
    store.update_record(
        "F001",
        {
            **django.data,
            "status": "maintenance",
            "summary": "Line one.\nLine two, with ünïcödé and a: colon.",
        },
        expected_version=1,
        actor="reviewer",
        proposal_id=proposal.id,
    )
    store.add_review(proposal_id=proposal.id, decision="accept", reviewer="reviewer")
    store.set_proposal_status(proposal.id, "accepted")
    source = store.source_for("https://example.org/django", title="Django")
    store.add_claim(
        table="frameworks",
        rid="F001",
        field="status",
        value="maintenance",
        source_id=source.id,
        quote="now in maintenance mode",
        quote_check={"result": "verified", "text_hash": "sha256:01"},
        confidence="high",
        proposal_id=proposal.id,
    )
    store.add_page_text("sha256:01", "Django is now in maintenance mode.\n\nA second paragraph.")
    store.add_page_text("sha256:02", "Another page.")
    store.retire_record("F007", expected_version=1, actor="reviewer")
    store.create_record(
        "frameworks",
        "F009",
        {
            "name": "true",  # text that looks like other types
            "summary": "6.0",
            "status": "null",
            "tags": [
                "",
                "yes",
                "#hash",
                "- dash",
                "a\x85b",
                "x\u2028y",
                " lead",
                "trail ",
                "a\r\nb",
            ],
        },
        actor="agent",
    )
    # Pending, so the snapshot keeps the page text its quote check cites (ADR 13).
    store.add_proposal(
        kind="retire",
        table="frameworks",
        origin="mcp",
        rid="F003",
        quote_check={"result": "verified", "text_hash": "sha256:02"},
    )
    found = store.add_candidate(
        source="fake",
        query="web frameworks",
        title="Django 6.0 released",
        external_ids={"url": "https://example.org/django-6", "doi": "10.1000/6.0"},
        date="2026-11-01",  # text that looks like a date
        snippet="Line one.\nLine two.",
        licence="BSD-3-Clause",
        payload={"score": 0.9, "tags": ["release", "true"]},
    )
    store.set_candidate_status(found.id, "proposed", actor="agent", proposal_id=proposal.id)
    store.add_candidate(source="fake", query="web frameworks", title="Minimal", external_ids={})
    return store


def changed_lines(before: str, after: str) -> list[str]:
    """The lines a diff removes (-) and adds (+)."""
    return [
        line
        for line in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]


def files(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return new_project(tmp_path / "project")


@pytest.fixture
def store(project: Project) -> Iterator[Store]:
    opened = busy(seeded(project))
    yield opened
    opened.close()


# The done-when: a byte-identical round trip and one-line diffs


def test_snapshot_restore_snapshot_is_byte_identical(
    project: Project, store: Store, tmp_path: Path
) -> None:
    first = write_snapshot(project, store).folder
    other = new_project(tmp_path / "other")

    restore(other, first)
    restored = open_store(other)
    second = write_snapshot(other, restored, tmp_path / "second").folder

    assert files(second) == files(first)
    restored.close()


def test_restore_keeps_every_id_time_version_and_value(
    project: Project, store: Store, tmp_path: Path
) -> None:
    other = new_project(tmp_path / "other")

    restore(other, write_snapshot(project, store).folder)
    restored = open_store(other)
    before, after = store.dump(), restored.dump()

    # Seeded records share one creation time, so they come back in ID order.
    assert sorted(after.records, key=lambda r: r.rid) == sorted(before.records, key=lambda r: r.rid)
    assert (after.events, after.proposals, after.reviews) == (
        before.events,
        before.proposals,
        before.reviews,
    )
    assert (after.sources, after.claims) == (before.sources, before.claims)
    assert after.candidates == before.candidates and len(after.candidates) == 2
    django = restored.get("F001")
    assert django is not None and django.version == 2
    retired, original = restored.get("F007"), store.get("F007")
    assert retired is not None and original is not None
    assert retired.retired_at == original.retired_at is not None
    restored.close()


def test_a_field_edit_is_one_line_in_its_record_file(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    before = files(folder)
    flask = store.get("F002")
    assert flask is not None
    store.update_record(
        "F002", {**flask.data, "status": "maintenance"}, expected_version=1, actor="reviewer"
    )

    write_snapshot(project, store)
    after = files(folder)

    changed = {name for name in after if after[name] != before[name]}
    assert changed == {"records/frameworks.yaml", "history.yaml"}
    diff = changed_lines(
        before["records/frameworks.yaml"].decode(), after["records/frameworks.yaml"].decode()
    )
    assert diff == ["-  status: active", "+  status: maintenance"]
    assert after["history.yaml"].startswith(before["history.yaml"]), "history only grows"


def test_retiring_adds_one_comment_line(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    before = (folder / "records/frameworks.yaml").read_text()

    store.retire_record("F008", expected_version=1, actor="reviewer")
    write_snapshot(project, store)
    after = (folder / "records/frameworks.yaml").read_text()

    assert changed_lines(before, after) == ["+# retired 2026-11-23"]


def test_an_unchanged_register_rewrites_the_same_bytes(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    before = files(folder)

    write_snapshot(project, store)

    assert files(folder) == before


def test_record_files_match_the_example_register(project: Project, tmp_path: Path) -> None:
    store = seeded(project)

    folder = write_snapshot(project, store).folder

    for table in TABLES:
        example = (EXAMPLE / "records" / f"{table}.yaml").read_text()
        without_comments = "".join(
            line for line in example.splitlines(keepends=True) if not line.startswith("#")
        )
        assert (folder / "records" / f"{table}.yaml").read_text() == without_comments
    store.close()


def test_every_character_reads_back_as_written(
    project: Project, store: Store, tmp_path: Path
) -> None:
    """YAML reads some characters as line breaks; the writer must quote around them."""
    # Surrogates can't be written as UTF-8, so no store or file can hold them.
    text = [chr(c) for c in range(1, 0x3100) if not 0xD800 <= c <= 0xDFFF]
    store.create_record("frameworks", "F010", {"name": "chars", "tags": text}, actor="a")
    store.create_record(
        "frameworks", "F011", {"name": "pairs", "tags": [f"a{c}b" for c in text]}, actor="a"
    )

    state = read_snapshot(write_snapshot(project, store).folder)

    by_rid = {record.rid: record for record in state.records}
    assert by_rid["F010"].data["tags"] == text
    assert by_rid["F011"].data["tags"] == [f"a{c}b" for c in text]


def test_files_are_sorted_by_id_and_keys_in_schema_order(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder

    frameworks = read_yaml(folder / "records/frameworks.yaml").data
    assert [r["id"] for r in frameworks] == sorted(r["id"] for r in frameworks)
    order = ["id", *project.schema.tables["frameworks"].fields]
    for record in frameworks:
        assert list(record) == [key for key in order if key in record]
    assert (folder / MANIFEST).read_text().endswith("watchbook_snapshot: 1\n")


# Data the schema doesn't know is kept, with a warning


def test_unknown_fields_and_tables_are_kept_with_warnings(
    project: Project, store: Store, tmp_path: Path
) -> None:
    django = store.get("F001")
    assert django is not None
    store.update_record(
        "F001", {**django.data, "zz_old": 1, "aa_old": "x"}, expected_version=2, actor="a"
    )
    store.create_record("plugins", "P001", {"name": "Old"}, actor="a")

    written = write_snapshot(project, store)

    assert written.warnings == [
        "table 'plugins' isn't in the schema; its records are kept in records/plugins.yaml",
        "frameworks: fields 'aa_old', 'zz_old' aren't in the schema; they are kept",
    ]
    django_yaml = read_yaml(written.folder / "records/frameworks.yaml").data[0]
    assert list(django_yaml)[-2:] == ["aa_old", "zz_old"]
    other = new_project(tmp_path / "other")
    restore(other, written.folder)
    again = write_snapshot(other, open_store(other), tmp_path / "again")
    assert files(again.folder) == files(written.folder)


# The folder belongs to Watchbook


def test_a_stale_record_file_is_removed_and_other_files_kept(
    project: Project, store: Store
) -> None:
    folder = write_snapshot(project, store).folder
    (folder / "records/gone.yaml").write_text("[]\n")
    (folder / "README.md").write_text("notes\n")

    write_snapshot(project, store)

    assert not (folder / "records/gone.yaml").exists()
    assert (folder / "README.md").exists()


def test_a_folder_that_isnt_a_snapshot_is_refused(project: Project, store: Store) -> None:
    folder = project.root / "elsewhere"
    folder.mkdir()
    (folder / "important.txt").write_text("keep me\n")

    with pytest.raises(SnapshotError, match=r"has no snapshot\.yaml") as caught:
        write_snapshot(project, store, folder)
    assert caught.value.code == "snapshot.not_a_snapshot"
    assert [p.name for p in folder.iterdir()] == ["important.txt"]


def test_a_file_is_refused_as_the_folder(project: Project, store: Store) -> None:
    target = project.root / "a-file"
    target.write_text("x")

    with pytest.raises(SnapshotError, match="is a file") as caught:
        write_snapshot(project, store, target)
    assert caught.value.code == "snapshot.not_a_snapshot"


def test_a_newer_snapshot_format_is_not_overwritten(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    (folder / MANIFEST).write_text("watchbook_snapshot: 2\n")
    before = files(folder)

    with pytest.raises(SnapshotError) as caught:
        write_snapshot(project, store)
    assert not isinstance(caught.value, SnapshotInvalid), "a write failure exits 1, not 4"
    assert caught.value.code == "snapshot.format"
    assert files(folder) == before


# Reading: what must fail, by name, with its file and line


def broken(folder: Path, name: str, old: str, new: str) -> None:
    path = folder / name
    text = path.read_text()
    assert old in text, (name, old)
    path.write_text(text.replace(old, new, 1))


def appended(folder: Path, name: str, text: str) -> None:
    path = folder / name
    path.write_text(path.read_text() + text)


# Rows added to the busy register's history.yaml, whose last event has ID 5.
LATER = "  at: 2026-11-23T09:00:59.000000Z\n"
SECOND_CREATE = (
    f"- id: 6\n{LATER}  actor: a\n  op: create\n  table: frameworks\n  rid: F009\n  version: 1\n"
)
SECOND_RETIRE = (
    f"- id: 6\n{LATER}  actor: a\n  op: retire\n  table: frameworks\n  rid: F007\n  version: 3\n"
)
SECOND_SEED = f"- id: 6\n{LATER}  actor: a\n  op: seed\n"
UNRETIRE_LIVE = (
    f"- id: 6\n{LATER}  actor: a\n  op: unretire\n  table: frameworks\n  rid: F009\n  version: 2\n"
)
SEED_EVENT = (
    "- id: 1\n  at: 2026-11-23T09:00:01.000000Z\n  actor: preethi\n  op: seed\n  after:\n"
    "    records:\n      frameworks: 8\n      licences: 4\n      releases: 10\n"
)


BREAKS: list[tuple[str, Callable[[Path], object], str, str]] = [
    (
        "repeated record ID across files",
        lambda f: broken(f, "records/licences.yaml", "- id: L004", "- id: F001"),
        "snapshot.integrity",
        "record ID F001 is also in",
    ),
    (
        "claim names an unknown source",
        lambda f: broken(f, "claims.yaml", "source_id: 1", "source_id: 9"),
        "snapshot.integrity",
        "no source has ID 9",
    ),
    (
        "repeated page text hash",
        lambda f: broken(f, "page_texts.yaml", "text_hash: sha256:02", "text_hash: sha256:01"),
        "snapshot.integrity",
        "page text 1 already has this hash",
    ),
    (
        "claim cites page text the snapshot lacks",
        lambda f: broken(f, "page_texts.yaml", "text_hash: sha256:01", "text_hash: sha256:09"),
        "snapshot.integrity",
        "no page text in page_texts.yaml has sha256:01",
    ),
    (
        "review names an unknown proposal",
        lambda f: broken(f, "reviews.yaml", "proposal_id: 1", "proposal_id: 7"),
        "snapshot.integrity",
        "no proposal has ID 7",
    ),
    (
        "record file disagrees with history",
        lambda f: broken(f, "records/frameworks.yaml", "status: maintenance", "status: active"),
        "snapshot.integrity",
        "F001.status is 'active' in the record file, but its history sets it to 'maintenance'",
    ),
    (
        "created record differs from its create event",
        lambda f: broken(f, "records/frameworks.yaml", 'summary: "6.0"', 'summary: "7.0"'),
        "snapshot.integrity",
        "F009.summary",
    ),
    (
        "version skips",
        lambda f: broken(f, "history.yaml", "version: 2", "version: 3"),
        "snapshot.integrity",
        "version goes from 1 to 3",
    ),
    (
        "event for a record no file holds",
        lambda f: broken(f, "history.yaml", "rid: F007", "rid: F099"),
        "snapshot.integrity",
        "no record file holds F099",
    ),
    (
        "seeded record added to a file",
        lambda f: (f / "records/licences.yaml").write_text(
            (f / "records/licences.yaml").read_text() + "- id: L005\n  name: Extra\n"
        ),
        "snapshot.integrity",
        "the seed event counts",
    ),
    (
        "seed after other events",
        lambda f: broken(f, "history.yaml", "- id: 1\n", "- id: 99\n"),
        "snapshot.integrity",
        "must come first",
    ),
    (
        "time in another format",
        lambda f: broken(f, "sources.yaml", "first_seen: 2026", "first_seen: 2025-01-01 2026"),
        "snapshot.invalid",
        "a UTC time",
    ),
    (
        "number as text",
        lambda f: broken(f, "history.yaml", "id: 2\n", 'id: "2"\n'),
        "snapshot.invalid",
        "a whole number",
    ),
    (
        "value outside a closed list",
        lambda f: broken(f, "proposals.yaml", "status: accepted", "status: done"),
        "snapshot.invalid",
        "one of 'pending'",
    ),
    (
        "unknown key",
        lambda f: broken(f, "sources.yaml", "title: Django", "title: Django\n  colour: red"),
        "snapshot.invalid",
        "unknown key 'colour'",
    ),
    (
        "missing key",
        lambda f: broken(f, "reviews.yaml", "  reviewer: reviewer\n", ""),
        "snapshot.invalid",
        "missing key 'reviewer'",
    ),
    (
        "NaN in a record",
        lambda f: broken(f, "records/licences.yaml", "permissive: false", "permissive: .nan"),
        "snapshot.invalid",
        "NaN and infinity",
    ),
    (
        "invalid YAML",
        lambda f: broken(f, "records/releases.yaml", "- id: R001", "- id: [R001"),
        "snapshot.invalid",
        "invalid YAML",
    ),
    (
        "duplicate key",
        lambda f: broken(
            f, "records/licences.yaml", "  spdx_id: MIT\n", "  spdx_id: MIT\n  spdx_id: X\n"
        ),
        "snapshot.invalid",
        "duplicate key",
    ),
    (
        "file missing",
        lambda f: (f / "reviews.yaml").unlink(),
        "snapshot.invalid",
        "has no reviews.yaml",
    ),
    (
        "unknown format",
        lambda f: (f / MANIFEST).write_text("watchbook_snapshot: 2\n"),
        "snapshot.format",
        "isn't one this Watchbook reads",
    ),
    (
        "format as text",
        lambda f: (f / MANIFEST).write_text('watchbook_snapshot: "1"\n'),
        "snapshot.format",
        "'1'",
    ),
    (
        "record file named oddly",
        lambda f: (f / "records/Bad-Name.yaml").write_text("[]\n"),
        "snapshot.invalid",
        "lower_snake_case",
    ),
    (
        "two sources with one URL",
        lambda f: appended(
            f,
            "sources.yaml",
            "- id: 2\n  url: https://example.org/django\n"
            "  first_seen: 2026-11-23T09:00:06.000000Z\n",
        ),
        "snapshot.integrity",
        "source 1 already has the URL https://example.org/django",
    ),
    (
        "record created twice",
        lambda f: appended(f, "history.yaml", SECOND_CREATE),
        "snapshot.integrity",
        "F009 is created twice",
    ),
    (
        "record retired twice",
        lambda f: appended(f, "history.yaml", SECOND_RETIRE),
        "snapshot.integrity",
        "F007 is retired twice without an unretire",
    ),
    (
        "live record un-retired",
        lambda f: appended(f, "history.yaml", UNRETIRE_LIVE),
        "snapshot.integrity",
        "F009 is un-retired while it isn't retired",
    ),
    (
        "event in the wrong table",
        lambda f: broken(
            f, "history.yaml", "table: frameworks\n  rid: F007", "table: licences\n  rid: F007"
        ),
        "snapshot.integrity",
        "F007 is in frameworks, not licences",
    ),
    (
        "created at a version other than 1",
        lambda f: broken(f, "history.yaml", "  version: 1\n", "  version: 2\n"),
        "snapshot.integrity",
        "F009 is created at version 1",
    ),
    (
        "second seed event",
        lambda f: appended(f, "history.yaml", SECOND_SEED),
        "snapshot.integrity",
        "a register is seeded once",
    ),
    (
        "seed event names a record",
        lambda f: broken(f, "history.yaml", "  op: seed\n", "  op: seed\n  rid: F001\n"),
        "snapshot.integrity",
        "a seed event covers the whole register",
    ),
    (
        "record event without a version",
        lambda f: broken(f, "history.yaml", "  version: 2\n", ""),
        "snapshot.integrity",
        "a set event needs its rid and version",
    ),
    (
        "seeded records but no seed event",
        lambda f: broken(f, "history.yaml", SEED_EVENT, ""),
        "snapshot.integrity",
        "has no create event and the register wasn't seeded",
    ),
]


@pytest.mark.parametrize(
    ("damage", "code", "message"),
    [(damage, code, message) for _, damage, code, message in BREAKS],
    ids=[name for name, *_ in BREAKS],
)
@pytest.mark.usefixtures("each_parser")
def test_a_broken_snapshot_is_refused_by_name(
    project: Project,
    store: Store,
    tmp_path: Path,
    damage: Callable[[Path], object],
    code: str,
    message: str,
) -> None:
    folder = write_snapshot(project, store).folder
    damage(folder)
    other = new_project(tmp_path / "other")

    with pytest.raises(SnapshotInvalid) as caught:
        restore(other, folder)

    problems = caught.value.problems
    assert any(p.code == code and message in p.message for p in problems), problems
    assert all(p.code in CODES and p.file.is_relative_to(folder) and p.line >= 1 for p in problems)
    assert not Path(other.store_url.removeprefix("sqlite:///")).exists(), "no store was made"


@pytest.mark.usefixtures("each_parser")
def test_a_problem_points_at_its_line(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    broken(folder, "proposals.yaml", "status: accepted", "status: done")
    line = next(
        number
        for number, text in enumerate((folder / "proposals.yaml").read_text().splitlines(), 1)
        if text == "  status: done"
    )

    with pytest.raises(SnapshotInvalid) as caught:
        read_snapshot(folder)

    [problem] = caught.value.problems
    assert (problem.file.name, problem.line, problem.path) == ("proposals.yaml", line, "0.status")


def test_every_problem_is_reported_at_once(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    broken(folder, "proposals.yaml", "status: accepted", "status: done")
    broken(folder, "sources.yaml", "title: Django", "title: 5")

    with pytest.raises(SnapshotInvalid) as caught:
        read_snapshot(folder)

    assert {p.file.name for p in caught.value.problems} == {"proposals.yaml", "sources.yaml"}


@pytest.mark.parametrize(
    "path", ["missing", "file"], ids=["missing folder", "a file, not a folder"]
)
def test_reading_something_that_isnt_a_snapshot(tmp_path: Path, path: str) -> None:
    target = tmp_path / path
    if path == "file":
        target.write_text("x")

    with pytest.raises(SnapshotError) as caught:
        read_snapshot(target)
    assert caught.value.code == "snapshot.not_a_snapshot"


# Reading: what must still work


@pytest.mark.usefixtures("each_parser")
def test_records_in_any_order_and_edited_comments_still_restore(
    project: Project, store: Store, tmp_path: Path
) -> None:
    folder = write_snapshot(project, store).folder
    expected = files(folder)
    path = folder / "records/licences.yaml"
    items = re.split(r"(?m)^(?=- id: )", path.read_text())[1:]
    path.write_text("# hand-written note\n" + "".join(reversed(items)))
    broken(folder, "records/frameworks.yaml", "# retired 2026-11-23\n", "")
    other = new_project(tmp_path / "other")

    restore(other, folder)

    again = write_snapshot(other, open_store(other), tmp_path / "again")
    assert files(again.folder) == expected


# Restore checks the records against the schema as it stands now, as lint does


def test_a_clean_register_restores_with_nothing_to_report(project: Project, tmp_path: Path) -> None:
    store = seeded(project)
    folder = write_snapshot(project, store).folder
    store.close()

    restored = restore(new_project(tmp_path / "other"), folder)

    assert restored.lint == []


def test_records_that_break_the_schema_are_restored_and_reported_as_lint_reports_them(
    project: Project, store: Store, tmp_path: Path
) -> None:
    _, expected = lint_register(project.schema, store)
    assert expected, "the busy register has records the schema refuses"
    folder = write_snapshot(project, store).folder
    other = new_project(tmp_path / "other")

    restored = restore(other, folder)

    assert restored.lint == expected
    assert len(restored.state.records) == len(store.dump().records), "nothing is left out"


def test_retired_records_are_not_reported(project: Project, store: Store, tmp_path: Path) -> None:
    breaks_schema = store.get("F009")
    assert breaks_schema is not None
    store.retire_record("F009", expected_version=breaks_schema.version, actor="a")
    folder = write_snapshot(project, store).folder

    restored = restore(new_project(tmp_path / "other"), folder)

    assert "F009" not in {violation.rid for violation in restored.lint}


# Restore's target


def test_restore_refuses_a_store_that_holds_data(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    before = store.dump()

    with pytest.raises(RegisterNotEmpty, match="restore only into a missing or empty store"):
        restore(project, folder)
    assert store.dump() == before


def test_restore_fills_an_existing_empty_store(
    project: Project, store: Store, tmp_path: Path
) -> None:
    folder = write_snapshot(project, store).folder
    other = new_project(tmp_path / "other")
    open_store(other, create=True).close()  # as watchbook init, or a restore that failed

    restore(other, folder)

    restored = open_store(other)
    assert len(restored.dump().records) == len(store.dump().records)
    restored.close()


# The snapshot an export writes


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_snapshot_after_export_follows_the_config(project: Project, store: Store, on: bool) -> None:
    export = project.config.export.model_copy(update={"snapshot_after_export": on})
    project = replace(project, config=project.config.model_copy(update={"export": export}))

    written = snapshot_after_export(project, store)

    assert (written is not None) is on
    assert (project.root / "snapshot" / MANIFEST).exists() is on


def test_snapshot_after_export_fails_loudly(project: Project, store: Store) -> None:
    (project.root / "snapshot").mkdir()
    (project.root / "snapshot" / "someone-elses.txt").write_text("x")

    with pytest.raises(SnapshotError):
        snapshot_after_export(project, store)


# The command line


def run(*args: str) -> Any:
    result = runner.invoke(app, list(args))
    return result, (json.loads(result.stdout) if "--json" in args else None)


def test_cli_snapshot_and_restore_round_trip(
    project: Project, store: Store, tmp_path: Path
) -> None:
    events = len(store.list_events())
    store.close()
    result, payload = run("snapshot", "-p", str(project.root), "--json")
    assert result.exit_code == Exit.OK, result.output
    assert payload["ok"] is True
    assert payload["data"]["records"] == {"frameworks": 9, "licences": 4, "releases": 10}
    assert payload["data"]["warnings"] == []
    other = new_project(tmp_path / "other")

    result, payload = run(
        "restore", str(project.root / "snapshot"), "-p", str(other.root), "--json"
    )

    assert result.exit_code == Exit.OK, result.output
    assert payload["data"]["records"] == {"licences": 4, "frameworks": 9, "releases": 10}
    assert payload["data"]["events"] == events


def test_cli_snapshot_without_a_store_says_so(project: Project) -> None:
    result, payload = run("snapshot", "-p", str(project.root), "--json")

    assert result.exit_code == Exit.ERROR
    assert payload["errors"][0]["code"] == "store.not_found"


def test_cli_restore_of_a_broken_snapshot_exits_4_with_lines(
    project: Project, store: Store, tmp_path: Path
) -> None:
    folder = write_snapshot(project, store).folder
    broken(folder, "proposals.yaml", "status: accepted", "status: done")
    other = new_project(tmp_path / "other")

    result, payload = run("restore", str(folder), "-p", str(other.root), "--json")

    assert result.exit_code == Exit.DATA_INVALID == 4
    [error] = payload["errors"]
    assert error["code"] == "snapshot.invalid"
    assert error["file"] == str(folder / "proposals.yaml")
    assert error["line"] > 1 and error["path"] == "0.status"


def test_cli_restore_into_a_full_store_is_store_not_empty(project: Project, store: Store) -> None:
    folder = write_snapshot(project, store).folder
    store.close()

    result, payload = run("restore", str(folder), "-p", str(project.root), "--json")

    assert result.exit_code == Exit.ERROR
    assert payload["errors"][0]["code"] == "store.not_empty"


def test_cli_snapshot_warnings_go_to_stderr(project: Project, store: Store) -> None:
    store.create_record("plugins", "P001", {"name": "Old"}, actor="a")
    store.close()

    result = CliRunner().invoke(app, ["snapshot", "-p", str(project.root)])

    assert result.exit_code == Exit.OK
    assert "warning: table 'plugins' isn't in the schema" in result.stderr
    assert result.stdout.startswith("Wrote 24 records in 4 tables")


def test_cli_snapshot_into_an_unreadable_default_folder_is_snapshot_io(
    project: Project, store: Store
) -> None:
    # A folder named on the command line is checked by the argument parser (exit 2);
    # the default folder reaches the snapshot's own checks.
    folder = project.root / "snapshot"
    folder.mkdir()
    store.close()
    folder.chmod(0o000)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("this user can read any folder (running as root)")
        result, payload = run("snapshot", "-p", str(project.root), "--json")
    finally:
        folder.chmod(0o755)

    assert result.exit_code == Exit.ERROR, result.output
    assert payload["errors"][0]["code"] == "snapshot.io"


def test_a_field_named_id_is_refused_not_written(project: Project, store: Store) -> None:
    store.create_record("frameworks", "F010", {"name": "X", "id": "OTHER"}, actor="a")

    with pytest.raises(SnapshotError, match="F010 has a field named 'id'") as caught:
        write_snapshot(project, store)
    assert caught.value.code == "store.error"
    assert not (project.root / "snapshot").exists(), "nothing is written"


def test_cli_restore_reports_schema_problems_and_succeeds(
    project: Project, store: Store, tmp_path: Path
) -> None:
    _, expected = lint_register(project.schema, store)
    folder = write_snapshot(project, store).folder
    other = new_project(tmp_path / "other")

    result, payload = run("restore", str(folder), "-p", str(other.root), "--json")

    assert result.exit_code == Exit.OK, result.output
    assert payload["ok"] is True
    assert payload["data"]["lint"] == [asdict(violation) for violation in expected]


def test_cli_restore_lists_schema_problems_on_stderr(
    project: Project, store: Store, tmp_path: Path
) -> None:
    _, expected = lint_register(project.schema, store)
    folder = write_snapshot(project, store).folder
    other = new_project(tmp_path / "other")

    result = CliRunner().invoke(app, ["restore", str(folder), "-p", str(other.root)])

    assert result.exit_code == Exit.OK
    assert result.stderr.splitlines() == [
        f"{'warning: ' if v.severity == 'warning' else ''}{v}" for v in expected
    ]
    assert f"{len(errors(expected))} problem" in result.stdout


def test_cli_snapshot_of_a_store_made_before_format_1_changed_is_store_format(
    project: Project, tmp_path: Path
) -> None:
    seeded(project).close()
    with closing(sqlite3.connect(project.store_url.removeprefix("sqlite:///"))) as connection:
        connection.execute("ALTER TABLE events DROP COLUMN version")
        connection.commit()

    result, payload = run("snapshot", "-p", str(project.root), "--json")

    assert result.exit_code == Exit.ERROR, result.output
    [error] = payload["errors"]
    assert error["code"] == "store.format"
    assert "events.version" in error["message"]


def test_the_advice_for_an_old_store_works_in_an_existing_project(
    project: Project, store: Store
) -> None:
    folder = write_snapshot(project, store).folder
    expected = files(folder)
    store.close()
    database = Path(project.store_url.removeprefix("sqlite:///"))
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("ALTER TABLE events DROP COLUMN version")
        connection.commit()
    _, refused = run("snapshot", "-p", str(project.root), "--json")
    assert refused["errors"][0]["code"] == "store.format"

    _, init = run("init", str(project.root), "--json")
    assert init["errors"][0]["code"] == "project.exists", "init only makes a new project's store"
    for path in database.parent.glob(f"{database.name}*"):
        path.unlink()
    result, _ = run("restore", str(folder), "-p", str(project.root), "--json")

    assert result.exit_code == Exit.OK, result.output
    run("snapshot", "-p", str(project.root), "--json")
    assert files(folder) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_snapshot_files_get_the_permissions_a_new_file_gets(project: Project, store: Store) -> None:
    # Like the store's database, which holds the same history and evidence.
    old = os.umask(0o022)
    try:
        folder = write_snapshot(project, store).folder
    finally:
        os.umask(old)

    modes = {stat.S_IMODE(path.stat().st_mode) for path in folder.rglob("*.yaml")}
    assert modes == {0o644}


# Page text in the snapshot (ADR 13)


def test_a_snapshot_without_page_text_restores(project: Project, tmp_path: Path) -> None:
    """Snapshots written before page text existed have no page_texts.yaml."""
    with closing(seeded(project)) as store:
        folder = write_snapshot(project, store).folder
    (folder / "page_texts.yaml").unlink()
    other = new_project(tmp_path / "other")

    restore(other, folder)

    with closing(open_store(other)) as restored:
        assert len(restored.list_records("frameworks")) == 8
        assert restored.dump().page_texts == ()


def test_only_cited_page_text_is_written(project: Project, store: Store) -> None:
    rejected = store.add_proposal(
        kind="set",
        table="frameworks",
        origin="cli",
        rid="F002",
        field="status",
        value="archived",
        quote_check={"result": "not_found", "text_hash": "sha256:03"},
    )
    store.set_proposal_status(rejected.id, "rejected")
    store.add_page_text("sha256:03", "Text only a rejected proposal cites.")

    folder = write_snapshot(project, store).folder

    written = (folder / "page_texts.yaml").read_text()
    assert "sha256:01" in written  # a claim cites it
    assert "sha256:02" in written  # a pending proposal cites it
    assert "sha256:03" not in written


# Un-retiring (ADR 15)

OLD_SNAPSHOT = Path(__file__).parent / "fixtures" / "snapshot" / "before-unretire"


def test_an_unretire_survives_a_round_trip(project: Project, store: Store, tmp_path: Path) -> None:
    store.unretire_record("F007", expected_version=2, actor="reviewer")
    first = write_snapshot(project, store).folder
    assert "# retired" not in (first / "records/frameworks.yaml").read_text()
    other = new_project(tmp_path / "other")

    restore(other, first)

    with closing(open_store(other)) as restored:
        assert restored.get("F007") == store.get("F007")
        assert [e.op for e in restored.list_events(rid="F007")] == ["retire", "unretire"]
        second = write_snapshot(other, restored, tmp_path / "second").folder
    assert files(second) == files(first)


def test_a_record_retired_again_keeps_its_last_retire(
    project: Project, store: Store, tmp_path: Path
) -> None:
    store.unretire_record("F007", expected_version=2, actor="reviewer")
    again = store.retire_record("F007", expected_version=3, actor="reviewer")
    folder = write_snapshot(project, store).folder
    other = new_project(tmp_path / "other")

    restore(other, folder)

    with closing(open_store(other)) as restored:
        assert restored.get("F007") == again
    assert (
        f"# retired {again.retired_at:%Y-%m-%d}\n- id: F007"
        in (folder / "records/frameworks.yaml").read_text()
    )


def test_a_snapshot_from_before_unretire_restores_unchanged(tmp_path: Path) -> None:
    """Written by the release before unretire existed, from the busy register."""
    folder = tmp_path / "old"
    shutil.copytree(OLD_SNAPSHOT, folder)
    other = new_project(tmp_path / "other")

    restore(other, folder)

    with closing(open_store(other)) as restored:
        f007 = restored.get("F007")
        assert f007 is not None and f007.retired_at is not None
        write_snapshot(other, restored, tmp_path / "again")
    # Unchanged but for the inbox, which came after it and is empty.
    assert files(tmp_path / "again") == {**files(OLD_SNAPSHOT), "candidates.yaml": b"[]\n"}
