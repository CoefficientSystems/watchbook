"""The contract every store must meet.

Each test runs against every store in STORES. A new store (Postgres, files)
joins by adding an entry there; it is done when this file passes.
"""

import copy
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from watchbook.store import (
    Candidate,
    CandidateNotFound,
    Claim,
    Event,
    PageText,
    Proposal,
    ProposalNotFound,
    Record,
    RecordExists,
    RecordNotFound,
    RegisterNotEmpty,
    Review,
    Source,
    SourceNotFound,
    Store,
    StoreError,
    StoreState,
    VersionConflict,
)
from watchbook.store.interface import Confidence, Origin
from watchbook.store.sql import SqlStore

START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)


class Clock:
    """A clock that moves on one second each time it is read."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


# Typed as Store, so pyright checks each one meets the whole interface.
STORES: dict[str, Callable[[Path, Clock], Store]] = {
    "sqlite-memory": lambda _, clock: SqlStore("sqlite://", clock=clock),
    "sqlite-file": lambda tmp, clock: SqlStore(
        f"sqlite:///{tmp / 'w.db'}", create=True, clock=clock
    ),
}

DJANGO = {
    "name": "Django",
    "licence": "L001",
    "first_pypi_release": "2010-05-17",
    "tags": ["full-stack"],
    "status": "active",
}
FASTAPI = {
    "name": "FastAPI",
    "licence": "L002",
    "built_on": ["F004"],
    "tags": ["api", "async"],
    "status": "active",
}
STARLETTE = {"name": "Starlette", "licence": "L001", "tags": ["async"], "status": "maintenance"}


@pytest.fixture(params=list(STORES))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Store]:
    opened = STORES[request.param](tmp_path, Clock())
    yield opened
    opened.close()


@pytest.fixture
def frameworks(store: Store) -> Store:
    for rid, data in [("F001", DJANGO), ("F003", FASTAPI), ("F004", STARLETTE)]:
        store.create_record("frameworks", rid, data, actor="test")
    store.create_record(
        "licences", "L001", {"name": "BSD 3-Clause", "permissive": True}, actor="test"
    )
    return store


def rids(found: list[Record]) -> list[str]:
    return [record.rid for record in found]


def ids(
    found: list[Event] | list[Proposal] | list[Review] | list[Claim] | list[Candidate],
) -> list[int]:
    return [row.id for row in found]


def at(seconds: int) -> datetime:
    """The time the test clock gives on its ``seconds``-th reading."""
    return START + timedelta(seconds=seconds)


def propose_status(store: Store, rid: str, value: str) -> Proposal:
    return store.add_proposal(
        kind="set", table="frameworks", origin="cli", rid=rid, field="status", value=value
    )


# Creating and reading


def test_created_record_reads_back(store: Store) -> None:
    created = store.create_record("frameworks", "F001", DJANGO, actor="test")

    assert store.get("F001") == created
    assert created == Record(
        table="frameworks",
        rid="F001",
        data=DJANGO,
        version=1,
        created_at=START + timedelta(seconds=1),
        updated_at=START + timedelta(seconds=1),
        retired_at=None,
    )


def test_unknown_id_reads_as_none(store: Store) -> None:
    assert store.get("F999") is None


def test_ids_are_unique_across_tables(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")

    with pytest.raises(RecordExists, match="F001"):
        store.create_record("releases", "F001", {"version": "1.0"}, actor="test")


def test_data_is_stored_as_given(store: Store) -> None:
    data = {
        "name": "Straße 🚀",
        "permissive": False,
        "tags": [],
        "notes": 'Quotes " and back\\slashes',
        "nested": {"a": [1, 2.5, None]},
    }
    original = copy.deepcopy(data)
    store.create_record("things", "T001", data, actor="test")
    data["name"] = "changed after create"

    stored = store.get("T001")
    assert stored is not None
    assert stored.data == original


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        ({"score": float("nan")}, "Out of range float"),
        ({"score": float("inf")}, "Out of range float"),
        ({"released": date(2026, 11, 20)}, "date is not JSON serializable"),
        ({"tags": {"a", "b"}}, "set is not JSON serializable"),
        ({"nested": {1: "one"}}, "every object key must be text"),
    ],
    ids=["nan", "infinity", "date", "set", "number key"],
)
def test_values_json_cant_hold_are_refused(
    store: Store, data: dict[str, object], problem: str
) -> None:
    with pytest.raises(StoreError, match=f"data can't be stored as JSON: .*{problem}"):
        store.create_record("things", "T001", data, actor="test")

    assert store.get("T001") is None
    assert store.list_events() == []


def test_every_json_argument_is_checked(store: Store) -> None:
    store.create_record("things", "T001", {}, actor="test")
    proposal = store.add_proposal(kind="set", table="things", origin="cli", rid="T001")
    source = store.source_for(URL)
    nan = float("nan")

    for name, write in [
        ("data", lambda: store.update_record("T001", {"x": nan}, expected_version=1, actor="a")),
        ("value", lambda: store.add_proposal(kind="set", table="t", origin="cli", value=nan)),
        (
            "evidence",
            lambda: store.add_proposal(kind="set", table="t", origin="cli", evidence=nan),
        ),
        ("quote_check", lambda: store.set_quote_check(proposal.id, nan)),
        (
            "final_value",
            lambda: store.add_review(
                proposal_id=proposal.id, decision="edit", reviewer="a", final_value=nan
            ),
        ),
        (
            "value",
            lambda: store.add_claim(
                table="t", rid="T001", field="f", value=nan, source_id=source.id, quote="q"
            ),
        ),
    ]:
        with pytest.raises(StoreError, match=f"^{name} can't be stored as JSON"):
            write()


def test_every_closed_list_argument_is_checked(store: Store) -> None:
    """A value outside a closed list is refused with the argument's name and allowed values."""
    store.create_record("things", "T001", {}, actor="test")
    proposal = store.add_proposal(kind="set", table="things", origin="cli", rid="T001")
    source = store.source_for(URL)
    bad: Any = "bogus"

    for name, write in [
        ("kind", lambda: store.add_proposal(kind=bad, table="t", origin="cli")),
        ("origin", lambda: store.add_proposal(kind="set", table="t", origin=bad)),
        (
            "confidence",
            lambda: store.add_proposal(kind="set", table="t", origin="cli", confidence=bad),
        ),
        ("status", lambda: store.set_proposal_status(proposal.id, bad)),
        ("decision", lambda: store.add_review(proposal_id=proposal.id, decision=bad, reviewer="a")),
        (
            "confidence",
            lambda: store.add_claim(
                table="t",
                rid="T001",
                field="f",
                value=1,
                source_id=source.id,
                quote="q",
                confidence=bad,
            ),
        ),
    ]:
        with pytest.raises(StoreError, match=f"^{name} must be one of .*, not 'bogus'$"):
            write()

    assert store.get_proposal(proposal.id) == proposal
    assert store.list_reviews(proposal.id) == []
    assert store.list_claims() == []
    assert len(store.list_proposals()) == 1


def test_rows_are_read_only_and_hash_by_identity(frameworks: Store) -> None:
    record = frameworks.get("F001")
    proposal = frameworks.add_proposal(
        kind="create",
        table="frameworks",
        origin="cli",
        fields={"name": "Flask"},
        proposer_meta={"model": "synthetic"},
    )
    assert record is not None

    with pytest.raises(TypeError):
        record.data["status"] = "archived"  # type: ignore[index]
    with pytest.raises(TypeError):
        proposal.fields["name"] = "Bottle"  # type: ignore[index]
    with pytest.raises(TypeError):
        proposal.proposer_meta["model"] = "other"  # type: ignore[index]
    assert {record, frameworks.get("F001")} == {record}
    assert len({proposal, frameworks.get_proposal(proposal.id)}) == 1


def test_a_row_read_from_the_store_can_be_written_back(frameworks: Store) -> None:
    record = frameworks.get("F001")
    assert record is not None
    proposal = frameworks.add_proposal(
        kind="create", table="frameworks", origin="cli", fields=record.data, value=record.data
    )

    assert frameworks.update_record("F001", record.data, expected_version=1, actor="a") == record
    copied = frameworks.create_record(
        "frameworks", "F009", proposal.fields or {}, actor="a", proposal_id=proposal.id
    )
    assert copied.data == DJANGO
    assert frameworks.add_proposal(
        kind="set", table="frameworks", origin="cli", proposer_meta=proposal.proposer_meta
    )


def test_tuples_come_back_as_lists(store: Store) -> None:
    store.create_record("things", "T001", {"tags": ("a", "b")}, actor="test")

    stored = store.get("T001")
    assert stored is not None
    assert stored.data == {"tags": ["a", "b"]}


def test_filter_on_a_number_too_large_for_sqlite_is_refused(store: Store) -> None:
    with pytest.raises(ValueError, match="too large"):
        store.list_records("things", where={"count": 2**63})


# Updating and retiring


def test_update_replaces_data_and_bumps_the_version(store: Store) -> None:
    created = store.create_record("frameworks", "F001", DJANGO, actor="test")

    updated = store.update_record(
        "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="test"
    )

    assert (updated.version, updated.data["status"]) == (2, "maintenance")
    assert updated.created_at == created.created_at
    assert updated.updated_at > created.updated_at
    assert store.get("F001") == updated


def test_update_from_an_old_version_is_refused(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.update_record(
        "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="test"
    )

    with pytest.raises(VersionConflict, match="F001 is at version 2, not 1"):
        store.update_record(
            "F001", {**DJANGO, "status": "archived"}, expected_version=1, actor="test"
        )
    stored = store.get("F001")
    assert stored is not None
    assert (stored.version, stored.data["status"]) == (2, "maintenance")


def test_update_of_an_unknown_record_is_refused(store: Store) -> None:
    with pytest.raises(RecordNotFound, match="F999"):
        store.update_record("F999", DJANGO, expected_version=1, actor="test")


def test_retired_record_keeps_its_data_and_is_hidden_from_lists(frameworks: Store) -> None:
    retired = frameworks.retire_record("F004", expected_version=1, actor="test")

    assert retired.version == 2
    assert retired.retired_at is not None
    assert retired.data == STARLETTE
    assert frameworks.get("F004") == retired
    assert rids(frameworks.list_records("frameworks")) == ["F001", "F003"]
    assert rids(frameworks.list_records("frameworks", include_retired=True)) == [
        "F001",
        "F003",
        "F004",
    ]


def test_retire_time_comes_from_the_clock(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")

    retired = store.retire_record("F001", expected_version=1, actor="test")

    assert retired.retired_at == retired.updated_at == at(2)
    assert store.get("F001") == retired


def test_retiring_twice_does_nothing(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    first = store.retire_record("F001", expected_version=1, actor="test")

    again = store.retire_record("F001", expected_version=2, actor="test")

    assert again == first
    assert [e.op for e in store.list_events(rid="F001")] == ["create", "retire"]


def test_retire_from_an_old_version_is_refused(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.update_record(
        "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="test"
    )

    with pytest.raises(VersionConflict):
        store.retire_record("F001", expected_version=1, actor="test")
    stored = store.get("F001")
    assert stored is not None
    assert stored.retired_at is None


def test_unretire_brings_a_record_back_as_it_was(frameworks: Store) -> None:
    frameworks.retire_record("F004", expected_version=1, actor="test")

    back = frameworks.unretire_record("F004", expected_version=2, actor="reviewer")

    assert back.version == 3
    assert back.retired_at is None
    assert back.data == STARLETTE
    assert back.updated_at > back.created_at
    assert frameworks.get("F004") == back
    assert rids(frameworks.list_records("frameworks")) == ["F001", "F003", "F004"]
    assert rids(frameworks.search("starlette")) == ["F004"]
    unretire = frameworks.list_events()[-1]
    assert (unretire.op, unretire.rid, unretire.field, unretire.actor) == (
        "unretire",
        "F004",
        None,
        "reviewer",
    )
    assert (unretire.before, unretire.after, unretire.version) == (None, None, 3)
    assert unretire.at == back.updated_at


def test_unretiring_a_live_record_does_nothing(store: Store) -> None:
    created = store.create_record("frameworks", "F001", DJANGO, actor="test")

    again = store.unretire_record("F001", expected_version=1, actor="test")

    assert again == created
    assert [e.op for e in store.list_events(rid="F001")] == ["create"]


def test_unretire_from_an_old_version_is_refused(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.retire_record("F001", expected_version=1, actor="test")

    with pytest.raises(VersionConflict):
        store.unretire_record("F001", expected_version=1, actor="test")
    stored = store.get("F001")
    assert stored is not None
    assert stored.retired_at is not None
    assert [e.op for e in store.list_events(rid="F001")] == ["create", "retire"]


def test_unretire_refuses_a_missing_record_or_proposal(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.retire_record("F001", expected_version=1, actor="test")

    with pytest.raises(RecordNotFound, match="F999"):
        store.unretire_record("F999", expected_version=1, actor="test")
    with pytest.raises(ProposalNotFound, match="99"):
        store.unretire_record("F001", expected_version=2, actor="test", proposal_id=99)
    stored = store.get("F001")
    assert stored is not None and stored.retired_at is not None


def test_an_unretire_and_its_event_roll_back_together(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.retire_record("F001", expected_version=1, actor="test")

    with pytest.raises(RuntimeError), store.transaction():
        store.unretire_record("F001", expected_version=2, actor="test")
        raise RuntimeError("the core fails before the transaction ends")

    stored = store.get("F001")
    assert stored is not None
    assert (stored.version, stored.retired_at is not None) == (2, True)
    assert [e.op for e in store.list_events()] == ["create", "retire"]


def test_a_record_can_be_retired_again_after_an_unretire(store: Store, tmp_path: Path) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.retire_record("F001", expected_version=1, actor="test")
    store.unretire_record("F001", expected_version=2, actor="test")

    again = store.retire_record("F001", expected_version=3, actor="test")

    assert (again.version, again.retired_at) == (4, again.updated_at)
    assert [e.op for e in store.list_events(rid="F001")] == [
        "create",
        "retire",
        "unretire",
        "retire",
    ]
    other = STORES["sqlite-memory"](tmp_path, Clock())
    other.load(store.dump())
    assert other.dump() == store.dump()
    assert other.get("F001") == again
    other.close()


# Listing and filtering


def test_list_gives_one_table_in_creation_order(frameworks: Store) -> None:
    assert rids(frameworks.list_records("frameworks")) == ["F001", "F003", "F004"]
    assert rids(frameworks.list_records("licences")) == ["L001"]
    assert frameworks.list_records("releases") == []


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ({"licence": "L001"}, ["F001", "F004"]),
        ({"tags": "async"}, ["F003", "F004"]),
        ({"licence": "L001", "tags": "async"}, ["F004"]),
        ({"built_on": None}, ["F001", "F004"]),
        ({"first_pypi_release": "2010-05-17"}, ["F001"]),
        ({"status": "archived"}, []),
        ({"no_such_field": "x"}, []),
    ],
    ids=["equals", "list holds", "both", "absent", "date", "no match", "unknown field"],
)
def test_list_filters_on_field_values(
    frameworks: Store, where: dict[str, object], expected: list[str]
) -> None:
    assert rids(frameworks.list_records("frameworks", where=where)) == expected


def test_a_none_filter_matches_every_kind_of_empty_field(store: Store) -> None:
    for rid, data in [
        ("T001", {}),
        ("T002", {"tags": None}),
        ("T003", {"tags": ""}),
        ("T004", {"tags": []}),
        ("T005", {"tags": ["api"]}),
        ("T006", {"tags": "api"}),
    ]:
        store.create_record("things", rid, data, actor="test")

    assert rids(store.list_records("things", where={"tags": None})) == [
        "T001",
        "T002",
        "T003",
        "T004",
    ]


def test_list_filters_on_bools(frameworks: Store) -> None:
    assert rids(frameworks.list_records("licences", where={"permissive": True})) == ["L001"]
    assert frameworks.list_records("licences", where={"permissive": False}) == []


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ({"flag": True}, ["T001"]),
        ({"flag": 1}, []),
        ({"count": True}, []),
        ({"count": 1}, ["T001"]),
        ({"count": 1.0}, ["T001"]),
        ({"flags": True}, ["T001"]),
        ({"flags": 1}, []),
        ({"counts": True}, []),
        ({"counts": 1}, ["T001"]),
        ({"code": 1}, []),
    ],
    ids=[
        "true",
        "1 is not true",
        "true is not 1",
        "1",
        "1.0 is 1",
        "list holds true",
        "list: 1 is not true",
        "list: true is not 1",
        "list holds 1",
        "1 is not '1'",
    ],
)
def test_list_filters_keep_bools_numbers_and_text_apart(
    store: Store, where: dict[str, object], expected: list[str]
) -> None:
    store.create_record(
        "things",
        "T001",
        {"flag": True, "count": 1, "flags": [True], "counts": [1], "code": "1"},
        actor="test",
    )

    assert rids(store.list_records("things", where=where)) == expected


def test_list_refuses_a_field_name_with_a_quote(store: Store) -> None:
    with pytest.raises(ValueError, match="field names"):
        store.list_records("things", where={'say"hi': "x"})


def test_list_filter_only_looks_inside_lists(store: Store) -> None:
    store.create_record("things", "T001", {"size": {"value": "large"}}, actor="test")

    assert store.list_records("things", where={"size": "large"}) == []


def test_list_refuses_a_filter_on_a_list_or_mapping(frameworks: Store) -> None:
    with pytest.raises(TypeError, match="tags"):
        frameworks.list_records("frameworks", where={"tags": ["api"]})


# Searching


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("django", ["F001"]),
        ("ASYNC", ["F003", "F004"]),
        ("f004", ["F003", "F004"]),
        ("licence", []),
        ("%", []),
        ("_", []),
    ],
    ids=[
        "ignores case",
        "searches lists",
        "searches links and IDs",
        "skips keys",
        "percent",
        "underscore",
    ],
)
def test_search_matches_text_values(frameworks: Store, text: str, expected: list[str]) -> None:
    assert rids(frameworks.search(text, table="frameworks")) == expected


def test_search_spans_tables_unless_told_otherwise(frameworks: Store) -> None:
    assert rids(frameworks.search("l001")) == ["F001", "F004", "L001"]
    assert rids(frameworks.search("bsd")) == ["L001"]


def test_search_matches_a_record_by_its_own_id(frameworks: Store) -> None:
    assert rids(frameworks.search("l001", table="licences")) == ["L001"]
    assert rids(frameworks.search("f003")) == ["F003"]
    assert frameworks.search("f003", table="licences") == []


@pytest.mark.parametrize("text", ["", "   "], ids=["empty", "blank"])
def test_blank_search_gives_every_record_in_scope(frameworks: Store, text: str) -> None:
    frameworks.retire_record("F004", expected_version=1, actor="test")

    assert rids(frameworks.search(text)) == ["F001", "F003", "L001"]
    assert rids(frameworks.search(text, table="frameworks")) == ["F001", "F003"]
    assert rids(frameworks.search(text, include_retired=True)) == ["F001", "F003", "F004", "L001"]


def test_search_folds_case_beyond_ascii(store: Store) -> None:
    store.create_record("things", "T001", {"name": "Straße"}, actor="test")
    store.create_record("things", "T002", {"name": "ÉCOLE"}, actor="test")

    assert rids(store.search("STRASSE")) == ["T001"]
    assert rids(store.search("école")) == ["T002"]


def test_search_skips_retired_records_unless_asked(frameworks: Store) -> None:
    frameworks.retire_record("F001", expected_version=1, actor="test")

    assert frameworks.search("django") == []
    assert rids(frameworks.search("django", include_retired=True)) == ["F001"]


# Transactions


def test_writes_in_a_transaction_commit_together(store: Store) -> None:
    with store.transaction():
        store.create_record("frameworks", "F001", DJANGO, actor="test")
        store.create_record("frameworks", "F003", FASTAPI, actor="test")
        assert rids(store.list_records("frameworks")) == ["F001", "F003"]

    assert rids(store.list_records("frameworks")) == ["F001", "F003"]


def test_failed_transaction_writes_nothing(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")

    with pytest.raises(RecordExists), store.transaction():
        store.update_record(
            "F001", {**DJANGO, "status": "archived"}, expected_version=1, actor="test"
        )
        store.create_record("frameworks", "F003", FASTAPI, actor="test")
        store.create_record("frameworks", "F001", DJANGO, actor="test")

    stored = store.get("F001")
    assert stored is not None
    assert (stored.version, stored.data["status"]) == (1, "active")
    assert store.get("F003") is None


def test_nested_transaction_commits_only_with_the_outer_one(store: Store) -> None:
    with pytest.raises(RuntimeError), store.transaction():
        store.create_record("frameworks", "F001", DJANGO, actor="test")
        with store.transaction():
            store.create_record("frameworks", "F003", FASTAPI, actor="test")
        raise RuntimeError("outer fails after the inner one ended")

    assert store.list_records("frameworks") == []
    assert store.list_events() == []


def test_failed_nested_transaction_undoes_only_its_own_writes(store: Store) -> None:
    with store.transaction():
        store.create_record("frameworks", "F001", DJANGO, actor="test")
        with pytest.raises(RuntimeError), store.transaction():
            store.create_record("frameworks", "F003", FASTAPI, actor="test")
            raise RuntimeError("the inner one fails; the caller carries on")
        store.create_record("frameworks", "F004", STARLETTE, actor="test")

    assert rids(store.list_records("frameworks")) == ["F001", "F004"]
    assert [e.rid for e in store.list_events()] == ["F001", "F004"]


def test_conflict_in_a_nested_transaction_leaves_the_outer_one_going(frameworks: Store) -> None:
    """The bulk-accept shape: try each change in its own savepoint, carry on after a conflict."""
    frameworks.update_record(
        "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="other"
    )

    with frameworks.transaction():
        with pytest.raises(VersionConflict), frameworks.transaction():
            frameworks.update_record(
                "F001", {**DJANGO, "status": "archived"}, expected_version=1, actor="bulk"
            )
        frameworks.update_record(
            "F003", {**FASTAPI, "status": "archived"}, expected_version=1, actor="bulk"
        )

    f001, f003 = frameworks.get("F001"), frameworks.get("F003")
    assert f001 is not None and f003 is not None
    assert (f001.data["status"], f003.data["status"]) == ("maintenance", "archived")
    assert [e.rid for e in frameworks.list_events(op="set")] == ["F001", "F003"]


def test_a_change_and_its_events_roll_back_together(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")

    with pytest.raises(RuntimeError), store.transaction():
        store.update_record(
            "F001", {**DJANGO, "status": "archived"}, expected_version=1, actor="test"
        )
        raise RuntimeError("the core fails before the transaction ends")

    assert [e.op for e in store.list_events()] == ["create"]
    stored = store.get("F001")
    assert stored is not None
    assert stored.version == 1


# History: record changes log their own events


def test_create_logs_one_event_with_the_data(store: Store) -> None:
    proposal = propose_status(store, "F001", "active")

    store.create_record("frameworks", "F001", DJANGO, actor="preethi", proposal_id=proposal.id)

    [event] = store.list_events()
    assert event == Event(
        id=event.id,
        at=at(2),
        actor="preethi",
        op="create",
        table="frameworks",
        rid="F001",
        field=None,
        before=None,
        after=DJANGO,
        proposal_id=proposal.id,
        version=1,
    )


def test_update_logs_one_event_per_changed_field(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    changed = {**DJANGO, "status": "maintenance", "tags": ["full-stack", "orm"], "summary": "x"}
    del changed["licence"]

    store.update_record("F001", changed, expected_version=1, actor="reviewer")

    sets = [(e.op, e.field, e.before, e.after, e.actor) for e in store.list_events()[1:]]
    assert sets == [
        ("set", "licence", "L001", None, "reviewer"),
        ("set", "status", "active", "maintenance", "reviewer"),
        ("set", "summary", None, "x", "reviewer"),
        ("set", "tags", ["full-stack"], ["full-stack", "orm"], "reviewer"),
    ]
    assert {e.at for e in store.list_events()[1:]} == {at(2)}
    assert {e.version for e in store.list_events()[1:]} == {2}


def test_retire_logs_one_event(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")

    store.retire_record("F001", expected_version=1, actor="reviewer")

    retire = store.list_events()[-1]
    assert (retire.op, retire.field, retire.actor) == ("retire", None, "reviewer")
    assert retire.version == 2


@pytest.mark.parametrize(
    ("before", "after"),
    [(True, 1), (1, 1.0), ("1", 1), (None, False), ([], None)],
    ids=["true is not 1", "1 is not 1.0", "text is not a number", "null is not false", "empty"],
)
def test_values_are_compared_as_json(store: Store, before: object, after: object) -> None:
    store.create_record("things", "T001", {"v": before}, actor="test")

    updated = store.update_record("T001", {"v": after}, expected_version=1, actor="test")

    assert updated.version == 2
    assert [e.field for e in store.list_events(op="set")] == ["v"]


def test_update_that_changes_nothing_does_nothing(store: Store) -> None:
    created = store.create_record("frameworks", "F001", DJANGO, actor="test")

    same = store.update_record("F001", dict(DJANGO), expected_version=1, actor="test")

    assert same == created
    assert len(store.list_events()) == 1


def test_missing_field_counts_as_none(store: Store) -> None:
    store.create_record("things", "T001", {"a": None, "b": 1}, actor="test")

    same = store.update_record("T001", {"b": 1}, expected_version=1, actor="test")

    assert same.version == 1
    assert len(store.list_events()) == 1


def test_update_that_changes_nothing_still_checks_the_version(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="test")
    store.update_record("F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="t")

    with pytest.raises(VersionConflict):
        store.update_record(
            "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="t"
        )


def test_retired_record_can_still_be_updated(frameworks: Store) -> None:
    frameworks.retire_record("F004", expected_version=1, actor="test")

    updated = frameworks.update_record(
        "F004", {**STARLETTE, "status": "archived"}, expected_version=2, actor="test"
    )

    assert (updated.version, updated.data["status"]) == (3, "archived")
    assert updated.retired_at is not None


def test_write_for_an_unknown_proposal_is_refused(store: Store) -> None:
    with pytest.raises(ProposalNotFound, match="99"):
        store.create_record("frameworks", "F001", DJANGO, actor="a", proposal_id=99)
    assert store.get("F001") is None
    store.create_record("frameworks", "F001", DJANGO, actor="a")
    with pytest.raises(ProposalNotFound, match="99"):
        store.update_record("F001", {"name": "x"}, expected_version=1, actor="a", proposal_id=99)
    with pytest.raises(ProposalNotFound, match="99"):
        store.retire_record("F001", expected_version=1, actor="a", proposal_id=99)
    assert len(store.list_events()) == 1


# Seeding: the one write that logs a single event for many records


SEED = [
    ("licences", "L001", {"name": "BSD 3-Clause", "permissive": True}),
    ("frameworks", "F001", DJANGO),
    ("frameworks", "F003", FASTAPI),
]


def test_seed_fills_an_empty_register_with_one_event(store: Store) -> None:
    event = store.seed_records(SEED, actor="preethi")

    assert event == Event(
        id=event.id,
        at=at(1),
        actor="preethi",
        op="seed",
        table=None,
        rid=None,
        field=None,
        before=None,
        after={"records": {"licences": 1, "frameworks": 2}},
        proposal_id=None,
        version=None,
    )
    assert store.list_events() == [event]
    assert rids(store.list_records("frameworks")) == ["F001", "F003"]
    django = store.get("F001")
    assert django is not None
    assert (django.data, django.version, django.created_at) == (DJANGO, 1, event.at)


def test_seeded_records_change_like_any_other(store: Store) -> None:
    store.seed_records(SEED, actor="preethi")

    store.update_record(
        "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="reviewer"
    )

    assert [(e.op, e.field) for e in store.list_events()] == [("seed", None), ("set", "status")]


def test_seed_is_refused_once_the_register_has_records(store: Store) -> None:
    store.create_record("licences", "L009", {"name": "Other"}, actor="test")
    store.retire_record("L009", expected_version=1, actor="test")

    with pytest.raises(RegisterNotEmpty):
        store.seed_records(SEED, actor="preethi")
    assert store.get("F001") is None


@pytest.mark.parametrize(
    ("seed", "error"),
    [
        ([*SEED, ("frameworks", "F001", STARLETTE)], RecordExists),
        ([*SEED, ("frameworks", "F004", {"score": float("nan")})], StoreError),
        ([], ValueError),
    ],
    ids=["repeated ID", "bad value", "nothing"],
)
def test_bad_seed_writes_nothing(store: Store, seed: list, error: type[Exception]) -> None:
    with pytest.raises(error):
        store.seed_records(seed, actor="preethi")

    assert store.list_records("frameworks") == []
    assert store.list_events() == []


# Replacing a seed nobody has built on (ADR 9)

RESEED = [
    ("licences", "L001", {"name": "MIT", "permissive": True}),
    ("frameworks", "F004", STARLETTE),
]


def test_replace_seed_swaps_an_unused_seed(store: Store) -> None:
    store.seed_records(SEED, actor="preethi")

    event = store.replace_seed(RESEED, actor="chen")

    assert (event.op, event.actor, event.after) == (
        "seed",
        "chen",
        {"records": {"licences": 1, "frameworks": 1}},
    )
    assert store.list_events() == [event]
    assert [(r.rid, r.data, r.version) for r in store.list_records("frameworks")] == [
        ("F004", STARLETTE, 1)
    ]
    assert store.get("F001") is None
    licence = store.get("L001")
    assert licence is not None
    assert licence.data == {"name": "MIT", "permissive": True}


def test_replace_seed_on_an_empty_register_seeds_it(store: Store) -> None:
    event = store.replace_seed(SEED, actor="chen")

    assert store.list_events() == [event]
    assert rids(store.list_records("frameworks")) == ["F001", "F003"]


def test_replace_seed_seeds_an_empty_register_that_holds_other_work(store: Store) -> None:
    # As seed_records does: an empty register is seeded whatever else it holds (ADR 9).
    store.source_for("https://example.org/django")

    event = store.replace_seed(SEED, actor="chen")

    assert store.list_events() == [event]
    assert rids(store.list_records("frameworks")) == ["F001", "F003"]


def _edit(store: Store) -> None:
    store.update_record(
        "F001", {**DJANGO, "status": "maintenance"}, expected_version=1, actor="reviewer"
    )


def _create(store: Store) -> None:
    store.create_record("frameworks", "F004", STARLETTE, actor="reviewer")


def _retire(store: Store) -> None:
    store.retire_record("F003", expected_version=1, actor="reviewer")


def _propose(store: Store) -> None:
    propose_status(store, "F001", "maintenance")


def _cite(store: Store) -> None:
    store.source_for("https://example.org/django")


def _find(store: Store) -> None:
    find(store)


@pytest.mark.parametrize(
    "build_on",
    [_edit, _create, _retire, _propose, _cite, _find],
    ids=["edit", "create", "retire", "proposal", "source", "candidate"],
)
def test_replace_seed_is_refused_once_someone_has_built_on_it(
    store: Store, build_on: Callable[[Store], None]
) -> None:
    store.seed_records(SEED, actor="preethi")
    build_on(store)
    before = store.dump()

    with pytest.raises(RegisterNotEmpty, match="can't be replaced"):
        store.replace_seed(RESEED, actor="chen")

    assert store.dump() == before


def test_replace_seed_is_refused_for_records_that_were_not_seeded(store: Store) -> None:
    store.create_record("frameworks", "F001", DJANGO, actor="preethi")
    before = store.dump()

    with pytest.raises(RegisterNotEmpty, match="can't be replaced"):
        store.replace_seed(RESEED, actor="chen")

    assert store.dump() == before


@pytest.mark.parametrize(
    ("seed", "error"),
    [
        ([*RESEED, ("frameworks", "F004", DJANGO)], RecordExists),
        ([*RESEED, ("frameworks", "F005", {"score": float("nan")})], StoreError),
        ([], ValueError),
    ],
    ids=["repeated ID", "bad value", "nothing"],
)
def test_a_replacement_that_fails_its_checks_keeps_the_old_seed(
    store: Store, seed: list, error: type[Exception]
) -> None:
    store.seed_records(SEED, actor="preethi")
    before = store.dump()

    with pytest.raises(error):
        store.replace_seed(seed, actor="chen")

    assert store.dump() == before


def test_events_list_in_order_and_filter(store: Store) -> None:
    seed = store.seed_records(SEED, actor="a")
    store.create_record("frameworks", "F004", STARLETTE, actor="a")
    store.retire_record("F001", expected_version=1, actor="a")

    everything = store.list_events()
    assert [(e.op, e.rid) for e in everything] == [
        ("seed", None),
        ("create", "F004"),
        ("retire", "F001"),
    ]
    assert ids(everything) == sorted(ids(everything))
    assert [e.rid for e in store.list_events(table="frameworks")] == ["F004", "F001"]
    assert [e.op for e in store.list_events(rid="F001")] == ["retire"]
    assert store.list_events(op="seed") == [seed]
    assert store.list_events(table="licences") == []


# Proposals


def test_proposal_starts_pending_with_defaults(store: Store) -> None:
    proposal = propose_status(store, "F001", "maintenance")

    assert proposal == Proposal(
        id=proposal.id,
        kind="set",
        table="frameworks",
        rid="F001",
        field="status",
        record_version=None,
        current_value=None,
        value="maintenance",
        fields=None,
        origin="cli",
        run=None,
        confidence=None,
        reason="",
        evidence=None,
        quote_check=None,
        proposer_meta={},
        note="",
        status="pending",
        created_at=at(1),
    )
    assert store.get_proposal(proposal.id) == proposal


def test_proposal_keeps_every_value_given(store: Store) -> None:
    proposal = store.add_proposal(
        kind="create",
        table="frameworks",
        origin="ingest",
        rid="F005",
        fields={"name": "Flask", "tags": ["micro"]},
        run="2026-11-19-pypi",
        confidence="high",
        reason="Listed on PyPI",
        evidence=[{"url": "https://pypi.org/project/flask/", "quote": "Flask"}],
        quote_check={"found": True},
        proposer_meta={"model": "synthetic"},
        note="first pass",
    )

    assert store.get_proposal(proposal.id) == proposal
    assert proposal.fields == {"name": "Flask", "tags": ["micro"]}
    assert (proposal.run, proposal.confidence, proposal.reason) == (
        "2026-11-19-pypi",
        "high",
        "Listed on PyPI",
    )
    assert proposal.evidence == [{"url": "https://pypi.org/project/flask/", "quote": "Flask"}]
    assert proposal.proposer_meta == {"model": "synthetic"}


def test_proposal_keeps_the_record_version_it_was_made_against(frameworks: Store) -> None:
    record = frameworks.get("F001")
    assert record is not None

    proposal = frameworks.add_proposal(
        kind="set",
        table="frameworks",
        origin="cli",
        rid="F001",
        field="status",
        record_version=record.version,
        current_value="active",
        value="maintenance",
    )

    stored = frameworks.get_proposal(proposal.id)
    assert stored is not None
    assert stored.record_version == 1


@pytest.mark.parametrize(
    "value", [False, 0, "", []], ids=["false", "zero", "empty text", "empty list"]
)
def test_proposal_keeps_empty_looking_values(store: Store, value: object) -> None:
    proposal = store.add_proposal(
        kind="set", table="t", origin="mcp", rid="T001", field="f", value=value
    )

    stored = store.get_proposal(proposal.id)
    assert stored is not None
    assert stored.value == value
    assert type(stored.value) is type(value)


def test_unknown_proposal_reads_as_none(store: Store) -> None:
    assert store.get_proposal(99) is None


def test_proposals_list_in_order_and_filter(store: Store) -> None:
    django = propose_status(store, "F001", "maintenance")
    fastapi = propose_status(store, "F003", "archived")
    name = store.add_proposal(
        kind="set", table="frameworks", origin="mcp", rid="F001", field="name", value="Django"
    )
    licence = store.add_proposal(kind="retire", table="licences", origin="lint", rid="L001")
    store.set_proposal_status(fastapi.id, "rejected")
    store.set_proposal_status(licence.id, "stale")

    assert ids(store.list_proposals()) == [django.id, fastapi.id, name.id, licence.id]
    assert ids(store.list_proposals(status="pending")) == [django.id, name.id]
    assert ids(store.list_proposals(status=["rejected", "stale"])) == [fastapi.id, licence.id]
    assert ids(store.list_proposals(table="licences")) == [licence.id]
    assert ids(store.list_proposals(rid="F001")) == [django.id, name.id]
    assert ids(store.list_proposals(rid="F001", field="status")) == [django.id]
    assert store.list_proposals(status=[]) == []


def test_proposals_filter_by_origin_run_confidence_and_quote_result(store: Store) -> None:
    def add(origin: Origin, run: str | None, confidence: Confidence | None, result: str) -> int:
        return store.add_proposal(
            kind="set",
            table="frameworks",
            origin=origin,
            rid="F001",
            field="status",
            value="archived",
            run=run,
            confidence=confidence,
            quote_check={"result": result},
        ).id

    verified = add("mcp", "nightly", "high", "verified")
    not_found = add("mcp", "nightly", "low", "not_found")
    by_hand = add("cli", None, None, "verified")
    unchecked = store.add_proposal(kind="retire", table="licences", origin="cli", rid="L001").id

    assert ids(store.list_proposals(origin="mcp")) == [verified, not_found]
    assert ids(store.list_proposals(origin="cli")) == [by_hand, unchecked]
    assert ids(store.list_proposals(run="nightly")) == [verified, not_found]
    assert ids(store.list_proposals(confidence="high")) == [verified]
    assert ids(store.list_proposals(quote_result="verified")) == [verified, by_hand]
    assert ids(store.list_proposals(origin="mcp", quote_result="verified")) == [verified]
    assert store.list_proposals(run="weekly") == []


def test_status_change_touches_only_the_status(store: Store) -> None:
    proposal = store.add_proposal(
        kind="set",
        table="frameworks",
        origin="cli",
        rid="F001",
        field="status",
        value="maintenance",
        quote_check={"found": True},
        note="from the release notes",
    )

    accepted = store.set_proposal_status(proposal.id, "accepted")

    assert accepted.status == "accepted"
    assert accepted == Proposal(**{**vars(proposal), "status": "accepted"})
    assert store.get_proposal(proposal.id) == accepted


def test_quote_check_is_replaced(store: Store) -> None:
    proposal = store.add_proposal(
        kind="set", table="t", origin="cli", rid="T001", field="f", quote_check={"found": False}
    )

    rechecked = store.set_quote_check(proposal.id, {"found": True, "at": "2026-11-19"})

    assert rechecked.quote_check == {"found": True, "at": "2026-11-19"}
    assert rechecked.status == "pending"
    assert store.get_proposal(proposal.id) == rechecked


def test_changing_an_unknown_proposal_is_refused(store: Store) -> None:
    with pytest.raises(ProposalNotFound, match="99"):
        store.set_proposal_status(99, "accepted")
    with pytest.raises(ProposalNotFound, match="99"):
        store.set_quote_check(99, {"found": True})


# Reviews


def test_review_reads_back_as_given(store: Store) -> None:
    proposal = propose_status(store, "F001", "maintenance")

    review = store.add_review(
        proposal_id=proposal.id,
        decision="edit",
        reviewer="preethi",
        final_value="archived",
        note="archived, not maintenance",
        spot_check=True,
        seed=42,
    )

    assert review == Review(
        id=review.id,
        proposal_id=proposal.id,
        decision="edit",
        final_value="archived",
        reviewer="preethi",
        note="archived, not maintenance",
        spot_check=True,
        bulk=False,
        seed=42,
        decided_at=at(2),
    )


def test_a_bulk_review_is_marked_with_its_seed(store: Store) -> None:
    proposal = propose_status(store, "F001", "maintenance")

    review = store.add_review(
        proposal_id=proposal.id, decision="accept", reviewer="a", bulk=True, seed=7
    )

    assert (review.bulk, review.seed, review.spot_check) == (True, 7, False)
    assert store.list_reviews(proposal.id) == [review]


def test_reviews_list_for_one_proposal_in_order(store: Store) -> None:
    django = propose_status(store, "F001", "maintenance")
    fastapi = propose_status(store, "F003", "archived")
    first = store.add_review(proposal_id=django.id, decision="accept", reviewer="a")
    other = store.add_review(proposal_id=fastapi.id, decision="reject", reviewer="a")
    second = store.add_review(
        proposal_id=django.id, decision="accept", reviewer="b", spot_check=True
    )

    assert ids(store.list_reviews(django.id)) == [first.id, second.id]
    assert ids(store.list_reviews(fastapi.id)) == [other.id]
    assert (first.spot_check, first.bulk, first.seed) == (False, False, None)
    assert store.list_reviews(99) == []
    assert ids(store.list_reviews()) == [first.id, other.id, second.id]


def test_review_of_an_unknown_proposal_is_refused(store: Store) -> None:
    with pytest.raises(ProposalNotFound, match="99"):
        store.add_review(proposal_id=99, decision="accept", reviewer="a")


# Sources and claims

URL = "https://www.djangoproject.com/"


def test_new_url_adds_a_source(store: Store) -> None:
    source = store.source_for(URL, title="Django")

    assert source == Source(id=source.id, url=URL, title="Django", first_seen=at(1))
    assert store.get_source(source.id) == source


def test_known_url_gives_the_same_source_unchanged(store: Store) -> None:
    first = store.source_for(URL, title="Django")

    assert store.source_for(URL) == first
    assert store.source_for(URL, title="A later title") == first
    assert store.source_for(URL + "download/") != first


def test_unknown_source_reads_as_none(store: Store) -> None:
    assert store.get_source(99) is None


# Page text

HASH = "sha256:" + "ab" * 32


def test_new_page_text_reads_back_by_hash(store: Store) -> None:
    text = store.add_page_text(HASH, "Django is a high-level Python web framework.")

    assert text == PageText(
        id=text.id,
        text_hash=HASH,
        text="Django is a high-level Python web framework.",
        first_seen=at(1),
    )
    assert store.get_page_text(HASH) == text


def test_known_page_text_is_stored_once(store: Store) -> None:
    first = store.add_page_text(HASH, "Django")

    assert store.add_page_text(HASH, "Django") == first
    assert len(store.dump().page_texts) == 1


def test_unknown_page_text_reads_as_none(store: Store) -> None:
    assert store.get_page_text(HASH) is None


# The inbox

PAPER = {"doi": "10.1000/xyz", "url": "https://example.org/paper"}


def find(store: Store, title: str = "A paper", source: str = "fake") -> Candidate:
    return store.add_candidate(
        source=source, query="web frameworks", title=title, external_ids=PAPER
    )


def test_new_candidate_reads_back_with_status_new(store: Store) -> None:
    candidate = store.add_candidate(
        source="fake",
        query="web frameworks",
        title="A paper",
        external_ids=PAPER,
        date="2026-11-01",
        snippet="We compare web frameworks.",
        licence="CC-BY-4.0",
        payload={"score": 0.9},
    )

    assert candidate == Candidate(
        id=candidate.id,
        source="fake",
        query="web frameworks",
        title="A paper",
        external_ids=PAPER,
        date="2026-11-01",
        snippet="We compare web frameworks.",
        licence="CC-BY-4.0",
        payload={"score": 0.9},
        status="new",
        proposal_id=None,
        reason="",
        found_at=at(1),
        triaged_by=None,
        triaged_at=None,
    )
    assert store.get_candidate(candidate.id) == candidate
    with pytest.raises(TypeError):
        candidate.external_ids["doi"] = "changed"  # type: ignore[index]


def test_unknown_candidate_reads_as_none(store: Store) -> None:
    assert store.get_candidate(99) is None


def test_candidates_list_in_order_and_filter_on_status_and_source(store: Store) -> None:
    first, second, third = find(store, "One"), find(store, "Two", "other"), find(store, "Three")
    store.set_candidate_status(second.id, "dismissed", actor="preethi", reason="off topic")

    assert ids(store.list_candidates()) == [first.id, second.id, third.id]
    assert ids(store.list_candidates(status="new")) == [first.id, third.id]
    assert ids(store.list_candidates(status=["new", "dismissed"])) == [
        first.id,
        second.id,
        third.id,
    ]
    assert ids(store.list_candidates(source="other")) == [second.id]
    assert store.list_candidates(status="proposed", source="fake") == []


def test_triage_records_who_when_why_and_the_proposal(store: Store) -> None:
    candidate = find(store)
    proposal = propose_status(store, "F001", "active")

    dismissed = store.set_candidate_status(candidate.id, "dismissed", actor="preethi", reason="old")
    proposed = store.set_candidate_status(
        candidate.id, "proposed", actor="agent", proposal_id=proposal.id
    )

    assert (dismissed.status, dismissed.reason, dismissed.triaged_by) == (
        "dismissed",
        "old",
        "preethi",
    )
    assert dismissed.triaged_at == at(3)
    # Each decision replaces the last.
    assert (proposed.status, proposed.reason, proposed.proposal_id) == ("proposed", "", proposal.id)
    assert (proposed.triaged_by, proposed.triaged_at) == ("agent", at(4))
    assert store.get_candidate(candidate.id) == proposed


def test_triage_refuses_an_unknown_candidate_proposal_or_status(store: Store) -> None:
    candidate = find(store)
    bad: Any = "bogus"

    with pytest.raises(CandidateNotFound, match="99"):
        store.set_candidate_status(99, "dismissed", actor="preethi")
    with pytest.raises(ProposalNotFound, match="99"):
        store.set_candidate_status(candidate.id, "proposed", actor="agent", proposal_id=99)
    with pytest.raises(StoreError, match=r"^status must be one of .*, not 'bogus'$"):
        store.set_candidate_status(candidate.id, bad, actor="agent")
    assert store.get_candidate(candidate.id) == candidate


def test_candidate_values_json_cant_hold_are_refused(store: Store) -> None:
    with pytest.raises(StoreError, match=r"^payload can't be stored as JSON"):
        store.add_candidate(source="fake", query="q", title="t", external_ids={}, payload={1, 2})
    with pytest.raises(StoreError, match=r"^external_ids can't be stored as JSON"):
        store.add_candidate(
            source="fake", query="q", title="t", external_ids={"when": date(2026, 1, 1)}
        )
    assert store.list_candidates() == []


def test_claim_reads_back_as_given(store: Store) -> None:
    source = store.source_for(URL)
    proposal = propose_status(store, "F001", "active")

    claim = store.add_claim(
        table="frameworks",
        rid="F001",
        field="status",
        value="active",
        source_id=source.id,
        quote="Django is actively maintained",
        quote_check={"found": True},
        confidence="high",
        proposal_id=proposal.id,
    )

    assert claim == Claim(
        id=claim.id,
        table="frameworks",
        rid="F001",
        field="status",
        value="active",
        source_id=source.id,
        quote="Django is actively maintained",
        quote_check={"found": True},
        confidence="high",
        proposal_id=proposal.id,
        recorded_at=at(3),
    )


def test_claims_list_in_order_and_filter(store: Store) -> None:
    source = store.source_for(URL)

    def claim(rid: str, field: str) -> Claim:
        return store.add_claim(
            table="frameworks", rid=rid, field=field, value="x", source_id=source.id, quote="x"
        )

    status = claim("F001", "status")
    tags = claim("F001", "tags")
    other = claim("F003", "status")

    assert ids(store.list_claims()) == [status.id, tags.id, other.id]
    assert ids(store.list_claims(rid="F001")) == [status.id, tags.id]
    assert ids(store.list_claims(field="status")) == [status.id, other.id]
    assert ids(store.list_claims(table="frameworks", rid="F001", field="tags")) == [tags.id]
    assert store.list_claims(table="licences") == []


def test_claim_on_an_unknown_source_or_proposal_is_refused(store: Store) -> None:
    source = store.source_for(URL)

    with pytest.raises(SourceNotFound, match="no source has ID 99"):
        store.add_claim(table="t", rid="T001", field="f", value=1, source_id=99, quote="q")
    with pytest.raises(ProposalNotFound, match="99"):
        store.add_claim(
            table="t",
            rid="T001",
            field="f",
            value=1,
            source_id=source.id,
            quote="q",
            proposal_id=99,
        )
    assert store.list_claims() == []


# The whole state: dump and load (ADR 8)


def busy_register(store: Store) -> Store:
    """A register with a row of every kind: seeded and created records, a set, a
    retire, proposals, reviews, a source, a claim, page text and candidates."""
    store.seed_records(SEED, actor="preethi")
    proposal = propose_status(store, "F001", "maintenance")
    django = store.get("F001")
    assert django is not None
    store.update_record(
        "F001",
        {**django.data, "status": "maintenance"},
        expected_version=django.version,
        actor="reviewer",
        proposal_id=proposal.id,
    )
    store.add_review(proposal_id=proposal.id, decision="accept", reviewer="reviewer")
    store.set_proposal_status(proposal.id, "accepted")
    store.create_record("frameworks", "F004", STARLETTE, actor="agent")
    store.retire_record("F004", expected_version=1, actor="reviewer")
    propose_status(store, "F003", "archived")
    source = store.source_for(URL, title="Django")
    store.add_claim(
        table="frameworks",
        rid="F001",
        field="status",
        value="maintenance",
        source_id=source.id,
        quote="Django is in maintenance",
        quote_check={"found": True},
        confidence="high",
        proposal_id=proposal.id,
    )
    store.add_page_text(HASH, "Django is in maintenance mode.\nSecond line.")
    candidate = find(store)
    store.set_candidate_status(candidate.id, "proposed", actor="agent", proposal_id=proposal.id)
    find(store, "Another paper")
    return store


def test_empty_store_dumps_nothing(store: Store) -> None:
    assert store.dump() == StoreState((), (), (), (), (), ())


def test_dump_holds_every_row(store: Store) -> None:
    state = busy_register(store).dump()

    assert rids(list(state.records)) == ["L001", "F001", "F003", "F004"]
    assert list(state.events) == store.list_events()
    assert list(state.proposals) == store.list_proposals()
    assert [r.proposal_id for r in state.reviews] == [1]
    assert [s.url for s in state.sources] == [URL]
    assert list(state.claims) == store.list_claims()
    assert [t.text_hash for t in state.page_texts] == [HASH]
    assert list(state.candidates) == store.list_candidates()
    assert [c.status for c in state.candidates] == ["proposed", "new"]


@pytest.mark.parametrize("target", list(STORES))
def test_load_keeps_every_id_and_time(store: Store, tmp_path: Path, target: str) -> None:
    state = busy_register(store).dump()
    other = STORES[target](tmp_path / "other", Clock())  # create=True makes the folder

    other.load(state)

    assert other.dump() == state
    assert other.get("F004") == store.get("F004")
    assert other.list_records("frameworks") == store.list_records("frameworks")
    other.close()


def test_load_writes_no_events_of_its_own(store: Store, tmp_path: Path) -> None:
    other = STORES["sqlite-memory"](tmp_path, Clock())
    other.load(busy_register(store).dump())

    assert other.list_events() == store.list_events()
    other.close()


def test_store_keeps_working_after_a_load(store: Store, tmp_path: Path) -> None:
    other = STORES["sqlite-memory"](tmp_path, Clock())
    other.load(busy_register(store).dump())

    proposal = propose_status(other, "F003", "maintenance")
    fastapi = other.get("F003")
    assert fastapi is not None
    updated = other.update_record(
        "F003", {**fastapi.data, "status": "x"}, expected_version=1, actor="t"
    )

    assert proposal.id == max(p.id for p in store.list_proposals()) + 1
    assert updated.version == 2
    assert other.list_events()[-1].id == store.list_events()[-1].id + 1
    other.close()


@pytest.mark.parametrize(
    "fill",
    [
        lambda s: s.create_record("t", "T001", {}, actor="a"),
        lambda s: propose_status(s, "F001", "x"),
        lambda s: s.source_for(URL),
    ],
    ids=["a record", "a proposal", "a source"],
)
def test_load_refuses_a_store_holding_anything(
    store: Store, tmp_path: Path, fill: Callable[[Store], object]
) -> None:
    state = busy_register(STORES["sqlite-memory"](tmp_path, Clock())).dump()
    fill(store)
    before = store.dump()

    with pytest.raises(RegisterNotEmpty, match="already holds"):
        store.load(state)
    assert store.dump() == before


def test_load_refuses_a_repeated_record_id(store: Store) -> None:
    record = Record("t", "T001", {}, 1, START, START, None)

    with pytest.raises(RecordExists, match="T001"):
        store.load(StoreState((record, record), (), (), (), (), ()))
    assert store.dump() == StoreState((), (), (), (), (), ())


def test_load_refuses_a_dangling_reference_and_writes_nothing(store: Store) -> None:
    state = busy_register(STORES["sqlite-memory"](Path(), Clock())).dump()
    broken = StoreState(state.records, state.events, (), (), state.sources, ())
    reviews_only = StoreState((), (), (), state.reviews, (), ())

    with pytest.raises(StoreError, match="refers to a row that isn't there"):
        store.load(broken)
    with pytest.raises(StoreError, match="reviews"):
        store.load(reviews_only)
    assert store.dump() == StoreState((), (), (), (), (), ())


def test_load_refuses_a_value_it_cant_keep(store: Store) -> None:
    record = Record("t", "T001", {"when": date(2026, 1, 1)}, 1, START, START, None)

    with pytest.raises(StoreError, match="record T001 data can't be stored as JSON"):
        store.load(StoreState((record,), (), (), (), (), ()))
    assert store.dump() == StoreState((), (), (), (), (), ())
