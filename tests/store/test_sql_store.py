"""Opening a SQL store: creating tables, checking the store format and upgrading.

These are specific to SQLAlchemy and SQLite; the behaviour every store must
share is in the contract tests.
"""

import contextlib
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import fields
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, insert, inspect, select, text, update
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from watchbook.store import StoreBusy, StoreError, StoreFormatError, StoreState
from watchbook.store import sql as sql_module
from watchbook.store.format import FORMAT_KEY, prepare
from watchbook.store.sql import SqlStore, sqlite_engine
from watchbook.store.tables import STORE_FORMAT, UTCDateTime, events, meta, metadata

TABLES = {
    "meta",
    "records",
    "events",
    "proposals",
    "reviews",
    "sources",
    "claims",
    "page_texts",
    "candidates",
}


type EngineFor = Callable[[str], Engine]


def url_for(path: Path) -> str:
    return f"sqlite:///{path}"


@pytest.fixture
def engine_for() -> Iterator[EngineFor]:
    """Makes engines for URLs, and disposes of them all after the test."""
    made: list[Engine] = []

    def make(url: str) -> Engine:
        made.append(sqlite_engine(url))
        return made[-1]

    yield make
    for engine in made:
        engine.dispose()


def format_of(engine: Engine) -> str:
    with engine.connect() as connection:
        return connection.execute(select(meta.c.value).where(meta.c.key == FORMAT_KEY)).scalar_one()


def set_format(engine: Engine, value: str) -> None:
    with engine.begin() as connection:
        connection.execute(update(meta).where(meta.c.key == FORMAT_KEY).values(value=value))


def test_new_store_creates_every_table_at_the_current_format(
    tmp_path: Path, engine_for: EngineFor
) -> None:
    SqlStore(url_for(tmp_path / "w.db"), create=True).close()

    engine = engine_for(url_for(tmp_path / "w.db"))
    assert set(inspect(engine).get_table_names()) == TABLES == set(metadata.tables)
    assert format_of(engine) == str(STORE_FORMAT)


def test_store_opens_again_unchanged(tmp_path: Path, engine_for: EngineFor) -> None:
    url = url_for(tmp_path / "w.db")
    SqlStore(url, create=True).close()
    SqlStore(url).close()
    assert format_of(engine_for(url)) == str(STORE_FORMAT)


def test_newer_store_is_refused(tmp_path: Path, engine_for: EngineFor) -> None:
    url = url_for(tmp_path / "w.db")
    SqlStore(url, create=True).close()
    set_format(engine_for(url), str(STORE_FORMAT + 1))

    with pytest.raises(StoreFormatError, match="upgrade Watchbook"):
        SqlStore(url)


@pytest.mark.parametrize(
    ("change", "missing"),
    [
        ("ALTER TABLE events DROP COLUMN version", "column events.version"),
        ("DROP TABLE claims", "table claims"),
    ],
    ids=["a column", "a table"],
)
def test_a_store_made_before_format_1_changed_is_refused_by_name(
    tmp_path: Path, change: str, missing: str
) -> None:
    """Format 1 is edited in place until the first release (ADR 8), so a store
    made by an earlier build says format 1 but lacks what was added since."""
    path = tmp_path / "w.db"
    SqlStore(url_for(path), create=True).close()
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(change)
        connection.commit()

    with pytest.raises(StoreFormatError, match=f"has no {missing}") as raised:
        SqlStore(url_for(path))
    # The advice fits an existing project, where watchbook init refuses to run.
    assert "watchbook restore rebuilds one from a snapshot" in str(raised.value)
    assert "watchbook init makes one only for a new project" in str(raised.value)
    with closing(sqlite3.connect(path)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        columns = {row[1] for row in connection.execute("PRAGMA table_info(events)")}
    assert ("version" not in columns) == (missing == "column events.version"), "left as it was"
    assert ("claims" not in tables) == (missing == "table claims"), "left as it was"


@pytest.mark.parametrize(
    "setup",
    [
        "CREATE TABLE things (id INTEGER)",
        "CREATE TABLE meta (key TEXT, value TEXT)",
        "CREATE TABLE meta (key TEXT, value TEXT); INSERT INTO meta VALUES ('store_format', 'x')",
        "CREATE TABLE meta (key TEXT, value TEXT); INSERT INTO meta VALUES ('store_format', '²')",
    ],
    ids=["other tables", "no format", "format not a number", "format a unicode digit"],
)
def test_database_that_is_not_a_store_is_refused(
    tmp_path: Path, setup: str, engine_for: EngineFor
) -> None:
    engine = engine_for(url_for(tmp_path / "other.db"))
    with engine.begin() as connection:
        for statement in setup.split("; "):
            connection.execute(text(statement))

    with pytest.raises(StoreFormatError, match="isn't a Watchbook store"):
        prepare(engine)


def test_upgrade_steps_run_in_order(tmp_path: Path, engine_for: EngineFor) -> None:
    engine = engine_for(url_for(tmp_path / "w.db"))
    prepare(engine, create=True, current=1)
    ran: list[int] = []

    def step(version: int) -> None:
        ran.append(version)

    prepare(engine, current=3, upgrades={1: lambda _: step(1), 2: lambda _: step(2)})

    assert ran == [1, 2]
    assert format_of(engine) == "3"


def test_missing_upgrade_step_is_refused(tmp_path: Path, engine_for: EngineFor) -> None:
    engine = engine_for(url_for(tmp_path / "w.db"))
    prepare(engine, create=True, current=1)

    with pytest.raises(StoreFormatError, match="no upgrade step from store format 2"):
        prepare(engine, current=3, upgrades={1: lambda _: None})
    assert format_of(engine) == "1"


def test_failed_upgrade_leaves_the_store_as_it_was(tmp_path: Path, engine_for: EngineFor) -> None:
    engine = engine_for(url_for(tmp_path / "w.db"))
    prepare(engine, create=True, current=1)

    def broken(connection: Connection) -> None:
        connection.execute(text("CREATE TABLE added (id INTEGER)"))
        raise RuntimeError("step failed")

    with pytest.raises(RuntimeError, match="step failed"):
        prepare(engine, current=2, upgrades={1: broken})
    assert format_of(engine) == "1"
    assert "added" not in inspect(engine).get_table_names()


def test_foreign_keys_are_enforced(tmp_path: Path, engine_for: EngineFor) -> None:
    engine = engine_for(url_for(tmp_path / "w.db"))
    prepare(engine, create=True)
    row = {
        "at": datetime(2026, 11, 19, tzinfo=UTC),
        "actor": "preethi",
        "op": "set",
        "table": "frameworks",
        "rid": "F001",
        "proposal_id": 999,
    }
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(insert(events).values(row))


def test_connections_use_explicit_transactions(engine_for: EngineFor) -> None:
    """Pinned, so a change to Python's sqlite3 default can't break BEGIN or SAVEPOINT."""
    engine = engine_for("sqlite://")
    with engine.connect() as connection:
        dbapi = connection.connection.dbapi_connection
        assert dbapi is not None
        assert dbapi.autocommit == sqlite3.LEGACY_TRANSACTION_CONTROL
        assert dbapi.isolation_level is None


def test_in_memory_store_keeps_its_tables_across_connections(engine_for: EngineFor) -> None:
    engine = engine_for("sqlite://")
    prepare(engine, create=True)
    with engine.connect() as connection:
        assert set(inspect(connection).get_table_names()) == TABLES


def test_url_that_is_not_sqlite_is_refused() -> None:
    with pytest.raises(StoreError, match="only sqlite:// stores"):
        SqlStore("postgresql://localhost/watchbook")


def test_times_are_stored_in_utc_and_read_back_aware() -> None:
    column = UTCDateTime()
    dialect = sqlite.dialect()
    paris_winter = datetime(2026, 11, 19, 9, 30, tzinfo=timezone(timedelta(hours=1)))

    stored = column.process_bind_param(paris_winter, dialect)

    assert stored == "2026-11-19T08:30:00.000000Z"
    assert column.process_result_value(stored, dialect) == paris_winter


def test_naive_times_are_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        UTCDateTime().process_bind_param(datetime(2026, 11, 19), sqlite.dialect())


def test_writers_on_one_file_wait_for_each_other(tmp_path: Path) -> None:
    """Several stores writing to one file at once all succeed.

    Each transaction reads before it writes. Begun as a reader, two of them
    would deadlock and SQLite would fail one at once with "database is locked"
    rather than wait.
    """
    url = url_for(tmp_path / "w.db")
    SqlStore(url, create=True).close()
    errors: list[Exception] = []

    def write(who: str) -> None:
        store = SqlStore(url)
        try:
            for n in range(40):
                with store.transaction():
                    store.create_record("things", f"{who}{n}", {"n": n}, actor="test")
        except Exception as error:
            errors.append(error)
        finally:
            store.close()

    threads = [threading.Thread(target=write, args=(f"T{k}-",)) for k in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    store = SqlStore(url)
    assert len(store.list_records("things")) == len(store.list_events()) == 160
    store.close()


def test_stores_opened_at_once_on_a_new_file_all_open(tmp_path: Path) -> None:
    url = url_for(tmp_path / "new.db")
    errors: list[Exception] = []

    def open_and_close() -> None:
        try:
            SqlStore(url, create=True).close()
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=open_and_close) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []


def test_retire_time_is_stored_in_utc(tmp_path: Path, engine_for: EngineFor) -> None:
    paris_winter = datetime(2026, 11, 19, 9, 30, tzinfo=timezone(timedelta(hours=1)))
    url = url_for(tmp_path / "w.db")
    store = SqlStore(url, create=True, clock=lambda: paris_winter)
    store.create_record("things", "T001", {}, actor="test")
    retired = store.retire_record("T001", expected_version=1, actor="test")
    store.close()

    with engine_for(url).connect() as connection:
        stored = connection.execute(text("SELECT updated_at, retired_at FROM records")).one()
    assert tuple(stored) == ("2026-11-19T08:30:00.000000Z",) * 2
    assert retired.retired_at == paris_winter


def test_each_thread_has_its_own_transaction(tmp_path: Path) -> None:
    store = SqlStore(url_for(tmp_path / "w.db"), create=True)
    inside = threading.Event()
    tried = threading.Event()
    errors: list[Exception] = []

    def write_from_another_thread() -> None:
        inside.wait()
        try:
            store.create_record("things", "T002", {}, actor="test")
        except Exception as error:
            errors.append(error)
        finally:
            tried.set()

    other = threading.Thread(target=write_from_another_thread)
    other.start()
    with pytest.raises(RuntimeError), store.transaction():
        store.create_record("things", "T001", {}, actor="test")
        inside.set()
        # Give the other thread time to write. Joining this transaction, it would
        # finish at once; with its own, it waits for this one to end.
        tried.wait(timeout=0.5)
        raise RuntimeError("this thread's transaction fails")
    other.join()

    assert errors == []
    assert store.get("T001") is None
    assert store.get("T002") is not None
    store.close()


def test_readers_do_not_wait_for_a_writer(tmp_path: Path) -> None:
    url = url_for(tmp_path / "w.db")
    writer = SqlStore(url, create=True)
    reader = SqlStore(url)
    writer.create_record("things", "T001", {"n": 1}, actor="test")

    with writer.transaction():
        writer.update_record("T001", {"n": 2}, expected_version=1, actor="test")
        started = time.perf_counter()
        seen = reader.get("T001")
        waited = time.perf_counter() - started

    assert seen is not None
    assert seen.data == {"n": 1}
    assert waited < 1
    writer.close()
    reader.close()


def test_a_lock_held_too_long_raises_store_busy(tmp_path: Path) -> None:
    url = url_for(tmp_path / "w.db")
    first = SqlStore(url, create=True)
    second = SqlStore(url, busy_timeout=0.1)

    with first.transaction():
        first.create_record("things", "T001", {}, actor="test")
        with pytest.raises(StoreBusy, match="couldn't get the write lock"):
            second.create_record("things", "T002", {}, actor="test")

    assert second.get("T002") is None
    first.close()
    second.close()


def test_a_locked_store_blocks_readers_without_blaming_the_write_lock(tmp_path: Path) -> None:
    """A reader that can't read says the store was locked, not that it wanted the write lock.

    A connection in exclusive locking mode stands in for anything that stops
    readers, such as another process recovering the WAL after a crash.
    """
    path = tmp_path / "w.db"
    store = SqlStore(url_for(path), create=True, busy_timeout=0.1)
    store.create_record("things", "T001", {}, actor="test")
    store._engine.dispose()  # an idle pooled connection would stop the hog's exclusive lock
    hog = sqlite3.connect(path, isolation_level=None)
    hog.execute("PRAGMA locking_mode = EXCLUSIVE")
    hog.execute("BEGIN EXCLUSIVE")
    hog.execute("SELECT * FROM records").fetchall()
    try:
        with pytest.raises(StoreBusy, match="was locked by another connection") as reading:
            store.get("T001")
        with pytest.raises(StoreBusy, match="was locked by another connection") as opening:
            SqlStore(url_for(path), busy_timeout=0.1)
        for error in (reading, opening):
            assert "write lock" not in str(error.value)
    finally:
        hog.close()
        store.close()


def test_opening_a_store_does_not_wait_for_a_writer(tmp_path: Path) -> None:
    """Opening checks the format without the write lock, so a busy writer can't block it."""
    url = url_for(tmp_path / "w.db")
    writer = SqlStore(url, create=True)
    writer.create_record("things", "T001", {}, actor="test")

    with writer.transaction():
        writer.create_record("things", "T002", {}, actor="test")
        started = time.perf_counter()
        reader = SqlStore(url, busy_timeout=0.1)
        seen = reader.get("T001")
        waited = time.perf_counter() - started

    assert seen is not None
    assert waited < 1
    reader.close()
    writer.close()


def test_a_new_store_is_created_once_when_opened_at_once(tmp_path: Path) -> None:
    """Every opener re-checks under the write lock, so only one creates the tables."""
    url = url_for(tmp_path / "w.db")
    first = SqlStore(url, create=True)
    first.create_record("things", "T001", {}, actor="test")
    SqlStore(url, create=True).close()

    assert first.get("T001") is not None
    first.close()


def test_errors_not_about_the_database_pass_through_unchanged(tmp_path: Path) -> None:
    """A constraint error isn't a store error, and isn't made its own cause."""
    store = SqlStore(url_for(tmp_path / "w.db"), create=True)
    row = {"at": datetime(2026, 11, 20, tzinfo=UTC), "actor": "a", "op": "seed", "proposal_id": 99}

    with pytest.raises(IntegrityError) as error, store._errors(), store._engine.begin() as c:
        c.execute(insert(events).values(row))

    assert error.value.__cause__ is not error.value
    store.close()


def test_a_failing_savepoint_is_a_store_error(tmp_path: Path) -> None:
    """A savepoint's own statements (SAVEPOINT, RELEASE) fail as store errors too.

    The disk-full error stands in for a RELEASE that fails, which can't be
    provoked on demand. The outer transaction catches it and still commits.
    """
    store = SqlStore(url_for(tmp_path / "w.db"), create=True)
    full = sqlite3.OperationalError("database or disk is full")
    full.sqlite_errorcode = 13  # SQLITE_FULL

    with store.transaction():
        store.create_record("things", "T001", {}, actor="test")
        with pytest.raises(StoreError, match="is full") as error, store.transaction():
            store.create_record("things", "T002", {}, actor="test")
            raise OperationalError("RELEASE SAVEPOINT sa_savepoint_1", {}, full)

    assert type(error.value) is StoreError
    assert store.get("T001") is not None
    assert store.get("T002") is None
    store.close()


@pytest.mark.parametrize("timeout", [0, -1, float("nan")], ids=["zero", "negative", "nan"])
def test_busy_timeout_must_be_positive(tmp_path: Path, timeout: float) -> None:
    with pytest.raises(ValueError, match="busy_timeout"):
        SqlStore(url_for(tmp_path / "new" / "w.db"), create=True, busy_timeout=timeout)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize(("seconds", "ms"), [(12.5, 12500), (0.0001, 1)], ids=["seconds", "tiny"])
def test_busy_timeout_is_given_to_sqlite(tmp_path: Path, seconds: float, ms: int) -> None:
    store = SqlStore(url_for(tmp_path / "w.db"), create=True, busy_timeout=seconds)
    with store._engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == ms
    store.close()


def test_json_is_stored_as_readable_unicode(tmp_path: Path, engine_for: EngineFor) -> None:
    url = url_for(tmp_path / "w.db")
    store = SqlStore(url, create=True)
    store.create_record("things", "T001", {"name": "Straße 🚀"}, actor="test")
    store.close()

    with engine_for(url).connect() as connection:
        stored = connection.execute(text("SELECT data FROM records")).scalar_one()
    assert stored == '{"name": "Straße 🚀"}'


NOW = datetime(2026, 11, 20, tzinfo=UTC)

# A valid row for each table with a closed-list column, to change one value in.
VALID_ROWS: dict[str, dict[str, object]] = {
    "proposals": {
        "kind": "set",
        "table": "t",
        "origin": "cli",
        "reason": "",
        "proposer_meta": {},
        "note": "",
        "status": "pending",
        "created_at": NOW,
    },
    "events": {"at": NOW, "actor": "a", "op": "seed"},
    "reviews": {
        "proposal_id": 1,
        "decision": "accept",
        "reviewer": "a",
        "note": "",
        "spot_check": False,
        "bulk": False,
        "decided_at": NOW,
    },
    "claims": {
        "table": "t",
        "rid": "T1",
        "field": "f",
        "source_id": 1,
        "quote": "q",
        "recorded_at": NOW,
    },
}


@pytest.mark.parametrize(
    ("table", "column", "known"),
    [
        ("proposals", "kind", "set"),
        ("proposals", "origin", "cli"),
        ("proposals", "confidence", "high"),
        ("proposals", "status", "pending"),
        ("events", "op", "seed"),
        ("reviews", "decision", "accept"),
        ("claims", "confidence", "low"),
    ],
)
def test_closed_lists_are_checked_by_the_database(
    tmp_path: Path, table: str, column: str, known: str
) -> None:
    url = url_for(tmp_path / "w.db")
    store = SqlStore(url, create=True)
    store.add_proposal(kind="set", table="t", origin="cli")
    store.source_for("https://example.org/")
    store.close()
    engine = sqlite_engine(url)
    target = metadata.tables[table]

    with engine.begin() as connection:
        connection.execute(insert(target).values({**VALID_ROWS[table], column: known}))
    with pytest.raises(IntegrityError, match="CHECK constraint failed"), engine.begin() as c:
        c.execute(insert(target).values({**VALID_ROWS[table], column: "acepted"}))
    engine.dispose()


def test_running_out_of_connections_is_store_busy(tmp_path: Path) -> None:
    """Waiting for a pooled connection obeys the busy timeout, not SQLAlchemy's 30 s."""
    store = SqlStore(url_for(tmp_path / "w.db"), create=True, busy_timeout=0.2)
    held = []
    try:
        with pytest.raises(PoolTimeout):  # take every connection the pool will give
            for _ in range(100):
                held.append(store._engine.connect())
        started = time.perf_counter()
        with pytest.raises(StoreBusy, match="every connection"):
            store.get("T001")
        assert time.perf_counter() - started < 2
    finally:
        for connection in held:
            connection.close()
        store.close()


def test_dump_covers_every_table() -> None:
    """A new table must be added to StoreState, or snapshot and restore would lose it.

    The page-text table (ADR 8) will fail this until dump, load and the snapshot carry it.
    """
    assert set(metadata.tables) - {"meta"} == {f.name for f in fields(StoreState)}


# Replacing a seed (ADR 9): the one write that deletes

SEED = [("licences", "L001", {"name": "MIT"}), ("frameworks", "F001", {"name": "Django"})]
RESEED = [("licences", "L002", {"name": "Apache-2.0"})]


def _seeded(tmp_path: Path) -> SqlStore:
    store = SqlStore(url_for(tmp_path / "w.db"), create=True)
    store.seed_records(SEED, actor="preethi")
    return store


def _fail_after_the_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    # The new seed event is written last, after the delete and the insert.
    def refuse(*_: object, **__: object) -> None:
        raise StoreError("the disk is full")

    monkeypatch.setattr(sql_module, "_log", refuse)


def test_a_failure_after_the_delete_keeps_the_old_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _seeded(tmp_path)
    before = store.dump()
    _fail_after_the_delete(monkeypatch)

    with pytest.raises(StoreError, match="the disk is full"):
        store.replace_seed(RESEED, actor="chen")

    assert store.dump() == before
    store.close()


def test_a_failed_replacement_caught_inside_a_transaction_keeps_the_old_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _seeded(tmp_path)
    before = store.dump()
    _fail_after_the_delete(monkeypatch)

    # The caller catches the error and carries on, as docs/store.md allows.
    with store.transaction(), contextlib.suppress(StoreError):
        store.replace_seed(RESEED, actor="chen")

    assert store.dump() == before
    store.close()


def test_the_seed_guard_covers_every_table_that_holds_work() -> None:
    guarded = {table.name for table in sql_module.WORK_TABLES}

    assert guarded == set(metadata.tables) - {"meta", "records", "events"}


FORMAT_1 = Path(__file__).parents[1] / "fixtures" / "store" / "format-1.sql"


def format_1_store(path: Path, *extra: str) -> None:
    """A store as 0.1.0a1 and 0.1.0a2 made it, holding a retired record and a proposal
    that an event, a review and a claim refer to, then running ``extra`` statements."""
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(FORMAT_1.read_text())
        connection.executescript(
            """
            INSERT INTO records VALUES (1, 'frameworks', 'F001', '{"name": "Flask"}', 2,
                '2026-11-20T09:00:00.000000Z', '2026-11-21T09:00:00.000000Z',
                '2026-11-21T09:00:00.000000Z');
            INSERT INTO proposals VALUES (1, 'retire', 'frameworks', 'F001', NULL, 1, NULL,
                NULL, NULL, 'cli', NULL, 'high', 'archived', NULL, NULL, '{}', '', 'accepted',
                '2026-11-21T08:00:00.000000Z');
            INSERT INTO events VALUES (1, '2026-11-20T09:00:00.000000Z', 'preethi', 'create',
                'frameworks', 'F001', NULL, NULL, '{"name": "Flask"}', NULL, 1);
            INSERT INTO events VALUES (2, '2026-11-21T09:00:00.000000Z', 'preethi', 'retire',
                'frameworks', 'F001', NULL, NULL, NULL, 1, 2);
            INSERT INTO reviews VALUES (1, 1, 'accept', NULL, 'preethi', '', 0, 0, NULL,
                '2026-11-21T09:00:00.000000Z');
            INSERT INTO sources VALUES (1, 'https://example.org/flask', NULL,
                '2026-11-21T08:00:00.000000Z');
            INSERT INTO claims VALUES (1, 'frameworks', 'F001', NULL, NULL, 1,
                'Flask is no longer maintained here.', NULL, 'high', 1,
                '2026-11-21T09:00:00.000000Z');
            """
        )
        for statement in extra:
            connection.execute(statement)
        connection.commit()


def schema_of(path: Path) -> dict[str, str]:
    """Every table and index definition, with the quotes SQLite adds to a renamed
    table's name taken out, so an upgraded store compares with a new one."""
    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")
        return {
            name: sql.replace(f'CREATE TABLE "{name}"', f"CREATE TABLE {name}")
            for name, sql in rows
        }


def rows_of(path: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table the store has, by table."""
    with closing(sqlite3.connect(path)) as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {
            t: connection.execute(f"SELECT * FROM {t}").fetchall() for (t,) in tables.fetchall()
        }


def test_a_format_3_store_keeps_its_candidates_with_no_licence(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    format_1_store(path)
    engine = sqlite_engine(url_for(path))
    prepare(engine, current=3)  # the store as format 3 made it
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO candidates (id, source, query, title, external_ids, status, reason, "
            "found_at) VALUES (1, 'fake', 'q', 'A paper', '{\"url\": \"https://example.org/a\"}', "
            "'new', '', '2026-12-01T09:00:00.000000Z')"
        )
    engine.dispose()

    store = SqlStore(url_for(path))
    [candidate] = store.list_candidates()
    store.close()

    assert (candidate.title, candidate.licence) == ("A paper", None)
    assert dict(candidate.external_ids) == {"url": "https://example.org/a"}
    new = tmp_path / "new.db"
    SqlStore(url_for(new), create=True).close()
    assert schema_of(path) == schema_of(new)


def test_a_store_whose_candidates_arent_format_3s_is_refused_and_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    format_1_store(path)
    engine = sqlite_engine(url_for(path))
    prepare(engine, current=3)
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE candidates ADD COLUMN extra TEXT")
    engine.dispose()
    before = schema_of(path)

    with pytest.raises(StoreFormatError, match="isn't the one format 3 makes"):
        SqlStore(url_for(path))
    assert schema_of(path) == before


def test_a_format_1_store_upgrades_to_the_current_format_keeping_every_row(tmp_path: Path) -> None:
    old = tmp_path / "old.db"
    format_1_store(old)
    before = rows_of(old)

    store = SqlStore(url_for(old))
    flask = store.get("F001")
    assert flask is not None and flask.retired_at is not None
    assert [e.op for e in store.list_events(rid="F001")] == ["create", "retire"]
    store.close()

    with closing(sqlite3.connect(old)) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    # Every row is kept, and the tables later formats add are there, empty.
    assert rows_of(old) == {
        **{t: [] for t in TABLES},
        **before,
        "meta": [("store_format", str(STORE_FORMAT))],
    }
    new = tmp_path / "new.db"
    SqlStore(url_for(new), create=True).close()
    assert schema_of(old) == schema_of(new)


def test_an_upgraded_store_takes_the_new_op_and_kind_and_still_refuses_others(
    tmp_path: Path,
) -> None:
    path = tmp_path / "w.db"
    format_1_store(path)
    SqlStore(url_for(path)).close()

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            'INSERT INTO events (at, actor, op, "table", rid, version) '
            "VALUES ('2026-11-22T09:00:00.000000Z', 'preethi', 'unretire', 'frameworks', 'F001', 3)"
        )
        connection.execute("UPDATE proposals SET kind = 'unretire' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute("UPDATE proposals SET kind = 'delete' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("UPDATE events SET proposal_id = 99 WHERE id = 1")


def test_foreign_keys_are_on_again_after_an_upgrade(engine_for: EngineFor) -> None:
    """The in-memory store has one connection, so the one the upgrade used is reused."""
    engine = engine_for("sqlite://")
    with engine.connect() as connection:
        driver = connection.connection.dbapi_connection
        assert driver is not None
        driver.executescript(FORMAT_1.read_text())
    prepare(engine)

    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


@pytest.mark.parametrize(
    "change",
    [
        "DROP TABLE events; CREATE TABLE events (id INTEGER PRIMARY KEY, op TEXT)",
        "DROP TABLE proposals; CREATE TABLE proposals (id INTEGER PRIMARY KEY, kind TEXT)",
    ],
    ids=["events", "proposals"],
)
def test_a_store_whose_tables_arent_format_1_is_refused_and_left_alone(
    tmp_path: Path, change: str
) -> None:
    path = tmp_path / "w.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(FORMAT_1.read_text())
        connection.executescript(change)
    before = schema_of(path)

    with pytest.raises(StoreFormatError, match="isn't the one format 1 makes"):
        SqlStore(url_for(path))
    assert schema_of(path) == before
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT value FROM meta").fetchall() == [("1",)]


def test_a_store_that_already_has_a_candidates_table_is_refused_and_left_alone(
    tmp_path: Path,
) -> None:
    """As a build from before format 3 was settled could have made."""
    path = tmp_path / "w.db"
    format_1_store(path, "CREATE TABLE candidates (id INTEGER PRIMARY KEY)")
    before = schema_of(path)

    with pytest.raises(StoreFormatError, match="already has a candidates table"):
        SqlStore(url_for(path))
    assert schema_of(path) == before
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT value FROM meta").fetchall() == [("1",)]


def test_an_upgrade_that_would_leave_a_broken_reference_is_refused(tmp_path: Path) -> None:
    """A row pointing at a proposal that isn't there can only come from damage: the
    upgrade refuses it rather than carry it into format 2."""
    path = tmp_path / "w.db"
    format_1_store(path, "UPDATE events SET proposal_id = 99 WHERE id = 2")

    with pytest.raises(StoreFormatError, match="events row 2 -> proposals"):
        SqlStore(url_for(path))
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT value FROM meta").fetchall() == [("1",)]
        assert "'unretire'" not in schema_of(path)["events"]
