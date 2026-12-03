"""Record validation: every check in watchbook.core.validate, against a real store."""

from collections.abc import Iterator
from typing import Any

import pytest

from watchbook.core import Violation, errors, has_value, validate_record, validate_records
from watchbook.schema import Schema
from watchbook.store import Record, Store
from watchbook.store.sql import SqlStore

SCHEMA = Schema.model_validate(
    {
        "tables": {
            "things": {
                "label": "Things",
                "description": "Things.",
                "id_pattern": "T{n:03}",
                "name_field": "name",
                "fields": {
                    "name": {
                        "type": "text",
                        "required": True,
                        "unique": True,
                        "max_len": 10,
                        "description": "Name.",
                    },
                    "notes": {"type": "longtext", "description": "Notes."},
                    "done": {"type": "bool", "description": "Done."},
                    "on": {"type": "date", "description": "Day."},
                    "home": {"type": "url", "description": "Home page."},
                    "size": {"type": "enum", "vocab": ["small", "large"], "description": "Size."},
                    "tags": {"type": "multienum", "vocab": ["a", "b"], "description": "Tags."},
                    "owner": {"type": "link", "to": "people", "description": "Owner."},
                    "parts": {"type": "multilink", "to": "things", "description": "Parts."},
                    "score": {"type": "text", "derived": True, "description": "Derived."},
                },
            },
            "people": {
                "label": "People",
                "description": "People.",
                "id_pattern": "P{n:02}",
                "name_field": "name",
                "fields": {"name": {"type": "text", "description": "Name."}},
            },
        },
        "lint": {"banned": [{"pattern": "\\*\\*", "message": "No Markdown"}]},
    }
)


@pytest.fixture
def store() -> Iterator[Store]:
    store = SqlStore("sqlite://")
    store.seed_records(
        [
            ("people", "P01", {"name": "Ada"}),
            ("people", "P02", {"name": "Retired"}),
            ("things", "T001", {"name": "Taken"}),
        ],
        actor="test",
    )
    retired = store.get("P02")
    assert retired
    store.retire_record("P02", expected_version=retired.version, actor="test")
    yield store
    store.close()


def codes(store: Store, data: dict[str, Any], rid: str = "T002") -> list[tuple[str, str | None]]:
    return [(v.code, v.field) for v in validate_record(SCHEMA, "things", rid, data, store)]


def test_a_valid_record_has_no_violations(store: Store) -> None:
    data = {
        "name": "Widget",
        "notes": "Line one.\nLine two.",
        "done": False,
        "on": "2026-11-25",
        "home": "https://example.org/widget",
        "size": "small",
        "tags": ["a", "b"],
        "owner": "P01",
        "parts": ["T001", "T002"],
    }
    assert codes(store, data) == []


@pytest.mark.parametrize("empty", [None, "", []])
def test_empty_values_count_as_missing(store: Store, empty: Any) -> None:
    assert codes(store, {"name": "Widget", "on": empty, "tags": empty}) == []
    assert codes(store, {"name": empty}) == [("record.required", "name")]


@pytest.mark.parametrize(
    ("value", "present"), [(None, False), ("", False), ([], False), (False, True), ("x", True)]
)
def test_has_value(value: Any, present: bool) -> None:
    assert has_value(value) is present


def test_id_must_fit_the_table(store: Store) -> None:
    assert codes(store, {"name": "Widget"}, rid="P03") == [("record.id", None)]
    assert codes(store, {"name": "Widget"}, rid="T02") == [("record.id", None)]


def test_unknown_field_suggests_a_name(store: Store) -> None:
    [violation] = validate_record(SCHEMA, "things", "T002", {"name": "W", "nots": "x"}, store)
    assert violation.code == "record.unknown_field"
    assert "did you mean 'notes'?" in violation.message


def test_derived_fields_are_never_stored(store: Store) -> None:
    assert codes(store, {"name": "W", "score": "high"}) == [("record.derived", "score")]
    [violation] = validate_record(SCHEMA, "things", "T002", {"name": "W", "score": "high"}, store)
    assert violation.message == "score is derived, so it can't hold a stored value"


def test_unknown_table_raises(store: Store) -> None:
    with pytest.raises(KeyError):
        validate_record(SCHEMA, "nothing", "T002", {}, store)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("name", 3, "record.wrong_type"),
        ("name", "Two\nlines", "record.line_break"),
        ("name", "Eleven char", "record.max_len"),
        ("notes", ["x"], "record.wrong_type"),
        ("done", "yes", "record.wrong_type"),
        ("done", 1, "record.wrong_type"),
        ("on", "2026-02-30", "record.date"),
        ("on", "20261125", "record.date"),
        ("on", "2026-11-25T10:00:00", "record.date"),
        ("on", 20261125, "record.wrong_type"),
        ("home", "http://example.org", "record.url"),
        ("home", "https://", "record.url"),
        ("home", "https://example.org/a b", "record.url"),
        ("home", "example.org", "record.url"),
        ("size", "medium", "record.vocab"),
        ("size", ["small"], "record.wrong_type"),
        ("tags", ["a", "c"], "record.vocab"),
        ("tags", "a", "record.wrong_type"),
        ("owner", "P99", "record.link"),
        ("owner", "P02", "record.link"),
        ("owner", "T001", "record.link"),
        ("owner", ["P01"], "record.wrong_type"),
        ("parts", ["T001", "T999"], "record.link"),
        ("parts", "T001", "record.wrong_type"),
    ],
)
def test_bad_values(store: Store, field: str, value: Any, code: str) -> None:
    data = {"name": "Widget", field: value}
    assert codes(store, data) == [(code, field)]


def test_messages_name_the_problem(store: Store) -> None:
    data = {"name": "Widget", "size": "smal", "owner": "P02", "parts": ["T999"]}
    messages = {v.field: v.message for v in validate_record(SCHEMA, "things", "T002", data, store)}
    assert messages == {
        "size": "'smal' isn't in the vocab; did you mean 'small'?",
        "owner": "P02 is retired",
        "parts": "T999 doesn't exist",
    }


def test_unique_values_clash_with_other_records_only(store: Store) -> None:
    [violation] = validate_record(SCHEMA, "things", "T002", {"name": "Taken"}, store)
    assert (violation.code, violation.message) == (
        "record.unique",
        "'Taken' is already the name of T001",
    )
    # The record's own stored value isn't a clash, so an update validates.
    assert codes(store, {"name": "Taken"}, rid="T001") == []


def test_retired_records_free_their_unique_values(store: Store) -> None:
    taken = store.get("T001")
    assert taken
    store.retire_record("T001", expected_version=taken.version, actor="test")
    assert codes(store, {"name": "Taken"}) == []


def test_lint_warns_but_never_errs(store: Store) -> None:
    violations = validate_record(SCHEMA, "things", "T002", {"name": "**W**"}, store)
    assert violations == [Violation("record.lint", "No Markdown", "T002", "name", "warning")]
    assert errors(violations) == []


def test_lint_warns_even_when_the_value_has_other_problems(store: Store) -> None:
    assert codes(store, {"name": "**Too long**"}) == [
        ("record.max_len", "name"),
        ("record.lint", "name"),
    ]


def test_a_list_holding_a_unique_value_is_no_clash(store: Store) -> None:
    # The store keeps whatever it is given, so a seed can hold a list here.
    store.create_record("things", "T003", {"name": ["Widget"]}, actor="test")
    assert codes(store, {"name": "Widget"}) == []


def test_every_problem_is_reported(store: Store) -> None:
    data = {"name": "", "on": "soon", "home": "ftp://x", "extra": 1}
    assert sorted(codes(store, data)) == [
        ("record.date", "on"),
        ("record.required", "name"),
        ("record.unknown_field", "extra"),
        ("record.url", "home"),
    ]


def batch_codes(store: Store, *batch: tuple[str, dict[str, Any]]) -> list[tuple[str, str | None]]:
    return [(v.rid, v.code) for v in validate_records(SCHEMA, "things", batch, store)]


def test_each_link_value_is_checked_on_its_own(store: Store) -> None:
    # A value of the wrong form doesn't hide a well-formed ID that names no record.
    data = {"name": "Widget", "parts": ["Txyz", "T999", "T001", "P01"]}
    found = [
        (v.code, v.value, v.message) for v in validate_record(SCHEMA, "things", "T002", data, store)
    ]
    assert found == [
        ("record.link", "Txyz", "'Txyz' isn't an ID in table 'things'"),
        ("record.link", "T999", "T999 doesn't exist"),
        ("record.link", "P01", "'P01' isn't an ID in table 'things'"),
    ]


def test_only_link_problems_name_a_value(store: Store) -> None:
    data = {"name": "Widget", "size": "medium", "owner": "P99"}
    values = {v.field: v.value for v in validate_record(SCHEMA, "things", "T002", data, store)}
    assert values == {"size": None, "owner": "P99"}


def test_a_batch_may_link_to_records_not_yet_stored(store: Store) -> None:
    batch = [("T002", {"name": "A", "parts": ["T003"]}), ("T003", {"name": "B"})]
    assert batch_codes(store, *batch) == []


def test_records_in_a_batch_clash_with_each_other(store: Store) -> None:
    batch = [("T002", {"name": "Same"}), ("T003", {"name": "Same"})]
    assert batch_codes(store, *batch) == [("T002", "record.unique"), ("T003", "record.unique")]


def test_a_batch_replaces_the_stored_copies(store: Store) -> None:
    # T001 is stored as "Taken"; renaming it frees the name in the same batch.
    batch = [("T001", {"name": "Renamed"}), ("T002", {"name": "Taken"})]
    assert batch_codes(store, *batch) == []


class CountingReader:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.reads: list[tuple[str, str]] = []

    def get(self, rid: str) -> Record | None:
        self.reads.append(("get", rid))
        return self.store.get(rid)

    def list_records(self, table: str) -> list[Record]:
        self.reads.append(("list_records", table))
        return self.store.list_records(table)


def test_a_batch_reads_its_table_once_and_each_target_once(store: Store) -> None:
    reader = CountingReader(store)
    batch = [(f"T{n:03}", {"name": f"N{n}", "owner": "P01"}) for n in range(2, 12)]
    assert validate_records(SCHEMA, "things", batch, reader) == []
    assert reader.reads == [("list_records", "things"), ("get", "P01")]


def test_violation_reads_as_where_and_what() -> None:
    assert str(Violation("record.required", "name is required", "T002", "name")) == (
        "T002.name: name is required"
    )
    assert str(Violation("record.id", "bad", "X1")) == "X1: bad"
