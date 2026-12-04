"""The generic XLSX export: the register as the workbook people share.

The done-when is a round trip: importing an export gives back the same records.
The awkward values are the point: names that can't stand in for a link, text
that looks like a formula, dates Excel misreads, links to retired records.
Workbooks are read back with openpyxl and import, never compared as bytes,
because compressed bytes vary between zlib builds.
"""

import dataclasses
import datetime
import io
import json
import os
import shutil
import stat
import sys
import zipfile
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet
from typer.testing import CliRunner

import watchbook
from watchbook import __version__
from watchbook.cli import app
from watchbook.cli import export as export_command
from watchbook.cli.output import Exit
from watchbook.io import xlsx_export
from watchbook.io.xlsx_export import (
    CELL_MAX,
    ExportFailed,
    ExportInvalid,
    reproducible,
    write_workbook,
)
from watchbook.io.xlsx_import import read_workbook
from watchbook.schema import Project, load_project, read_yaml
from watchbook.schema.codes import CODES
from watchbook.store import Store, open_store

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
START = datetime.datetime(2026, 11, 26, 9, 0, tzinfo=UTC)

type Seed = list[tuple[str, str, dict[str, Any]]]


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime.datetime:
        self.now += timedelta(minutes=1)
        return self.now


@pytest.fixture
def project(tmp_path: Path) -> Project:
    """A copy of the example project, with no store yet."""
    folder = tmp_path / "project"
    ignore = shutil.ignore_patterns("data", "fixtures", "*.xlsx", "__pycache__")
    shutil.copytree(EXAMPLE, folder, ignore=ignore)
    return load_project(folder)


def example_records(project: Project) -> Seed:
    """The example's records as the store keeps them: no derived fields."""
    items: Seed = []
    for table, spec in project.schema.tables.items():
        for row in read_yaml(EXAMPLE / "records" / f"{table}.yaml").data:
            rid = row.pop("id")
            stored = {name: value for name, value in row.items() if not spec.fields[name].derived}
            items.append((table, rid, stored))
    return items


def seeded(project: Project, records: Seed) -> Store:
    store = open_store(project, create=True, clock=Clock())
    store.seed_records(records, actor="tester")
    return store


def live_data(store: Store, project: Project) -> dict[str, dict[str, Any]]:
    return {
        record.rid: dict(record.data)
        for table in project.schema.tables
        for record in store.list_records(table)
    }


def imported(project: Project, path: Path) -> dict[str, dict[str, Any]]:
    return {rid: data for _, rid, data in read_workbook(project, path).records}


def parts(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in sorted(archive.namelist())}


def with_changes(records: Seed, changes: dict[str, dict[str, Any]]) -> Seed:
    """``records`` with fields set (or removed, given None) per ID."""
    out: Seed = []
    for table, rid, data in records:
        data = dict(data)
        for name, value in changes.get(rid, {}).items():
            if value is None:
                data.pop(name, None)
            else:
                data[name] = value
        out.append((table, rid, data))
    return out


# The done-when: re-importing the export reproduces the data


def test_the_example_register_round_trips(project: Project, tmp_path: Path) -> None:
    store = seeded(project, example_records(project))

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    assert exported.records == {"licences": 4, "frameworks": 8, "releases": 10}
    assert imported(project, exported.file) == live_data(store, project)
    result = read_workbook(project, exported.file)
    assert (result.unmapped_sheets, result.skipped_columns, result.trimmed_cells) == ([], [], 0)


def test_awkward_values_round_trip(project: Project, tmp_path: Path) -> None:
    records = with_changes(
        example_records(project),
        {
            # Text that Excel would otherwise take for a formula or a number.
            "F001": {"summary": "=SUM(A1:A2) is text here", "name": "6.10"},
            # A name with a comma can't be one item of a multilink cell.
            "F002": {"name": "Flask, the micro one"},
            "F003": {"built_on": ["F002", "F001"]},
            # A name that is another record's ID can't name this one.
            "L001": {"name": "L002"},
            # Dates Excel can't show as dates, and a date that isn't one, stay text.
            "R0001": {"date": "1899-12-31"},
            "R0002": {"date": "2026-02-30"},
            "F004": {"summary": "Line one.\nLine two, with a tab\tin it."},
        },
    )
    store = seeded(project, records)

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    assert imported(project, exported.file) == live_data(store, project)
    sheet = load_workbook(exported.file)["Frameworks"]
    built_on = next(row for row in sheet.iter_rows(values_only=True) if row[0] == "F003")
    header = [cell.value for cell in sheet[1]]
    assert built_on[header.index("Built on")] == "F002, 6.10"


def test_a_name_two_live_records_share_is_written_as_ids(project: Project, tmp_path: Path) -> None:
    # Seeding doesn't check unique values (lint flags them), so names can clash.
    records = with_changes(example_records(project), {"L001": {"name": "MIT License"}})
    store = seeded(project, records)

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    sheet = load_workbook(exported.file)["Frameworks"]
    licences = [row[3] for row in sheet.iter_rows(min_row=2, values_only=True)]
    assert "MIT License" not in licences
    assert {"L001", "L002"} <= {str(licence) for licence in licences}
    assert imported(project, exported.file) == live_data(store, project)


def test_links_that_wont_import_back_are_warned(project: Project, tmp_path: Path) -> None:
    records = with_changes(
        example_records(project),
        {
            # L002 can't be linked by name (MIT License is shared), and its ID
            # is L001's name, so the cell is ambiguous on import.
            "L001": {"name": "L002"},
            "L003": {"name": "MIT License"},
            "F006": {"licence": "L999"},
        },
    )
    store = seeded(project, records)

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    assert [w for w in exported.warnings if "derived" not in w] == [
        "F003.licence: L002 is also another record's name, so the link won't import back",
        "F005.licence: L002 is also another record's name, so the link won't import back",
        "F006.licence: links to L999, which isn't in the register, so the cell holds the ID "
        "and import will flag it",
        "F007.licence: L002 is also another record's name, so the link won't import back",
    ]


def test_retired_records_are_left_out_and_links_to_them_kept_as_ids(
    project: Project, tmp_path: Path
) -> None:
    store = seeded(project, example_records(project))
    falcon = store.get("F006")
    assert falcon is not None and falcon.data["licence"] == "L003"
    store.retire_record("L003", expected_version=1, actor="tester")

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    assert exported.records["licences"] == 3
    retired_links = [w for w in exported.warnings if "L003, which is retired" in w]
    assert [w.split(":")[0] for w in retired_links] == ["F006.licence", "F008.licence"]
    assert all("the cell holds the ID and import will flag it" in w for w in retired_links)
    # The ID comes back as stored; import flags it, as lint flags it in the register.
    assert imported(project, exported.file) == live_data(store, project)


def test_rows_are_in_id_number_order(project: Project, tmp_path: Path) -> None:
    licence = {"name": "Zero-Clause BSD", "spdx_id": "0BSD", "permissive": True}
    records: Seed = [
        ("licences", "L1000", licence),
        ("licences", "L999", licence | {"name": "Other", "spdx_id": "X"}),
        ("licences", "L002", licence | {"name": "Third", "spdx_id": "Y"}),
    ]
    store = seeded(project, records)

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    sheet = load_workbook(exported.file)["Licences"]
    assert [row[0] for row in sheet.iter_rows(min_row=2, values_only=True)] == [
        "L002",
        "L999",
        "L1000",
    ]


# The same data gives the same workbook


def test_the_same_data_gives_the_same_parts(project: Project, tmp_path: Path) -> None:
    store = seeded(project, example_records(project))

    first = write_workbook(project, store, tmp_path / "a.xlsx").file
    second = write_workbook(project, store, tmp_path / "b.xlsx").file

    assert parts(first) == parts(second)
    core = parts(first)["docProps/core.xml"].decode()
    stamp = "2026-11-26T09:01:00Z"  # the seed event's time, not the time of the export
    assert f">{stamp}</dcterms:created>" in core and f">{stamp}</dcterms:modified>" in core


def test_a_change_changes_the_cover(project: Project, tmp_path: Path) -> None:
    store = seeded(project, example_records(project))
    before = parts(write_workbook(project, store, tmp_path / "a.xlsx").file)
    flask = store.get("F002")
    assert flask is not None
    store.update_record(
        "F002", {**flask.data, "status": "maintenance"}, expected_version=1, actor="t"
    )

    after = write_workbook(project, store, tmp_path / "b.xlsx").file

    cover = [row for row in load_workbook(after)["About"].iter_rows(values_only=True)]
    assert cover[3] == ("Last history event", 2)
    assert parts(after) != before


# What the workbook holds


def test_the_workbook_layout(project: Project, tmp_path: Path) -> None:
    store = seeded(project, example_records(project))

    workbook = load_workbook(write_workbook(project, store, tmp_path / "out.xlsx").file)

    assert workbook.sheetnames == ["About", "Licences", "Frameworks", "Releases", "Lists"]
    assert [sheet.sheet_state for sheet in workbook] == ["visible"] * 4 + ["hidden"]
    cover = [row[:2] for row in workbook["About"].iter_rows(values_only=True)]
    assert cover[:4] == [
        ("Register", "frameworks"),
        ("Exported by", f"Watchbook {__version__}"),
        ("Last change", "2026-11-26"),
        ("Last history event", 1),
    ]
    assert ("Frameworks", 8) in cover
    assert cover[-5:] == [
        ("Retired records aren't included.", None),
        (None, None),
        ("Derived columns aren't included until derived rules are supported.", None),
        ("Sheet", "Column"),
        ("Frameworks", "Licence class"),
    ]
    frameworks = workbook["Frameworks"]
    assert frameworks.freeze_panes == "B2"
    header = [cell.value for cell in frameworks[1]]
    assert header[:3] == ["ID", "Framework", "Summary"]
    assert "Licence class" not in header  # derived: waits on derived rules
    assert all(cell.comment is not None and cell.font.bold for cell in frameworks[1])
    comment = frameworks.cell(1, header.index("Tags") + 1).comment
    assert comment is not None
    assert comment.text.endswith("Any of: micro, full-stack, api, async, separated by commas.")
    licence = frameworks.cell(1, header.index("Licence") + 1).comment
    assert licence is not None and "One record in Licences, by name or ID." in licence.text
    first_release = frameworks.cell(2, header.index("First PyPI release") + 1)
    assert isinstance(first_release.value, datetime.datetime)
    assert first_release.number_format == "yyyy-mm-dd"
    for width in frameworks.column_dimensions.values():
        assert 8 <= width.width <= 60


def test_dropdowns_read_their_values_from_the_lists_sheet(project: Project, tmp_path: Path) -> None:
    store = seeded(project, example_records(project))

    workbook = load_workbook(write_workbook(project, store, tmp_path / "out.xlsx").file)

    lists = {
        column[0].value: [cell.value for cell in column[1:]]
        for column in workbook["Lists"].iter_cols()
    }
    assert lists == {
        "Licences Permissive": [True, False, None, None],
        "Frameworks Stars": ["<1k", "1k-10k", "10k-50k", "50k+"],
        "Frameworks Async support": ["native", "optional", "none", None],
        "Frameworks Status": ["active", "maintenance", "archived", None],
    }
    frameworks = workbook["Frameworks"]
    header = [cell.value for cell in frameworks[1]]
    validations = {str(v.sqref): v.formula1 for v in frameworks.data_validations.dataValidation}
    status = chr(ord("A") + header.index("Status"))
    assert validations[f"{status}2:{status}1048576"] == "'Lists'!$D$2:$D$4"
    assert len(validations) == 3  # Stars, Async support and Status; Tags is a multienum


def test_an_empty_register_exports_its_headers(project: Project, tmp_path: Path) -> None:
    store = open_store(project, create=True)

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    workbook = load_workbook(exported.file)
    assert workbook["Licences"].max_row == 1
    cover = [row[:2] for row in workbook["About"].iter_rows(values_only=True)]
    assert cover[2:4] == [("Last change", "none yet"), ("Last history event", "none yet")]


# Left out, each with a warning


def test_derived_unknown_fields_and_unknown_tables_are_warned(
    project: Project, tmp_path: Path
) -> None:
    records = with_changes(example_records(project), {"F001": {"old_field": "kept"}})
    records.append(("gone", "G001", {"x": "y"}))
    store = seeded(project, records)

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    assert exported.warnings == [
        "table 'gone' isn't in the schema, so its records aren't exported; "
        "they stay in the store and the snapshot",
        "frameworks.licence_class is derived, so its column isn't exported until "
        "derived rules are supported",
        "frameworks: fields 'old_field' aren't in the schema, so they aren't exported; "
        "they stay in the store and the snapshot",
    ]


def test_derived_columns_wait_for_derived_rules() -> None:
    assert not hasattr(watchbook, "rule"), (
        "watchbook.rule exists now: write derived columns in xlsx_export with the "
        "engine's rule lookup, drop the derived warning and the About sheet's derived "
        "rows (xlsx_export.py, docs/formats.md), drop RULES_NOT_LOADED and "
        "DERIVED_NOT_COMPUTED from watchbook schema check (cli/schema.py, docs/cli.md, "
        "docs/formats.md, the README) and update this test"
    )


# Values a cell can't hold stop the export


def test_values_a_cell_cant_hold_are_all_reported(project: Project, tmp_path: Path) -> None:
    records = with_changes(
        example_records(project),
        {
            "F001": {"summary": "bell \x07 here"},
            "F002": {"summary": "x" * (CELL_MAX + 1)},
            "L001": {"permissive": "yes"},
            "F003": {"tags": "api"},
        },
    )
    store = seeded(project, records)
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"the old export")

    with pytest.raises(ExportInvalid) as caught:
        write_workbook(project, store, target)

    assert [str(violation) for violation in caught.value.violations] == [
        "L001.permissive: holds 'yes', which isn't TRUE or FALSE",
        "F001.summary: holds the control character '\\x07', which a cell can't",
        f"F002.summary: {CELL_MAX + 1} characters is more than a cell holds ({CELL_MAX})",
        "F003.tags: holds 'api', which isn't a list of text",
    ]
    assert {violation.code for violation in caught.value.violations} == {"export.cell"}
    assert target.read_bytes() == b"the old export"


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("out.csv", "out.csv doesn't end in .xlsx"),
        ("missing/out.xlsx", "there is no folder"),
    ],
)
def test_a_target_export_cant_write_is_refused(
    project: Project, tmp_path: Path, name: str, message: str
) -> None:
    store = seeded(project, example_records(project))

    with pytest.raises(ExportFailed) as caught:
        write_workbook(project, store, tmp_path / name)

    assert caught.value.code == "export.io"
    assert message in str(caught.value)


def test_an_existing_file_is_replaced(project: Project, tmp_path: Path) -> None:
    store = seeded(project, example_records(project))
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"the old export")

    write_workbook(project, store, target)

    assert imported(project, target) == live_data(store, project)
    assert [path.name for path in tmp_path.iterdir() if path.name != "project"] == ["out.xlsx"]


# The command


runner = CliRunner()


def run_json(project: Project, *args: str) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(app, ["export", *args, "-p", str(project.root), "--json"])
    payload = json.loads(result.stdout)
    for error in payload["errors"]:
        assert error["code"] in CODES
    return result.exit_code, payload


def test_export_writes_the_workbook_then_the_snapshot(project: Project, tmp_path: Path) -> None:
    seeded(project, example_records(project)).close()
    target = tmp_path / "out.xlsx"

    code, payload = run_json(project, str(target))

    assert code == Exit.OK
    assert payload["data"] == {
        "exporter": "xlsx",
        "file": str(target),
        "records": {"licences": 4, "frameworks": 8, "releases": 10},
        "warnings": [
            "frameworks.licence_class is derived, so its column isn't exported until "
            "derived rules are supported"
        ],
        "snapshot": str(project.root / "snapshot"),
    }
    assert (project.root / "snapshot" / "snapshot.yaml").is_file()
    assert imported(project, target)["F001"]["name"] == "Django"


def test_export_without_the_snapshot(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    export = project.config.export.model_copy(update={"snapshot_after_export": False})
    config = project.config.model_copy(update={"export": export})
    monkeypatch.setattr(
        export_command, "load_project", lambda _: dataclasses.replace(project, config=config)
    )
    seeded(project, example_records(project)).close()

    code, payload = run_json(project, str(project.root / "out.xlsx"))

    assert (code, payload["data"]["snapshot"]) == (Exit.OK, None)
    assert not (project.root / "snapshot").exists()


def test_a_snapshot_that_fails_fails_the_export(project: Project, tmp_path: Path) -> None:
    seeded(project, example_records(project)).close()
    (project.root / "snapshot").mkdir()
    (project.root / "snapshot" / "notes.txt").write_text("not a snapshot")
    target = tmp_path / "out.xlsx"

    code, payload = run_json(project, str(target))

    assert code == Exit.ERROR
    [error] = payload["errors"]
    assert error["code"] == "snapshot.not_a_snapshot"
    assert error["message"].startswith(f"wrote {target}, but not the snapshot after it:")


def test_export_reports_every_value_a_cell_cant_hold(project: Project, tmp_path: Path) -> None:
    records = with_changes(
        example_records(project), {"F001": {"summary": "\x07"}, "F002": {"summary": "\x08"}}
    )
    seeded(project, records).close()

    code, payload = run_json(project, str(tmp_path / "out.xlsx"))

    assert code == Exit.DATA_INVALID
    assert [(e["code"], e["rid"], e["field"], e["severity"]) for e in payload["errors"]] == [
        ("export.cell", "F001", "summary", "error"),
        ("export.cell", "F002", "summary", "error"),
    ]
    assert not (tmp_path / "out.xlsx").exists()


@pytest.mark.parametrize(
    ("setup", "name", "code", "exit_code"),
    [
        ("seed", "out.txt", "export.io", Exit.ERROR),
        ("none", "out.xlsx", "store.not_found", Exit.ERROR),
    ],
)
def test_export_failures_have_codes(
    project: Project, tmp_path: Path, setup: str, name: str, code: str, exit_code: int
) -> None:
    if setup == "seed":
        seeded(project, example_records(project)).close()

    result_code, payload = run_json(project, str(tmp_path / name))

    assert result_code == exit_code
    assert [error["code"] for error in payload["errors"]] == [code]


def test_export_help_describes_every_key_of_the_json_data(project: Project, tmp_path: Path) -> None:
    seeded(project, example_records(project)).close()
    _, payload = run_json(project, str(tmp_path / "out.xlsx"))
    help_text = runner.invoke(app, ["export", "--help"]).stdout

    assert [key for key in payload["data"] if key not in help_text] == []


def test_export_for_people(project: Project, tmp_path: Path) -> None:
    seeded(project, example_records(project)).close()
    target = tmp_path / "out.xlsx"

    result = runner.invoke(app, ["export", str(target), "-p", str(project.root)])

    assert result.exit_code == Exit.OK
    assert f"Exported 22 records to {target}" in result.stdout
    assert "warning: frameworks.licence_class is derived" in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_the_workbook_gets_the_permissions_a_new_file_gets(
    project: Project, tmp_path: Path
) -> None:
    store = seeded(project, example_records(project))
    old = os.umask(0o022)
    try:
        exported = write_workbook(project, store, tmp_path / "out.xlsx")
    finally:
        os.umask(old)

    assert stat.S_IMODE(exported.file.stat().st_mode) == 0o644


# Edge cases


def test_a_dangling_link_whose_id_is_a_live_name_is_warned_as_the_wrong_record(
    project: Project, tmp_path: Path
) -> None:
    # F006 links to L003, which is retired; live L002 is named "L003".
    records = with_changes(example_records(project), {"L002": {"name": "L003"}})
    store = seeded(project, records)
    store.retire_record("L003", expected_version=1, actor="tester")

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    assert (
        "F006.licence: links to L003, which is retired, so the cell holds the ID and import "
        "will read it as a link to L002, whose name it is"
    ) in exported.warnings
    # The warning is what stands between this and a wrong link nobody sees.
    assert imported(project, exported.file)["F006"]["licence"] == "L002"


def cover_of(tmp_path: Path, fields: dict[str, str]) -> Worksheet:
    """Export a register whose tables have the given extra fields; give its cover."""
    root = tmp_path / "project"
    (root / "schema").mkdir(parents=True)
    (root / "watchbook.yaml").write_text("watchbook: 1\nname: covers\nschema: [schema/*.yaml]\n")
    tables = ""
    for table, extra in fields.items():
        tables += (
            f"  {table}:\n    label: {table.title()}\n    description: T.\n"
            f'    id_pattern: "{table[0].upper()}{{n:03}}"\n    name_field: name\n'
            f"    fields:\n      name: {{type: text, description: N.}}\n{extra}"
        )
    (root / "schema" / "register.yaml").write_text(f"watchbook_schema: 1\ntables:\n{tables}")
    project = load_project(root)
    records = [(table, f"{table[0].upper()}001", {"name": table}) for table in fields]
    exported = write_workbook(project, seeded(project, records), tmp_path / "out.xlsx")
    return load_workbook(exported.file)["About"]


def rows_of(sheet: Worksheet) -> list[tuple[Any, ...]]:
    return [row[:2] for row in sheet.iter_rows(values_only=True)]


def test_the_cover_has_no_derived_rows_without_derived_fields(tmp_path: Path) -> None:
    cover = rows_of(cover_of(tmp_path, {"things": "", "others": ""}))
    assert cover[-1] == ("Retired records aren't included.", None)


def test_the_cover_names_derived_columns_by_sheet_and_header(tmp_path: Path) -> None:
    cover = cover_of(
        tmp_path,
        {
            "things": "      band: {type: text, derived: true, description: B.}\n",
            "others": (
                '      size: {type: text, derived: true, headers: ["Size label"], '
                "description: S.}\n"
            ),
        },
    )
    rows = rows_of(cover)
    assert rows[-4:] == [
        ("Derived columns aren't included until derived rules are supported.", None),
        ("Sheet", "Column"),
        ("Things", "Band"),
        ("Others", "Size label"),
    ]
    heading = len(rows) - 2
    assert [cell.font.bold for cell in cover[heading][:2]] == [True, True]
    assert not any(cell.font.bold for row in cover.iter_rows(min_row=heading + 1) for cell in row)


def test_derived_rows_keep_punctuation_in_labels_and_headers_apart(tmp_path: Path) -> None:
    # A label or header holding ":" or ";" can't run into the next, since each has its cell.
    cover = rows_of(
        cover_of(
            tmp_path,
            {
                "sizes": '      band: {type: text, derived: true, headers: ["Class: band; x"], '
                "description: B.}\n"
            },
        )
    )
    assert cover[-1] == ("Sizes", "Class: band; x")


def test_text_from_the_schema_and_config_is_never_a_formula(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "schema").mkdir(parents=True)
    (root / "watchbook.yaml").write_text(
        'watchbook: 1\nname: "=HYPERLINK(\\"https://example.com\\")"\nschema: [schema/*.yaml]\n'
    )
    (root / "schema" / "register.yaml").write_text(
        "watchbook_schema: 1\ntables:\n  things:\n    label: Things\n    description: T.\n"
        '    id_pattern: "T{n:03}"\n    name_field: name\n    fields:\n'
        '      name: {type: text, description: N., headers: ["=Name"]}\n'
        '      kind: {type: enum, vocab: ["=1+1", plain], description: K.}\n'
    )
    project = load_project(root)
    store = seeded(project, [("things", "T001", {"name": "a", "kind": "=1+1"})])

    exported = write_workbook(project, store, tmp_path / "out.xlsx")

    workbook = load_workbook(exported.file)
    cells = [workbook["About"]["B1"], workbook["Things"]["B1"], workbook["Lists"]["A2"]]
    assert [(cell.value, cell.data_type) for cell in cells] == [
        ('=HYPERLINK("https://example.com")', "s"),
        ("=Name", "s"),
        ("=1+1", "s"),
    ]
    assert imported(project, exported.file) == {"T001": {"name": "a", "kind": "=1+1"}}


def test_a_workbook_that_cant_be_made_reproducible_fails_with_a_code() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("docProps/core.xml", "<cp:coreProperties/>")

    with pytest.raises(ExportFailed) as caught:
        reproducible(buffer.getvalue(), datetime.datetime(2026, 11, 30))

    assert caught.value.code == "export.io"
    assert "report this as a Watchbook bug" in str(caught.value)


def test_a_table_too_long_for_a_sheet_is_refused(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(xlsx_export, "LAST_ROW", 4)  # a header and three records
    store = seeded(project, example_records(project))

    with pytest.raises(ExportInvalid) as caught:
        write_workbook(project, store, tmp_path / "out.xlsx")

    # Licences has 4 records, Frameworks 8 and Releases 10: each fails at its fourth.
    assert [(v.code, v.rid, v.field) for v in caught.value.violations] == [
        ("export.cell", "L004", None),
        ("export.cell", "F004", None),
        ("export.cell", "R0004", None),
    ]
    assert str(caught.value.violations[0]) == (
        "L004: is record 4 in Licences, and a sheet holds at most 3 below its header"
    )


def test_files_are_written_in_binary_mode(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Windows, a file opened without O_BINARY turns every LF into CRLF.
    store = seeded(project, example_records(project))
    o_binary = 0x8000
    monkeypatch.setattr(os, "O_BINARY", o_binary, raising=False)
    opened: list[tuple[str, int]] = []
    real_open = os.open

    def spy(path: Any, flags: int, mode: int = 0o777) -> int:
        opened.append((Path(path).name, flags))
        return real_open(path, flags & ~o_binary, mode)

    monkeypatch.setattr(os, "open", spy)

    write_workbook(project, store, tmp_path / "out.xlsx")

    [flags] = [flags for name, flags in opened if name.startswith(".out.xlsx.")]
    assert flags & o_binary
