"""The store on SQLAlchemy 2 Core (ADR 3). Only SQLite so far.

Filters and search use SQLite's JSON functions (json_extract, json_each and
json_tree). A Postgres store would swap those for its own JSON operators.

Capacity. Filters, search and lists read every record in the table, which
suits registers of up to about 20,000 records. Measured on a laptop (Apple
Silicon, SQLite 3.49), with time growing in step with the number of records:

    records   get      search   filter   list all
    1,000     0.1 ms   3 ms     2 ms     4 ms
    10,000    0.1 ms   32 ms    17 ms    33 ms
    100,000   0.1 ms   321 ms   168 ms   365 ms

Writes stay at about 0.1 ms a record in a batch and 0.3 ms alone. Beyond about
20,000 records the next steps are paging for the review UI, generated columns
or a link table for back-links and unique checks, and FTS5 for search past
about 100,000.
"""

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any, get_args

from sqlalchemy import URL as SqlUrl
from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    Row,
    StaticPool,
    Table,
    and_,
    create_engine,
    delete,
    event,
    exists,
    func,
    insert,
    literal,
    make_url,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.exc import ArgumentError, DBAPIError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from watchbook.store.format import READ_ONLY, prepare
from watchbook.store.interface import (
    JSON,
    Candidate,
    CandidateNotFound,
    CandidateStatus,
    Claim,
    Confidence,
    Decision,
    Event,
    EventOp,
    Origin,
    PageText,
    Proposal,
    ProposalKind,
    ProposalNotFound,
    ProposalStatus,
    Record,
    RecordExists,
    RecordNotFound,
    RegisterNotEmpty,
    Review,
    Source,
    SourceNotFound,
    StoreBusy,
    StoreError,
    StoreFormatError,
    StoreNotFound,
    StoreState,
    VersionConflict,
)
from watchbook.store.tables import (
    candidates,
    claims,
    events,
    page_texts,
    proposals,
    records,
    reviews,
    sources,
)
from watchbook.store.tables import records as records_table  # for methods taking `records`

# How long, in seconds, a writer waits for the write lock before giving up.
DEFAULT_BUSY_TIMEOUT = 5.0

# How a write transaction begins: it takes the write lock at once. Busy errors
# on this statement are the only ones that mean "waiting for the write lock".
BEGIN_WRITE = "BEGIN IMMEDIATE"
BEGIN_READ = "BEGIN"

# SQLite's primary result codes that the store turns into its own errors.
SQLITE_BUSY = 5  # another connection holds the lock
SQLITE_LOCKED = 6  # a table in this connection's database is locked
SQLITE_READONLY = 8
SQLITE_IOERR = 10
SQLITE_CORRUPT = 11
SQLITE_FULL = 13
SQLITE_CANTOPEN = 14
SQLITE_NOTADB = 26

type Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _casefold(value: object) -> object:
    return value.casefold() if isinstance(value, str) else value


# The user and password part of a URL, hidden from messages when the URL can't be parsed.
# Greedy to the last "@", so a password holding "/" or "@" is hidden too.
_CREDENTIALS = re.compile(r"(?<=://).*@")


def _as_object(value: object) -> object:
    """Write any mapping as a JSON object, so a row's read-only data can be stored again."""
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def to_json(value: JSON, **options: Any) -> str:
    """``value`` as JSON text, refusing NaN and infinity and accepting any mapping."""
    return json.dumps(value, allow_nan=False, default=_as_object, **options)


def parse_store_url(url: str) -> SqlUrl:
    """``url`` parsed, if it is a SQLite URL. Messages never show a password.

    Raises StoreError for a URL SQLAlchemy can't read, or any other database.
    """
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):  # ValueError: a port that isn't a number
        shown = _CREDENTIALS.sub("***@", url)
        raise StoreError(f"store {shown!r} isn't a valid SQLAlchemy URL") from None
    if parsed.get_backend_name() != "sqlite":
        shown = parsed.render_as_string(hide_password=True)
        raise StoreError(f"store {shown!r}: only sqlite:// stores are supported so far")
    return parsed


def is_in_memory(url: SqlUrl) -> bool:
    return url.database in (None, "", ":memory:")


def sqlite_engine(url: str, *, busy_timeout: float = DEFAULT_BUSY_TIMEOUT) -> Engine:
    """An engine for a SQLite URL, set up for foreign keys and real transactions.

    ``busy_timeout`` is how many seconds a writer waits for the write lock.
    Raises StoreError for any other kind of URL.
    """
    _check_busy_timeout(busy_timeout)
    parsed = parse_store_url(url)
    in_memory = is_in_memory(parsed)
    # In memory, one shared connection, or every new connection would see an empty database.
    # Unicode stays readable in the file, and NaN or infinity is refused, not
    # written as JSON that SQLite's JSON functions may not read.
    serializer = partial(to_json, ensure_ascii=False)
    # A file store's connection pool waits no longer for a free connection than
    # a writer waits for the lock, and running out of connections is StoreBusy.
    pool: dict[str, Any] = (
        {"poolclass": StaticPool} if in_memory else {"pool_timeout": busy_timeout}
    )
    engine = create_engine(parsed, json_serializer=serializer, **pool)

    # Python's sqlite3 driver opens transactions late and on its own terms, so turn
    # that off and begin them explicitly; this also lets the PRAGMAs below take
    # effect, as SQLite ignores foreign_keys inside a transaction.
    @event.listens_for(engine, "connect")
    def _connect(dbapi_connection: Any, _record: Any) -> None:
        # isolation_level only applies under legacy transaction control. Python
        # plans to change that default, so pin it rather than lose BEGIN and
        # SAVEPOINT handling silently on a future Python.
        dbapi_connection.autocommit = sqlite3.LEGACY_TRANSACTION_CONTROL
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        # At least 1 ms: SQLite reads 0 as "don't wait at all".
        cursor.execute(f"PRAGMA busy_timeout = {max(1, round(busy_timeout * 1000))}")
        cursor.close()
        if not in_memory:
            _use_wal(dbapi_connection, busy_timeout)
        # SQLite's own lower() only folds ASCII, so search folds case in Python.
        dbapi_connection.create_function("casefold", 1, _casefold, deterministic=True)

    # A writer takes the write lock at the start. Begun as a reader, it would have
    # to upgrade later, and two upgrading at once deadlock: SQLite fails one at
    # once with "database is locked" rather than letting it wait.
    @event.listens_for(engine, "begin")
    def _begin(connection: Connection) -> None:
        read_only = connection.get_execution_options().get(READ_ONLY, False)
        connection.exec_driver_sql(BEGIN_READ if read_only else BEGIN_WRITE)

    return engine


def _check_busy_timeout(busy_timeout: float) -> None:
    if not busy_timeout > 0:  # also refuses NaN
        raise ValueError(f"busy_timeout must be a positive number of seconds, not {busy_timeout!r}")


def _use_wal(dbapi_connection: sqlite3.Connection, busy_timeout: float) -> None:
    """Switch to WAL, where readers see the last commit while a writer works.

    SQLite doesn't wait out the busy timeout for this, so a connection opening
    while another creates the file would fail at once; retry until it passes.
    """
    deadline = time.monotonic() + busy_timeout
    while True:
        try:
            dbapi_connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            busy = error.sqlite_errorcode & 0xFF in (SQLITE_BUSY, SQLITE_LOCKED)
            if not busy or time.monotonic() > deadline:
                raise
            time.sleep(0.01)


class SqlStore:
    """A register's store on SQLAlchemy Core.

    Opening a store that doesn't exist raises StoreNotFound unless ``create`` is
    true; only ``watchbook init``, the seed import and restore create one (ADR 8). With
    ``create``, the database's folder is made too. An in-memory store is always
    created. Opening upgrades an older store and refuses a newer one (see
    watchbook.store.format), and never waits for a writer unless it has to
    create or upgrade. ``clock`` gives the time for every timestamp the store
    writes; tests pass a fixed one.

    Each thread has its own transaction. Several threads may share a file
    store; an in-memory store is for one thread only.

    Several processes can share a file store. Readers never wait for writers.
    Writers take turns, but SQLite doesn't queue them: a waiting writer retries
    until ``busy_timeout`` seconds pass, so under heavy contention a write can
    give up with StoreBusy even when no one holds the lock for long. Wrap each
    whole write transaction in watchbook.store.retry_busy to try again first.
    """

    def __init__(
        self,
        url: str,
        *,
        create: bool = False,
        clock: Clock = utc_now,
        busy_timeout: float = DEFAULT_BUSY_TIMEOUT,
    ) -> None:
        _check_busy_timeout(busy_timeout)
        parsed = parse_store_url(url)
        if is_in_memory(parsed):
            create = True
            self._where = "the in-memory store"
        else:
            path = Path(str(parsed.database))
            self._where = f"the store at {path}"
            _make_ready(path, create)
        self._busy_timeout = busy_timeout
        self._engine = sqlite_engine(url, busy_timeout=busy_timeout)
        self._clock = clock
        self._local = threading.local()
        try:
            with self._errors():
                prepare(self._engine, create=create)
        except StoreNotFound:
            self._engine.dispose()
            raise StoreNotFound(
                f"{self._where} is an empty database with no Watchbook store in it"
            ) from None
        except BaseException:
            self._engine.dispose()
            raise

    def close(self) -> None:
        self._engine.dispose()

    @property
    def _connection(self) -> Connection | None:
        """This thread's open transaction, if any."""
        return getattr(self._local, "connection", None)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # A nested transaction is a savepoint inside the outer one: a failure
        # undoes only its own writes, and nothing commits until the outer one ends.
        # Errors are the store's own here too, so a caller can catch one and go on.
        if self._connection is not None:
            with self._errors(), self._connection.begin_nested():
                yield
            return
        with self._errors(), self._engine.begin() as connection:
            self._local.connection = connection
            try:
                yield
            finally:
                self._local.connection = None

    @contextmanager
    def _connect(self, *, read_only: bool = False) -> Iterator[Connection]:
        """This thread's open transaction, or a transaction of its own."""
        if self._connection is not None:
            with self._errors():
                yield self._connection
            return
        with self._errors(), self._engine.connect() as connection:
            connection.execution_options(**{READ_ONLY: read_only})
            with connection.begin():
                yield connection

    @contextmanager
    def _errors(self) -> Iterator[None]:
        """Turn SQLite's errors about the database itself into the store's own errors."""
        try:
            yield
        except PoolTimeout:
            raise StoreBusy(
                f"every connection to {self._where} was busy for {self._busy_timeout:g} "
                "seconds; try again"
            ) from None
        except DBAPIError as error:
            code = getattr(error.orig, "sqlite_errorcode", None)
            mapped = _store_error(code, self._where, self._busy_timeout, error)
            if mapped is error:  # not about the database itself, such as a constraint
                raise
            raise mapped from error

    # Records

    def get(self, rid: str) -> Record | None:
        with self._connect(read_only=True) as connection:
            return _get(connection, rid)

    def list_records(
        self,
        table: str,
        *,
        where: Mapping[str, JSON] | None = None,
        include_retired: bool = False,
    ) -> list[Record]:
        conditions = [records.c.table == table, *(_matches(k, v) for k, v in (where or {}).items())]
        return self._select(and_(*conditions), include_retired)

    def search(
        self, text: str, *, table: str | None = None, include_retired: bool = False
    ) -> list[Record]:
        in_table = records.c.table == table if table is not None else true()
        if not text.strip():
            return self._select(in_table, include_retired)
        needle = text.casefold()
        values = func.json_tree(records.c.data).table_valued("type", "value")
        has_text = exists(
            select(literal(1))
            .select_from(values)
            .where(
                values.c.type == "text",
                func.casefold(values.c.value).contains(needle, autoescape=True),
            )
        )
        has_id = func.casefold(records.c.rid).contains(needle, autoescape=True)
        return self._select(and_(in_table, or_(has_id, has_text)), include_retired)

    def create_record(
        self,
        table: str,
        rid: str,
        data: Mapping[str, JSON],
        *,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        _check_json(data=data)
        now = self._clock()
        with self._connect() as connection:
            if proposal_id is not None:
                _require_proposal(connection, proposal_id)
            if _get(connection, rid) is not None:
                raise RecordExists(f"a record with ID {rid!r} already exists")
            row = {
                "table": table,
                "rid": rid,
                "data": dict(data),
                "version": 1,
                "created_at": now,
                "updated_at": now,
            }
            try:
                connection.execute(insert(records).values(row))
            except IntegrityError as error:  # another process took the ID meanwhile
                raise RecordExists(f"a record with ID {rid!r} already exists") from error
            _log(
                connection, now, actor, "create", table, rid, None, None, dict(data), proposal_id, 1
            )
            return _require(connection, rid)

    def update_record(
        self,
        rid: str,
        data: Mapping[str, JSON],
        *,
        expected_version: int,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        _check_json(data=data)
        new = dict(data)
        with self._connect() as connection:
            current = _at_version(connection, rid, expected_version, proposal_id)
            changes = _changed_fields(current.data, new)
            if not changes:
                return current
            now = self._clock()
            _bump(connection, current, now, data=new)
            for field in changes:
                before, after = current.data.get(field), new.get(field)
                _log(
                    connection,
                    now,
                    actor,
                    "set",
                    current.table,
                    rid,
                    field,
                    before,
                    after,
                    proposal_id,
                    current.version + 1,
                )
            return _require(connection, rid)

    def retire_record(
        self,
        rid: str,
        *,
        expected_version: int,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        with self._connect() as connection:
            current = _at_version(connection, rid, expected_version, proposal_id)
            if current.retired_at is not None:
                return current
            # One reading of the clock, so the retirement and the update agree.
            now = self._clock()
            _bump(connection, current, now, retired_at=now)
            _log(
                connection,
                now,
                actor,
                "retire",
                current.table,
                rid,
                None,
                None,
                None,
                proposal_id,
                current.version + 1,
            )
            return _require(connection, rid)

    def unretire_record(
        self,
        rid: str,
        *,
        expected_version: int,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        with self._connect() as connection:
            current = _at_version(connection, rid, expected_version, proposal_id)
            if current.retired_at is None:
                return current
            now = self._clock()
            _bump(connection, current, now, retired_at=None)
            _log(
                connection,
                now,
                actor,
                "unretire",
                current.table,
                rid,
                None,
                None,
                None,
                proposal_id,
                current.version + 1,
            )
            return _require(connection, rid)

    def seed_records(
        self, records: Sequence[tuple[str, str, Mapping[str, JSON]]], *, actor: str
    ) -> Event:
        return self._seed(records, actor, replace=False)

    def replace_seed(
        self, records: Sequence[tuple[str, str, Mapping[str, JSON]]], *, actor: str
    ) -> Event:
        return self._seed(records, actor, replace=True)

    def _seed(
        self, records: Sequence[tuple[str, str, Mapping[str, JSON]]], actor: str, *, replace: bool
    ) -> Event:
        if not records:
            raise ValueError("there are no records to seed")
        counts: dict[str, int] = {}
        seen: set[str] = set()
        for table, rid, data in records:
            _check_json(data=data)
            if rid in seen:
                raise RecordExists(f"record ID {rid!r} appears twice in the seed")
            seen.add(rid)
            counts[table] = counts.get(table, 0) + 1
        now = self._clock()
        rows = [
            {
                "table": table,
                "rid": rid,
                "data": dict(data),
                "version": 1,
                "created_at": now,
                "updated_at": now,
            }
            for table, rid, data in records
        ]
        # A savepoint, so a failure undoes this seed's own deletes and inserts even
        # when a caller's transaction catches the error and carries on (ADR 9).
        with self._connect() as connection, connection.begin_nested():
            if replace:
                _remove_unused_seed(connection)
            elif connection.execute(select(exists(select(records_table.c.id)))).scalar():
                raise RegisterNotEmpty("the register already has records, so it can't be seeded")
            connection.execute(insert(records_table), rows)
            return _log(
                connection,
                now,
                actor,
                "seed",
                None,
                None,
                None,
                None,
                {"records": counts},
                None,
                None,
            )

    # The whole state

    def dump(self) -> StoreState:
        with self._connect(read_only=True) as connection:

            def rows(table: Table) -> list[Row[Any]]:
                return list(connection.execute(select(table).order_by(table.c.id)))

            return StoreState(
                records=tuple(_record(row) for row in rows(records_table)),
                events=tuple(_event(row) for row in rows(events)),
                proposals=tuple(_proposal(row) for row in rows(proposals)),
                reviews=tuple(_review(row) for row in rows(reviews)),
                sources=tuple(_source(row) for row in rows(sources)),
                claims=tuple(_claim(row) for row in rows(claims)),
                page_texts=tuple(_page_text(row) for row in rows(page_texts)),
                candidates=tuple(_candidate(row) for row in rows(candidates)),
            )

    def load(self, state: StoreState) -> None:
        _check_state(state)
        # Parents before children, so every foreign key resolves as it is written.
        batches: list[tuple[Table, list[dict[str, Any]]]] = [
            (records_table, [_record_row(r) for r in state.records]),
            (proposals, [_row(p) for p in state.proposals]),
            (events, [_row(e) for e in state.events]),
            (reviews, [_row(r) for r in state.reviews]),
            (sources, [_row(s) for s in state.sources]),
            (claims, [_row(c) for c in state.claims]),
            (page_texts, [_row(t) for t in state.page_texts]),
            (candidates, [_row(c) for c in state.candidates]),
        ]
        with self._connect() as connection:
            for table, _ in batches:
                if connection.execute(select(exists(select(table.c.id)))).scalar():
                    raise RegisterNotEmpty(
                        f"the store already holds {table.name}, so a state can't be loaded into it"
                    )
            for table, batch in batches:
                if not batch:
                    continue
                try:
                    # A savepoint, so a refused batch leaves the connection usable.
                    with connection.begin_nested():
                        connection.execute(insert(table), batch)
                except IntegrityError as error:
                    raise StoreError(
                        f"can't load the {table.name}: a row repeats an ID or refers to a "
                        f"row that isn't there ({error.orig})"
                    ) from None

    # History

    def list_events(
        self, *, table: str | None = None, rid: str | None = None, op: EventOp | None = None
    ) -> list[Event]:
        conditions = _equal(events, table=table, rid=rid, op=op)
        query = select(events).where(*conditions).order_by(events.c.id)
        with self._connect(read_only=True) as connection:
            return [_event(row) for row in connection.execute(query)]

    # Proposals and reviews

    def add_proposal(
        self,
        *,
        kind: ProposalKind,
        table: str,
        origin: Origin,
        rid: str | None = None,
        field: str | None = None,
        record_version: int | None = None,
        current_value: JSON = None,
        value: JSON = None,
        fields: Mapping[str, JSON] | None = None,
        run: str | None = None,
        confidence: Confidence | None = None,
        reason: str = "",
        evidence: JSON = None,
        quote_check: JSON = None,
        proposer_meta: Mapping[str, JSON] | None = None,
        note: str = "",
    ) -> Proposal:
        _check_json(
            current_value=current_value,
            value=value,
            fields=fields,
            evidence=evidence,
            quote_check=quote_check,
            proposer_meta=proposer_meta,
        )
        _check_choice("kind", kind, ProposalKind)
        _check_choice("origin", origin, Origin)
        _check_choice("confidence", confidence, Confidence, optional=True)
        row = {
            "kind": kind,
            "table": table,
            "rid": rid,
            "field": field,
            "record_version": record_version,
            "current_value": current_value,
            "value": value,
            "fields": None if fields is None else dict(fields),
            "origin": origin,
            "run": run,
            "confidence": confidence,
            "reason": reason,
            "evidence": evidence,
            "quote_check": quote_check,
            "proposer_meta": dict(proposer_meta or {}),
            "note": note,
            "status": "pending",
            "created_at": self._clock(),
        }
        with self._connect() as connection:
            return _proposal(_insert(connection, proposals, row))

    def get_proposal(self, proposal_id: int) -> Proposal | None:
        with self._connect(read_only=True) as connection:
            return _get_proposal(connection, proposal_id)

    def list_proposals(
        self,
        *,
        status: ProposalStatus | Sequence[ProposalStatus] | None = None,
        table: str | None = None,
        rid: str | None = None,
        field: str | None = None,
        origin: Origin | None = None,
        run: str | None = None,
        confidence: Confidence | None = None,
        quote_result: str | None = None,
    ) -> list[Proposal]:
        conditions = _equal(
            proposals,
            table=table,
            rid=rid,
            field=field,
            origin=origin,
            run=run,
            confidence=confidence,
        )
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            conditions.append(proposals.c.status.in_(statuses))
        if quote_result is not None:
            result = func.json_extract(proposals.c.quote_check, "$.result")
            conditions.append(result == quote_result)
        query = select(proposals).where(*conditions).order_by(proposals.c.id)
        with self._connect(read_only=True) as connection:
            return [_proposal(row) for row in connection.execute(query)]

    def set_proposal_status(self, proposal_id: int, status: ProposalStatus) -> Proposal:
        _check_choice("status", status, ProposalStatus)
        return self._change_proposal(proposal_id, status=status)

    def set_quote_check(self, proposal_id: int, quote_check: JSON) -> Proposal:
        _check_json(quote_check=quote_check)
        return self._change_proposal(proposal_id, quote_check=quote_check)

    def _change_proposal(self, proposal_id: int, **values: Any) -> Proposal:
        with self._connect() as connection:
            connection.execute(
                update(proposals).where(proposals.c.id == proposal_id).values(**values)
            )
            return _require_proposal(connection, proposal_id)

    def add_review(
        self,
        *,
        proposal_id: int,
        decision: Decision,
        reviewer: str,
        final_value: JSON = None,
        note: str = "",
        spot_check: bool = False,
        bulk: bool = False,
        seed: int | None = None,
    ) -> Review:
        _check_json(final_value=final_value)
        _check_choice("decision", decision, Decision)
        row = {
            "proposal_id": proposal_id,
            "decision": decision,
            "final_value": final_value,
            "reviewer": reviewer,
            "note": note,
            "spot_check": spot_check,
            "bulk": bulk,
            "seed": seed,
            "decided_at": self._clock(),
        }
        with self._connect() as connection:
            _require_proposal(connection, proposal_id)
            return _review(_insert(connection, reviews, row))

    def list_reviews(self, proposal_id: int | None = None) -> list[Review]:
        query = select(reviews).order_by(reviews.c.id)
        if proposal_id is not None:
            query = query.where(reviews.c.proposal_id == proposal_id)
        with self._connect(read_only=True) as connection:
            return [_review(row) for row in connection.execute(query)]

    # Evidence

    def source_for(self, url: str, *, title: str | None = None) -> Source:
        # A known URL keeps the title it was first stored with.
        query = select(sources).where(sources.c.url == url)
        with self._connect() as connection:
            row = connection.execute(query).one_or_none()
            if row is None:
                row = _insert(
                    connection, sources, {"url": url, "title": title, "first_seen": self._clock()}
                )
            return _source(row)

    def get_source(self, source_id: int) -> Source | None:
        with self._connect(read_only=True) as connection:
            row = connection.execute(select(sources).where(sources.c.id == source_id)).one_or_none()
            return None if row is None else _source(row)

    def add_claim(
        self,
        *,
        table: str,
        rid: str,
        field: str | None,
        value: JSON,
        source_id: int,
        quote: str,
        quote_check: JSON = None,
        confidence: Confidence | None = None,
        proposal_id: int | None = None,
    ) -> Claim:
        _check_json(value=value, quote_check=quote_check)
        _check_choice("confidence", confidence, Confidence, optional=True)
        row = {
            "table": table,
            "rid": rid,
            "field": field,
            "value": value,
            "source_id": source_id,
            "quote": quote,
            "quote_check": quote_check,
            "confidence": confidence,
            "proposal_id": proposal_id,
            "recorded_at": self._clock(),
        }
        with self._connect() as connection:
            known = select(sources.c.id).where(sources.c.id == source_id)
            if connection.execute(known).first() is None:
                raise SourceNotFound(f"no source has ID {source_id}")
            if proposal_id is not None:
                _require_proposal(connection, proposal_id)
            return _claim(_insert(connection, claims, row))

    def list_claims(
        self, *, table: str | None = None, rid: str | None = None, field: str | None = None
    ) -> list[Claim]:
        query = (
            select(claims)
            .where(*_equal(claims, table=table, rid=rid, field=field))
            .order_by(claims.c.id)
        )
        with self._connect(read_only=True) as connection:
            return [_claim(row) for row in connection.execute(query)]

    def add_page_text(self, text_hash: str, text: str) -> PageText:
        query = select(page_texts).where(page_texts.c.text_hash == text_hash)
        with self._connect() as connection:
            row = connection.execute(query).one_or_none()
            if row is None:
                row = _insert(
                    connection,
                    page_texts,
                    {"text_hash": text_hash, "text": text, "first_seen": self._clock()},
                )
            return _page_text(row)

    def get_page_text(self, text_hash: str) -> PageText | None:
        query = select(page_texts).where(page_texts.c.text_hash == text_hash)
        with self._connect(read_only=True) as connection:
            row = connection.execute(query).one_or_none()
            return None if row is None else _page_text(row)

    # The inbox

    def add_candidate(
        self,
        *,
        source: str,
        query: str,
        title: str,
        external_ids: Mapping[str, JSON],
        date: str | None = None,
        snippet: str | None = None,
        licence: str | None = None,
        payload: JSON = None,
    ) -> Candidate:
        _check_json(external_ids=external_ids, payload=payload)
        row = {
            "source": source,
            "query": query,
            "title": title,
            "external_ids": dict(external_ids),
            "date": date,
            "snippet": snippet,
            "licence": licence,
            "payload": payload,
            "status": "new",
            "reason": "",
            "found_at": self._clock(),
        }
        with self._connect() as connection:
            return _candidate(_insert(connection, candidates, row))

    def get_candidate(self, candidate_id: int) -> Candidate | None:
        with self._connect(read_only=True) as connection:
            return _get_candidate(connection, candidate_id)

    def list_candidates(
        self,
        *,
        status: CandidateStatus | Sequence[CandidateStatus] | None = None,
        source: str | None = None,
    ) -> list[Candidate]:
        conditions = _equal(candidates, source=source)
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            conditions.append(candidates.c.status.in_(statuses))
        query = select(candidates).where(*conditions).order_by(candidates.c.id)
        with self._connect(read_only=True) as connection:
            return [_candidate(row) for row in connection.execute(query)]

    def set_candidate_status(
        self,
        candidate_id: int,
        status: CandidateStatus,
        *,
        actor: str,
        reason: str = "",
        proposal_id: int | None = None,
    ) -> Candidate:
        _check_choice("status", status, CandidateStatus)
        values = {
            "status": status,
            "reason": reason,
            "proposal_id": proposal_id,
            "triaged_by": actor,
            "triaged_at": self._clock(),
        }
        with self._connect() as connection:
            if _get_candidate(connection, candidate_id) is None:
                raise CandidateNotFound(f"no candidate has ID {candidate_id}")
            if proposal_id is not None:
                _require_proposal(connection, proposal_id)
            connection.execute(
                update(candidates).where(candidates.c.id == candidate_id).values(**values)
            )
            candidate = _get_candidate(connection, candidate_id)
            assert candidate is not None
            return candidate

    def _select(self, condition: ColumnElement[bool], include_retired: bool) -> list[Record]:
        query = select(records).where(condition).order_by(records.c.id)
        if not include_retired:
            query = query.where(records.c.retired_at.is_(None))
        with self._connect(read_only=True) as connection:
            return [_record(row) for row in connection.execute(query)]


def _make_ready(path: Path, create: bool) -> None:
    """Check a store file exists, or with ``create`` make its folder."""
    if not create:
        if not path.exists():
            raise StoreNotFound(f"no Watchbook store at {path}: the file doesn't exist")
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        reason = (error.strerror or str(error)).lower()
        raise StoreError(f"can't create the folder {path.parent}: {reason}") from None


def _store_error(code: int | None, where: str, busy_timeout: float, error: DBAPIError) -> Exception:
    """The store's error for a SQLite result code, or ``error`` itself if it has none."""
    primary = None if code is None else code & 0xFF
    if primary in (SQLITE_BUSY, SQLITE_LOCKED):
        # A writer waits only as it begins, for the write lock. Anything else
        # busy is a read, blocked by something such as a crash recovery.
        if error.statement == BEGIN_WRITE:
            return StoreBusy(
                f"couldn't get the write lock on {where} within {busy_timeout:g} seconds; try again"
            )
        return StoreBusy(
            f"{where} was locked by another connection for more than {busy_timeout:g} "
            "seconds; try again"
        )
    if primary == SQLITE_NOTADB:
        return StoreFormatError(f"{where} isn't a SQLite database, so it isn't a Watchbook store")
    if primary == SQLITE_CANTOPEN:
        return StoreError(f"can't open {where}; check the path and its permissions")
    if primary == SQLITE_READONLY:
        return StoreError(f"{where} is read-only, so it can't be changed")
    if primary == SQLITE_FULL:
        return StoreError(f"the disk holding {where} is full")
    if primary == SQLITE_CORRUPT:
        return StoreError(
            f"{where} is damaged (SQLite reports it as malformed); restore it from a "
            "snapshot or a backup"
        )
    if primary == SQLITE_IOERR:
        return StoreError(f"a disk error stopped {where} being read or written")
    return error


def _get(connection: Connection, rid: str) -> Record | None:
    row = connection.execute(select(records).where(records.c.rid == rid)).one_or_none()
    return None if row is None else _record(row)


def _require(connection: Connection, rid: str) -> Record:
    record = _get(connection, rid)
    if record is None:
        raise RecordNotFound(f"no record has ID {rid!r}")
    return record


def _at_version(
    connection: Connection, rid: str, expected_version: int, proposal_id: int | None
) -> Record:
    """The record, if it is at ``expected_version``; the proposal is checked too.

    Called inside a write transaction, which holds the write lock, so the record
    can't change between this read and the write that follows.
    """
    if proposal_id is not None:
        _require_proposal(connection, proposal_id)
    current = _require(connection, rid)
    if current.version != expected_version:
        raise VersionConflict(
            f"record {rid} is at version {current.version}, not {expected_version}"
        )
    return current


def _bump(connection: Connection, current: Record, now: datetime, **values: Any) -> None:
    """Write ``values`` and the next version over ``current``."""
    result = connection.execute(
        update(records)
        .where(records.c.rid == current.rid, records.c.version == current.version)
        .values(**values, version=current.version + 1, updated_at=now)
    )
    if result.rowcount != 1:  # can't happen under the write lock; refuse rather than guess
        raise VersionConflict(f"record {current.rid} changed while it was being written")


def _changed_fields(old: Mapping[str, JSON], new: Mapping[str, JSON]) -> list[str]:
    """Fields whose value differs, in name order. A missing field counts as None.

    Compared as JSON text, because in Python True == 1 and 1 == 1.0.
    """

    def as_json(value: JSON) -> str:
        return to_json(value, sort_keys=True)

    return [
        field
        for field in sorted(old.keys() | new.keys())
        if as_json(old.get(field)) != as_json(new.get(field))
    ]


# The tables that hold people's and agents' work besides records and events. Any
# row in one means a seed has been built on (ADR 9). A test checks that every
# table in tables.metadata is here or is meta, records or events.
WORK_TABLES: tuple[Table, ...] = (proposals, reviews, sources, claims, page_texts, candidates)


def _remove_unused_seed(connection: Connection) -> None:
    """Remove the seed and its records if nobody has built on them (ADR 9), or refuse.

    The one place the store deletes: allowed only while the register's whole
    history is its seed event, so nothing anyone did is lost.
    """
    # Two events are enough to tell a lone seed from a longer history.
    ops = connection.execute(select(events.c.op).order_by(events.c.id).limit(2)).scalars().all()
    has_records = connection.execute(select(exists(select(records_table.c.id)))).scalar()
    if ops == [] and not has_records:
        return  # nothing seeded yet: seed it, as seed_records would (ADR 9)
    for table in WORK_TABLES:
        if connection.execute(select(exists(select(table.c.id)))).scalar():
            raise RegisterNotEmpty(f"the register has {table.name}, so its seed can't be replaced")
    if ops != ["seed"]:
        raise RegisterNotEmpty(
            "the register has changed since it was seeded, or wasn't seeded, "
            "so its seed can't be replaced"
        )
    connection.execute(delete(records_table))
    connection.execute(delete(events))


def _log(
    connection: Connection,
    at: datetime,
    actor: str,
    op: EventOp,
    table: str | None,
    rid: str | None,
    field: str | None,
    before: JSON,
    after: JSON,
    proposal_id: int | None,
    version: int | None,
) -> Event:
    row = {
        "at": at,
        "actor": actor,
        "op": op,
        "table": table,
        "rid": rid,
        "field": field,
        "before": before,
        "after": after,
        "proposal_id": proposal_id,
        "version": version,
    }
    return _event(_insert(connection, events, row))


def _row(
    row: Event | Proposal | Review | Source | Claim | PageText | Candidate,
) -> dict[str, Any]:
    """A row as the values to insert, with mappings as plain dicts for the JSON columns."""
    return {
        name: dict(value) if isinstance(value, Mapping) else value
        for name, value in vars(row).items()
    }


def _record_row(record: Record) -> dict[str, Any]:
    # A record's integer ID is the store's own; load gives them in creation order.
    return {**vars(record), "data": dict(record.data)}


def _check_state(state: StoreState) -> None:
    """Refuse values the store couldn't keep, before anything is written."""
    for record in state.records:
        _check_json(**{f"record {record.rid} data": record.data})
    seen: set[str] = set()
    for record in state.records:
        if record.rid in seen:
            raise RecordExists(f"record ID {record.rid!r} appears twice in the state")
        seen.add(record.rid)
    for e in state.events:
        _check_json(**{f"event {e.id} before": e.before, f"event {e.id} after": e.after})
        _check_choice(f"event {e.id} op", e.op, EventOp)
    for p in state.proposals:
        _check_json(
            **{
                f"proposal {p.id} {name}": getattr(p, name)
                for name in (
                    "current_value",
                    "value",
                    "fields",
                    "evidence",
                    "quote_check",
                    "proposer_meta",
                )
            }
        )
        _check_choice(f"proposal {p.id} kind", p.kind, ProposalKind)
        _check_choice(f"proposal {p.id} origin", p.origin, Origin)
        _check_choice(f"proposal {p.id} confidence", p.confidence, Confidence, optional=True)
        _check_choice(f"proposal {p.id} status", p.status, ProposalStatus)
    for r in state.reviews:
        _check_json(**{f"review {r.id} final_value": r.final_value})
        _check_choice(f"review {r.id} decision", r.decision, Decision)
    for c in state.claims:
        _check_json(**{f"claim {c.id} value": c.value, f"claim {c.id} quote_check": c.quote_check})
        _check_choice(f"claim {c.id} confidence", c.confidence, Confidence, optional=True)
    for c in state.candidates:
        _check_json(
            **{
                f"candidate {c.id} external_ids": c.external_ids,
                f"candidate {c.id} payload": c.payload,
            }
        )
        _check_choice(f"candidate {c.id} status", c.status, CandidateStatus)


def _record(row: Row[Any]) -> Record:
    m = row._mapping
    return Record(
        table=m["table"],
        rid=m["rid"],
        data=MappingProxyType(dict(m["data"])),
        version=m["version"],
        created_at=m["created_at"],
        updated_at=m["updated_at"],
        retired_at=m["retired_at"],
    )


def _insert(connection: Connection, table: Table, row: Mapping[str, Any]) -> Row[Any]:
    """Insert ``row`` and read it back, so the result has its ID and stored types."""
    key = connection.execute(insert(table).values(row)).inserted_primary_key
    if key is None:
        raise StoreError(f"insert into {table.name} gave no ID")
    return connection.execute(select(table).where(table.c.id == key[0])).one()


def _equal(table: Table, /, **values: str | None) -> list[ColumnElement[bool]]:
    """Conditions that each named column equals its value, skipping None."""
    return [table.c[name] == value for name, value in values.items() if value is not None]


def _get_proposal(connection: Connection, proposal_id: int) -> Proposal | None:
    query = select(proposals).where(proposals.c.id == proposal_id)
    row = connection.execute(query).one_or_none()
    return None if row is None else _proposal(row)


def _require_proposal(connection: Connection, proposal_id: int) -> Proposal:
    proposal = _get_proposal(connection, proposal_id)
    if proposal is None:
        raise ProposalNotFound(f"no proposal has ID {proposal_id}")
    return proposal


def _get_candidate(connection: Connection, candidate_id: int) -> Candidate | None:
    query = select(candidates).where(candidates.c.id == candidate_id)
    row = connection.execute(query).one_or_none()
    return None if row is None else _candidate(row)


def _frozen(value: Mapping[str, JSON] | None) -> Mapping[str, JSON] | None:
    return None if value is None else MappingProxyType(dict(value))


def _event(row: Row[Any]) -> Event:
    m = row._mapping
    return Event(
        id=m["id"],
        at=m["at"],
        actor=m["actor"],
        op=m["op"],
        table=m["table"],
        rid=m["rid"],
        field=m["field"],
        before=m["before"],
        after=m["after"],
        proposal_id=m["proposal_id"],
        version=m["version"],
    )


def _proposal(row: Row[Any]) -> Proposal:
    m = row._mapping
    return Proposal(
        id=m["id"],
        kind=m["kind"],
        table=m["table"],
        rid=m["rid"],
        field=m["field"],
        record_version=m["record_version"],
        current_value=m["current_value"],
        value=m["value"],
        fields=_frozen(m["fields"]),
        origin=m["origin"],
        run=m["run"],
        confidence=m["confidence"],
        reason=m["reason"],
        evidence=m["evidence"],
        quote_check=m["quote_check"],
        proposer_meta=MappingProxyType(dict(m["proposer_meta"])),
        note=m["note"],
        status=m["status"],
        created_at=m["created_at"],
    )


def _review(row: Row[Any]) -> Review:
    m = row._mapping
    return Review(
        id=m["id"],
        proposal_id=m["proposal_id"],
        decision=m["decision"],
        final_value=m["final_value"],
        reviewer=m["reviewer"],
        note=m["note"],
        spot_check=m["spot_check"],
        bulk=m["bulk"],
        seed=m["seed"],
        decided_at=m["decided_at"],
    )


def _source(row: Row[Any]) -> Source:
    m = row._mapping
    return Source(id=m["id"], url=m["url"], title=m["title"], first_seen=m["first_seen"])


def _page_text(row: Row[Any]) -> PageText:
    m = row._mapping
    return PageText(
        id=m["id"], text_hash=m["text_hash"], text=m["text"], first_seen=m["first_seen"]
    )


def _candidate(row: Row[Any]) -> Candidate:
    m = row._mapping
    return Candidate(
        id=m["id"],
        source=m["source"],
        query=m["query"],
        title=m["title"],
        external_ids=MappingProxyType(dict(m["external_ids"])),
        date=m["date"],
        snippet=m["snippet"],
        licence=m["licence"],
        payload=m["payload"],
        status=m["status"],
        proposal_id=m["proposal_id"],
        reason=m["reason"],
        found_at=m["found_at"],
        triaged_by=m["triaged_by"],
        triaged_at=m["triaged_at"],
    )


def _claim(row: Row[Any]) -> Claim:
    m = row._mapping
    return Claim(
        id=m["id"],
        table=m["table"],
        rid=m["rid"],
        field=m["field"],
        value=m["value"],
        source_id=m["source_id"],
        quote=m["quote"],
        quote_check=m["quote_check"],
        confidence=m["confidence"],
        proposal_id=m["proposal_id"],
        recorded_at=m["recorded_at"],
    )


def _check_json(**values: JSON) -> None:
    """Refuse a value that wouldn't come back from the store as it was given.

    That is anything JSON can't hold (a date, a set, NaN or infinity) and any
    object key that isn't text, which JSON would silently turn into text. Any
    mapping is stored as an object and a tuple as a list; both come back as
    plain dicts and lists.
    """
    for name, value in values.items():
        try:
            to_json(value)
        except (TypeError, ValueError) as error:
            raise StoreError(f"{name} can't be stored as JSON: {error}") from None
        if _has_non_text_key(value):
            raise StoreError(f"{name} can't be stored as JSON: every object key must be text")


def _check_choice(name: str, value: object, choices: Any, *, optional: bool = False) -> None:
    """Refuse a value outside a closed list, naming the argument and what it allows.

    The database checks these too; this gives the caller a store error to read.
    """
    allowed = get_args(choices)
    if value in allowed or (optional and value is None):
        return
    listed = ", ".join(repr(choice) for choice in allowed)
    raise StoreError(f"{name} must be one of {listed}, not {value!r}")


def _has_non_text_key(value: JSON) -> bool:
    if isinstance(value, Mapping):
        return any(not isinstance(k, str) or _has_non_text_key(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(_has_non_text_key(item) for item in value)
    return False


def _matches(field: str, value: JSON) -> ColumnElement[bool]:
    """True when ``field`` equals ``value`` or holds it in a list; for None, when it is empty.

    Empty is absent, null, empty text or an empty list: a seed or a restore can
    store any of them.
    """
    # Schema field names are snake_case; refusing these keeps the JSON path simple
    # rather than relying on escapes that older SQLite versions don't read.
    if '"' in field or "\\" in field:
        raise ValueError(f"filter on {field!r}: field names can't contain quotes or backslashes")
    path = f'$."{field}"'
    extracted = func.json_extract(records.c.data, path)
    if value is None:
        kind = func.json_type(records.c.data, path)
        return or_(
            extracted.is_(None),
            and_(kind == "text", extracted == ""),
            and_(kind == "array", func.json_array_length(records.c.data, path) == 0),
        )
    types = _json_types(field, value)
    items = func.json_each(records.c.data, path).table_valued("value", "type")
    in_list = exists(
        select(literal(1))
        .select_from(items)
        .where(
            func.json_type(records.c.data, path) == "array",
            items.c.type.in_(types),
            items.c.value == value,
        )
    )
    return or_(and_(func.json_type(records.c.data, path).in_(types), extracted == value), in_list)


def _json_types(field: str, value: JSON) -> tuple[str, ...]:
    """The SQLite JSON types that can equal ``value``.

    SQLite reads JSON true and false as 1 and 0, so without this a filter on
    True would also match the number 1.
    """
    if isinstance(value, bool):
        return ("true",) if value else ("false",)
    if isinstance(value, int) and not -(2**63) <= value < 2**63:
        raise ValueError(f"filter on {field!r}: {value} is too large for SQLite to compare")
    if isinstance(value, int | float):
        return ("integer", "real")
    if isinstance(value, str):
        return ("text",)
    raise TypeError(f"filter on {field!r}: expected text, a number or a bool, got {value!r}")
