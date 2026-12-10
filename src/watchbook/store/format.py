"""The store format version and the steps that upgrade an older store.

A store records its format in ``meta.store_format``. Opening a store checks the
format in a read transaction, so it never waits for a writer (ADR 8). Only when
there is work to do (creating the tables in an empty database, or upgrading an
older store one step at a time) does it take the write lock. A newer store, or
a database that isn't a Watchbook store, is refused. The steps are plain
functions; Alembic can come in if they ever get complicated.

A store at the current format is also checked for every table and column this
Watchbook uses. Format 1 was edited in place until the first release (ADR 8),
so a store made by a build from before then can say format 1 and still lack a
column; without the check it would fail on its first read of that column with
a raw SQLite error, rather than be refused before its upgrade.
"""

from collections.abc import Callable, Mapping

from sqlalchemy import Connection, Engine, insert, inspect, select, update

from watchbook.store.interface import StoreFormatError, StoreNotFound
from watchbook.store.tables import STORE_FORMAT, meta, metadata

FORMAT_KEY = "store_format"

# How a project gets a store, for messages that ask for one to be made again.
# watchbook init refuses a folder that already has a watchbook.yaml, so it only
# makes the store of a new project.
RECREATE = (
    "watchbook restore rebuilds one from a snapshot, the seed import fills a new one "
    "from a workbook, and watchbook init makes one only for a new project"
)

# The execution option that marks a connection's transactions as read-only, so
# they begin with a plain BEGIN rather than taking the write lock.
READ_ONLY = "watchbook_read_only"

type Upgrade = Callable[[Connection], None]

# UPGRADES[n] turns a format n store into a format n + 1 store. Each runs inside
# the upgrade's one transaction, with foreign keys off until it commits.
UPGRADES: Mapping[int, Upgrade] = {
    1: lambda connection: _to_format_2(connection),
    2: lambda connection: _to_format_3(connection),
    3: lambda connection: _to_format_4(connection),
}


def prepare(
    engine: Engine,
    *,
    create: bool = False,
    current: int = STORE_FORMAT,
    upgrades: Mapping[int, Upgrade] = UPGRADES,
) -> None:
    """Make the database a store of format ``current``, or raise.

    An empty database gets the tables only if ``create`` is true; otherwise it
    raises StoreNotFound. Raises StoreFormatError for a newer store, a missing
    upgrade step, or a database that isn't a Watchbook store. Creating and
    upgrading each run in one transaction, so a failure leaves the store as it was.
    """
    with engine.connect() as connection:
        connection.execution_options(**{READ_ONLY: True})
        with connection.begin():
            found = _format_of(connection)
            if found == current:
                _check_columns(connection, current)
                return
    _check(found, current, create)
    # Work to do: take the write lock, then look again, as another process may
    # have created or upgraded the store since the read. A step may rebuild a
    # table that others refer to, which SQLite allows only with foreign keys off,
    # and they can't be switched inside a transaction; so they are off for this
    # connection, and checked before the commit instead.
    with engine.connect() as connection:
        _foreign_keys(connection, on=False)
        try:
            with connection.begin():
                found = _format_of(connection)
                if found == current:
                    _check_columns(connection, current)  # made by another process meanwhile
                    return
                _check(found, current, create)
                if found is None:
                    metadata.create_all(connection)
                    connection.execute(insert(meta).values(key=FORMAT_KEY, value=str(current)))
                    return
                for version in range(found, current):
                    if version not in upgrades:
                        raise StoreFormatError(f"no upgrade step from store format {version}")
                    upgrades[version](connection)
                _check_foreign_keys(connection)
                connection.execute(
                    update(meta).where(meta.c.key == FORMAT_KEY).values(value=str(current))
                )
        finally:
            _foreign_keys(connection, on=True)


def _foreign_keys(connection: Connection, *, on: bool) -> None:
    """Switch foreign keys on or off for this connection, outside any transaction.

    Run on the driver's connection: SQLAlchemy would begin a transaction first,
    and SQLite ignores this pragma inside one.
    """
    driver = connection.connection.dbapi_connection
    assert driver is not None
    driver.execute(f"PRAGMA foreign_keys = {'ON' if on else 'OFF'}")


def _check_foreign_keys(connection: Connection) -> None:
    """Refuse an upgrade that leaves a row pointing at one that isn't there."""
    broken = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    if broken:
        listed = ", ".join(f"{table} row {rowid} -> {parent}" for table, rowid, parent, _ in broken)
        raise StoreFormatError(f"the store's rows don't refer to each other properly: {listed}")


# Format 2 adds ``unretire`` to the closed lists of event ops and proposal kinds
# (ADR 15). The lists are in CHECK constraints, which SQLite can't alter, so the
# two tables are rebuilt from their own stored definitions with the list
# widened, by SQLite's documented procedure: create the new table, copy the
# rows, drop the old one, rename the new one and make its indexes again. The
# old and new lists are spelled out, not read from the interface, so this step
# stays what format 2 was whatever later formats change.
_FORMAT_2_LISTS = {
    "events": (
        "\"op\" IN ('seed', 'create', 'set', 'retire')",
        "\"op\" IN ('seed', 'create', 'set', 'retire', 'unretire')",
    ),
    "proposals": (
        "\"kind\" IN ('set', 'create', 'retire')",
        "\"kind\" IN ('set', 'create', 'retire', 'unretire')",
    ),
}


def _to_format_2(connection: Connection) -> None:
    for table, (old, new) in _FORMAT_2_LISTS.items():
        rows = connection.exec_driver_sql(
            "SELECT type, sql FROM sqlite_master WHERE tbl_name = ? AND sql IS NOT NULL",
            (table,),
        ).all()
        [create] = [sql for kind, sql in rows if kind == "table"]
        indexes = [sql for kind, sql in rows if kind == "index"]
        head = f"CREATE TABLE {table} ("
        if not create.startswith(head) or create.count(old) != 1:
            raise StoreFormatError(
                f"this store says format 1, but its {table} table isn't the one format 1 "
                f"makes, so it can't be upgraded. {RECREATE}"
            )
        rebuilt = f"CREATE TABLE {table}_new (" + create.removeprefix(head).replace(old, new)
        connection.exec_driver_sql(rebuilt)
        connection.exec_driver_sql(f"INSERT INTO {table}_new SELECT * FROM {table}")
        connection.exec_driver_sql(f"DROP TABLE {table}")
        connection.exec_driver_sql(f"ALTER TABLE {table}_new RENAME TO {table}")
        for index in indexes:
            connection.exec_driver_sql(index)


# Format 3 adds the candidates inbox: a new table, so nothing already stored
# changes. Its definition is spelled out, not taken from tables.py, so this step
# stays what format 3 was whatever later formats change.
_FORMAT_3_CANDIDATES = [
    "id INTEGER NOT NULL",
    "source VARCHAR(64) NOT NULL",
    '"query" TEXT NOT NULL',
    "title TEXT NOT NULL",
    "external_ids JSON NOT NULL",
    "date VARCHAR(10)",
    "snippet TEXT",
    "payload JSON",
    "status VARCHAR(16) NOT NULL",
    "proposal_id INTEGER",
    "reason TEXT NOT NULL",
    "found_at VARCHAR(32) NOT NULL",
    "triaged_by TEXT",
    "triaged_at VARCHAR(32)",
    "PRIMARY KEY (id)",
    "CONSTRAINT ck_candidates_status "
    "CHECK (\"status\" IN ('new', 'proposed', 'dismissed', 'duplicate'))",
    "FOREIGN KEY(proposal_id) REFERENCES proposals (id)",
]


def _to_format_3(connection: Connection) -> None:
    if "candidates" in inspect(connection).get_table_names():
        raise StoreFormatError(
            "this store says format 2, but it already has a candidates table, which format 2 "
            f"doesn't make, so it can't be upgraded. {RECREATE}"
        )
    # Laid out as a new store's is, so the two stores' definitions match.
    columns = ", \n\t".join(_FORMAT_3_CANDIDATES)
    connection.exec_driver_sql(f"CREATE TABLE candidates (\n\t{columns}\n)")
    connection.exec_driver_sql("CREATE INDEX ix_candidates_source ON candidates (source)")
    connection.exec_driver_sql("CREATE INDEX ix_candidates_status ON candidates (status)")


# Format 4 adds a candidate's licence, after its snippet. SQLite would add a
# column only at the end, so the table is rebuilt in format 4's column order, by
# SQLite's documented procedure, keeping every row; a format 3 candidate has no
# licence. Spelled out from format 3's definition, which never changes.
_FORMAT_4_CANDIDATES = [*_FORMAT_3_CANDIDATES[:7], "licence TEXT", *_FORMAT_3_CANDIDATES[7:]]
_FORMAT_3_COLUMNS = [definition.split()[0].strip('"') for definition in _FORMAT_3_CANDIDATES[:14]]


def _to_format_4(connection: Connection) -> None:
    found = [row[1] for row in connection.exec_driver_sql("PRAGMA table_info(candidates)")]
    if found != _FORMAT_3_COLUMNS:
        raise StoreFormatError(
            "this store says format 3, but its candidates table isn't the one format 3 makes, "
            f"so it can't be upgraded. {RECREATE}"
        )
    columns = ", \n\t".join(_FORMAT_4_CANDIDATES)
    kept = ", ".join(f'"{name}"' for name in _FORMAT_3_COLUMNS)
    connection.exec_driver_sql(f"CREATE TABLE candidates_new (\n\t{columns}\n)")
    connection.exec_driver_sql(f"INSERT INTO candidates_new ({kept}) SELECT {kept} FROM candidates")
    connection.exec_driver_sql("DROP TABLE candidates")
    connection.exec_driver_sql("ALTER TABLE candidates_new RENAME TO candidates")
    connection.exec_driver_sql("CREATE INDEX ix_candidates_source ON candidates (source)")
    connection.exec_driver_sql("CREATE INDEX ix_candidates_status ON candidates (status)")


def _check(found: int | None, current: int, create: bool) -> None:
    if found is None and not create:
        raise StoreNotFound("the database is empty; it has no Watchbook store in it yet")
    if found is not None and found > current:
        raise StoreFormatError(
            f"this store has format {found}, but this Watchbook reads up to format "
            f"{current}; upgrade Watchbook to open it"
        )


def _check_columns(connection: Connection, current: int) -> None:
    """Refuse a store that lacks a table or column this Watchbook uses.

    Only missing ones are refused: they are what a store made before an
    in-place edit of the format lacks, and what would fail on first use.
    """
    inspector = inspect(connection)
    present = set(inspector.get_table_names())
    missing: list[str] = []
    for table in metadata.sorted_tables:
        if table.name not in present:
            missing.append(f"table {table.name}")
            continue
        columns = {column["name"] for column in inspector.get_columns(table.name)}
        missing += [f"column {table.name}.{c.name}" for c in table.columns if c.name not in columns]
    if missing:
        raise StoreFormatError(
            f"This store says format {current} but has no {', '.join(missing)}: it was made "
            f"by an earlier build of Watchbook, from before store format {current} last "
            "changed (it changes in place until the first release). Delete it and create "
            f"it again: {RECREATE}"
        )


def _format_of(connection: Connection) -> int | None:
    """The store's format, or None for an empty database."""
    tables = inspect(connection).get_table_names()
    if not tables:
        return None
    not_a_store = StoreFormatError("the database isn't empty and isn't a Watchbook store")
    if meta.name not in tables:
        raise not_a_store
    value = connection.execute(select(meta.c.value).where(meta.c.key == FORMAT_KEY)).scalar()
    if value is None or not (value.isascii() and value.isdigit()):  # "²" is a digit too
        raise not_a_store
    return int(value)
