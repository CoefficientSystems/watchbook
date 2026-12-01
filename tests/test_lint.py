"""``watchbook lint`` and ``lint_register``, on a copy of the example register."""

import datetime
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from watchbook.cli import app
from watchbook.core import lint_register
from watchbook.schema import load_project
from watchbook.store import Record, Store, open_store

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
# data/ holds a store if build_store.py has been run; each test makes its own.
COPY_IGNORE = shutil.ignore_patterns("fixtures", "data", "__pycache__")
runner = CliRunner()


def example_records() -> dict[str, dict[str, Any]]:
    """Every example record by ID, with its table, as the store keeps it."""
    records: dict[str, dict[str, Any]] = {}
    for path in sorted((EXAMPLE / "records").glob("*.yaml")):
        for record in yaml.safe_load(path.read_text()):
            rid = record.pop("id")
            data = {
                name: value.isoformat() if isinstance(value, datetime.date) else value
                for name, value in record.items()
            }
            records[rid] = {"table": path.stem, "data": data}
    return records


def make_register(folder: Path, **changes: dict[str, Any]) -> Path:
    """A copy of the example in ``folder``, seeded with its records after ``changes``.

    Each keyword is a record ID; its fields are set over the example's, and a
    value of None removes that field.
    """
    shutil.copytree(EXAMPLE, folder, ignore=COPY_IGNORE)
    records = example_records()
    for rid, fields in changes.items():
        data = records[rid]["data"]
        data.update(fields)
        records[rid]["data"] = {name: value for name, value in data.items() if value is not None}
    store = open_store(load_project(folder), create=True)
    store.seed_records(
        [(record["table"], rid, record["data"]) for rid, record in records.items()], actor="test"
    )
    store.close()
    return folder


def lint_json(folder: Path, *args: str) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(app, ["lint", "-p", str(folder), *args, "--json"])
    return result.exit_code, json.loads(result.stdout)


def test_the_example_lints_clean(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks")
    result = runner.invoke(app, ["lint", "-p", str(folder)])
    assert result.exit_code == 0, result.output
    assert result.stdout == "frameworks: 22 records, 0 errors, 0 warnings\n"
    assert result.stderr == ""


def test_json_counts_the_records_in_each_table(tmp_path: Path) -> None:
    code, payload = lint_json(make_register(tmp_path / "frameworks"))
    assert code == 0
    assert payload == {
        "ok": True,
        "data": {
            "project": "frameworks",
            "records": {"licences": 4, "frameworks": 8, "releases": 10},
            "warnings": [],
        },
        "errors": [],
    }


def test_every_broken_record_is_reported_and_exits_3(tmp_path: Path) -> None:
    folder = make_register(
        tmp_path / "frameworks",
        F001={"licence": "L999", "async_support": "sometimes"},
        F002={"first_pypi_release": "2010-04-31"},
    )
    code, payload = lint_json(folder)
    assert code == 3
    assert payload["ok"] is False
    assert payload["data"] is None
    assert [(e["rid"], e["field"], e["code"]) for e in payload["errors"]] == [
        ("F001", "licence", "record.link"),
        ("F001", "async_support", "record.vocab"),
        ("F002", "first_pypi_release", "record.date"),
    ]
    assert {e["severity"] for e in payload["errors"]} == {"error"}


def test_people_see_each_problem_on_stderr(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks", F001={"licence": "L999"})
    result = runner.invoke(app, ["lint", "-p", str(folder)])
    assert result.exit_code == 3
    assert result.stderr == "F001.licence: L999 doesn't exist\n"
    assert result.stdout == "frameworks: 22 records, 1 error, 0 warnings\n"


def test_lint_warnings_never_fail(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks", F001={"summary": "A **bold** framework."})
    result = runner.invoke(app, ["lint", "-p", str(folder)])
    assert result.exit_code == 0
    assert result.stderr == "warning: F001.summary: No Markdown in cells\n"
    assert result.stdout == "frameworks: 22 records, 0 errors, 1 warning\n"

    code, payload = lint_json(folder)
    assert code == 0
    assert [(w["rid"], w["code"], w["severity"]) for w in payload["data"]["warnings"]] == [
        ("F001", "record.lint", "warning")
    ]


def test_errors_carry_the_warnings_too(tmp_path: Path) -> None:
    folder = make_register(
        tmp_path / "frameworks", F001={"summary": "A **bold** framework.", "licence": "L999"}
    )
    code, payload = lint_json(folder)
    assert code == 3
    assert [(e["code"], e["severity"]) for e in payload["errors"]] == [
        ("record.lint", "warning"),
        ("record.link", "error"),
    ]


def test_table_checks_only_that_table(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks", F001={"licence": "L999"})
    code, payload = lint_json(folder, "--table", "licences")
    assert code == 0
    assert payload["data"]["records"] == {"licences": 4}
    code, _ = lint_json(folder, "-t", "frameworks")
    assert code == 3


def test_an_unknown_table_suggests_one(tmp_path: Path) -> None:
    code, payload = lint_json(make_register(tmp_path / "frameworks"), "--table", "licence")
    assert code == 1
    [error] = payload["errors"]
    assert error["code"] == "schema.unknown_table"
    assert "did you mean 'licences'?" in error["message"]


def retire(folder: Path, rid: str) -> None:
    store = open_store(load_project(folder))
    record = store.get(rid)
    assert record
    store.retire_record(rid, expected_version=record.version, actor="test")
    store.close()


def test_retired_records_are_left_out(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks", R0001={"version": 6})
    assert lint_json(folder)[0] == 3
    retire(folder, "R0001")  # nothing links to a release
    code, payload = lint_json(folder)
    assert code == 0
    assert payload["data"]["records"]["releases"] == 9


def test_a_link_to_a_retired_record_is_reported(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks")
    retire(folder, "F001")
    code, payload = lint_json(folder)
    assert code == 3
    linking = {(e["rid"], e["field"], e["code"]) for e in payload["errors"]}
    assert ("R0001", "framework", "record.link") in linking
    assert all(e["message"] == "F001 is retired" for e in payload["errors"])


def test_unique_values_clash_both_ways(tmp_path: Path) -> None:
    code, payload = lint_json(make_register(tmp_path / "frameworks", F002={"name": "Django"}))
    assert code == 3
    assert [(e["rid"], e["field"], e["code"]) for e in payload["errors"]] == [
        ("F001", "name", "record.unique"),
        ("F002", "name", "record.unique"),
    ]
    assert payload["errors"][0]["message"] == "'Django' is already the name of F002"


def test_a_retired_record_frees_its_unique_value(tmp_path: Path) -> None:
    folder = make_register(tmp_path / "frameworks", L004={"name": "MIT License"})
    assert lint_json(folder)[0] == 3
    retire(folder, "L004")  # no framework uses L004
    assert lint_json(folder)[0] == 0


def test_a_value_of_the_wrong_type_clashes_with_nothing(tmp_path: Path) -> None:
    code, payload = lint_json(make_register(tmp_path / "frameworks", F002={"name": ["Django"]}))
    assert code == 3
    assert [(e["rid"], e["code"]) for e in payload["errors"]] == [("F002", "record.wrong_type")]


class CountingReader:
    """A store that counts the reads lint makes."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.reads: list[str] = []

    def get(self, rid: str) -> Record | None:
        self.reads.append("get")
        return self.store.get(rid)

    def list_records(self, table: str, **options: Any) -> list[Record]:
        self.reads.append("list_records")
        return self.store.list_records(table, **options)


def test_lint_reads_each_table_once_not_once_per_record(tmp_path: Path) -> None:
    # Validating against the store would scan a table per unique value, which
    # is quadratic; lint reads the register once and checks it in memory.
    project = load_project(make_register(tmp_path / "frameworks"))
    store = open_store(project)
    reader = CountingReader(store)
    lint_register(project.schema, reader)
    store.close()
    assert reader.reads == ["list_records"] * len(project.schema.tables)


def test_a_missing_store_is_store_not_found(tmp_path: Path) -> None:
    folder = tmp_path / "frameworks"
    shutil.copytree(EXAMPLE, folder, ignore=COPY_IGNORE)
    code, payload = lint_json(folder)
    assert code == 1
    [error] = payload["errors"]
    assert error["code"] == "store.not_found"
    assert "doesn't exist" in error["message"]


def test_a_missing_project_is_reported(tmp_path: Path) -> None:
    code, payload = lint_json(tmp_path)
    assert code == 1
    assert [e["code"] for e in payload["errors"]] == ["project.not_found"]


def test_lint_register_refuses_an_unknown_table(tmp_path: Path) -> None:
    project = load_project(make_register(tmp_path / "frameworks"))
    store = open_store(project)
    with pytest.raises(KeyError):
        lint_register(project.schema, store, "nothing")
    store.close()
