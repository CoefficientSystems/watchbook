"""The store format version and the steps that upgrade an older store.

A store records its format in ``meta.store_format``. Opening a store checks the
format in a read transaction, so it never waits for a writer (ADR 8). Only when
there is work to do (creating the tables in an empty database, or upgrading an
older store one step at a time) does it take the write lock. A newer store, or
a database that isn't a Watchbook store, is refused. The steps are plain
functions; Alembic can come in if they ever get complicated.

A store at the current format is also checked for every table and column this
Watchbook uses. Until the first release, format 1 is edited in place (ADR 8),
so a store made by an earlier build can say format 1 and still lack a column;
without the check it would fail on its first read of that column with a raw
SQLite error.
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

# UPGRADES[n] turns a format n store into a format n + 1 store.
UPGRADES: Mapping[int, Upgrade] = {}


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
    # have created or upgraded the store since the read.
    with engine.begin() as connection:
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
        connection.execute(update(meta).where(meta.c.key == FORMAT_KEY).values(value=str(current)))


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
