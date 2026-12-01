"""The SQL store with real-shaped data: the example register, and a register of 1,000 records."""

import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from watchbook.store.sql import SqlStore

EXAMPLE = Path(__file__).parents[2] / "examples" / "frameworks"
TABLES = ("licences", "frameworks", "releases")

# Search must feel instant in the review UI. The best of several runs is timed,
# so a busy CI machine doesn't fail the test on one slow run.
SEARCH_BUDGET_SECONDS = 0.1
TIMED_RUNS = 5


def as_stored(record: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """A YAML record as the store holds it: its ID apart, dates as YYYY-MM-DD text.

    The seed import (a later story) does this conversion; here it is done by hand.
    """
    data = {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in record.items()
        if key != "id"
    }
    return record["id"], data


def example_records() -> dict[str, list[tuple[str, dict[str, Any]]]]:
    return {
        table: [
            as_stored(r) for r in yaml.safe_load((EXAMPLE / f"records/{table}.yaml").read_text())
        ]
        for table in TABLES
    }


def test_example_register_round_trips(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'w.db'}"
    expected = example_records()
    store = SqlStore(url, create=True)
    with store.transaction():
        for table, rows in expected.items():
            for rid, data in rows:
                store.create_record(table, rid, data, actor="test")
    store.close()

    reopened = SqlStore(url)
    for table, rows in expected.items():
        assert [(r.rid, r.data) for r in reopened.list_records(table)] == rows
        for rid, data in rows:
            stored = reopened.get(rid)
            assert stored is not None
            assert (stored.table, stored.data, stored.version) == (table, data, 1)
    reopened.close()


def synthetic_framework(n: int) -> dict[str, Any]:
    """A made-up framework record, shaped like the example's."""
    return {
        "name": f"Framework {n:04}",
        "summary": f"Synthetic web framework number {n} for the scale test.",
        "licence": f"L{n % 7:03}",
        "first_pypi_release": f"20{10 + n % 15}-0{1 + n % 9}-1{n % 10}",
        "stars_band": ["<1k", "1k-10k", "10k-50k", "50k+"][n % 4],
        "tags": ["async", "api"] if n % 10 == 0 else ["micro"],
        "status": "maintenance" if n % 50 == 0 else "active",
    }


@pytest.fixture(scope="module")
def large_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SqlStore]:
    store = SqlStore(f"sqlite:///{tmp_path_factory.mktemp('scale') / 'w.db'}", create=True)
    with store.transaction():
        for table, rows in example_records().items():
            for rid, data in rows:
                store.create_record(table, rid, data, actor="test")
        for n in range(1000, 2000):
            store.create_record("frameworks", f"F{n}", synthetic_framework(n), actor="test")
    yield store
    store.close()


def best_time(action: Callable[[], object]) -> float:
    timings = []
    for _ in range(TIMED_RUNS):
        start = time.perf_counter()
        action()
        timings.append(time.perf_counter() - start)
    return min(timings)


def test_large_register_holds_every_record(large_store: SqlStore) -> None:
    frameworks = large_store.list_records("frameworks")

    assert len(frameworks) == len(example_records()["frameworks"]) + 1000
    expected = {f"F{n}": synthetic_framework(n) for n in range(1000, 2000)}
    assert {record.rid: record.data for record in frameworks if record.rid in expected} == expected
    assert large_store.get("F1500") is not None
    assert len(large_store.list_records("frameworks", where={"status": "maintenance"})) >= 20


@pytest.mark.parametrize(
    ("text", "table", "count"),
    [
        ("framework 1234", None, 1),
        ("number 199", None, 10),
        ("async", "frameworks", None),
        ("no such text anywhere", None, 0),
    ],
    ids=["one name", "summaries", "list values in one table", "no match"],
)
def test_search_of_a_large_register_is_quick(
    large_store: SqlStore, text: str, table: str | None, count: int | None
) -> None:
    found = large_store.search(text, table=table)
    if count is not None:
        assert len(found) == count
    else:
        assert len(found) >= 100

    seconds = best_time(lambda: large_store.search(text, table=table))

    assert seconds < SEARCH_BUDGET_SECONDS, f"search for {text!r} took {seconds * 1000:.0f} ms"
