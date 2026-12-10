# The store

The store keeps a register's records and everything behind them: history, proposals, reviews, sources, claims and the page text behind them. This page is for people building the engine: how to open a store, read and write through it, group writes into transactions, and handle its errors. The decisions behind it are [ADR 2](adr/0002-yaml-schema-generic-store.md) (generic JSON records), [ADR 3](adr/0003-sqlite-sqlalchemy-store-interface.md) (SQLite behind a narrow interface), [ADR 5](adr/0005-agents-propose-people-accept.md) (agents propose, people accept) and [ADR 8](adr/0008-store-guarantees.md) (what the store guarantees). The words used here (record, proposal, claim, stale) are defined in [CONTEXT.md](../CONTEXT.md).

The store's interface is internal: it isn't a public contract like [formats.md](formats.md) or [cli.md](cli.md), and it can change while the engine is young. Implementations of a register never call it directly; the core, the CLI, the MCP server and the web UI do. The code is in `src/watchbook/store/`: the interface and its row types in `interface.py`, the SQLite store in `sql.py` and its tables in `tables.py`.

## Opening a store

A project's store is set by `store` in `watchbook.yaml` (see [formats.md](formats.md#project-config-watchbookyaml)). Open it with `open_store`:

```python
from watchbook.schema import load_project
from watchbook.store import open_store

project = load_project(project_folder)
store = open_store(project, create=True)
```

Only `watchbook init`, the seed import and `watchbook restore` pass `create=True`. Every other command opens an existing store, and a missing one raises `StoreNotFound` rather than leaving an empty register behind. Opening never waits for another process that is writing: it checks the store's format without taking the write lock.

`open_store` also takes `busy_timeout`, the seconds a write waits for the write lock (5 by default). An interactive command can ask for longer. Close the store with `store.close()` when you're done.

## Records

A record is a table name, an ID and its data: a JSON object of field values ([ADR 2](adr/0002-yaml-schema-generic-store.md)). IDs are unique across the whole register, so an ID alone finds a record.

The store saves data exactly as given, so the core gives it in one shape: empty fields left out, dates as `YYYY-MM-DD` text, links as record IDs, and derived fields never present. It refuses a value that wouldn't come back as given (NaN, infinity, a `date` object, a set, or an object key that isn't text) with a `StoreError` that names the argument.

```python
store.create_record("licences", "L001", {"name": "BSD 3-Clause"}, actor="preethi")
django = store.create_record(
    "frameworks",
    "F001",
    {"name": "Django", "licence": "L001", "tags": ["full-stack"]},
    actor="preethi",
)

store.get("F001")  # the record, or None
store.list_records("frameworks", where={"licence": "L001"})  # equals
store.list_records("frameworks", where={"tags": "full-stack"})  # a list holds it
store.list_records("frameworks", where={"summary": None})  # empty: absent, null, "" or []
store.search("django")  # any text value or ID, any case
```

`list_records` and `search` leave retired records out unless you pass `include_retired=True`, and give records in the order they were created. A blank search returns every record in scope.

Rows come back as frozen dataclasses (`Record`, `Event`, `Proposal`, `Review`, `Source`, `Claim`, `PageText`). A record's `data` is read-only at its top level, so a record can be handed to a derived rule as it is; the lists inside it are fresh copies on every read. A row can be written back as it was read.

## Changing records

Every change names the version it expects, the person or agent making it, and optionally the proposal behind it. If the record has moved on, the change is refused with `VersionConflict`.

```python
from watchbook.store import VersionConflict

updated = store.update_record(
    "F001",
    {**django.data, "status": "maintenance"},
    expected_version=django.version,
    actor="reviewer",
)
try:
    store.update_record("F001", {"name": "Django"}, expected_version=1, actor="agent")
except VersionConflict:
    pass  # someone changed F001 first

flask = store.create_record("frameworks", "F002", {"name": "Flask"}, actor="preethi")
store.retire_record("F002", expected_version=flask.version, actor="reviewer")
```

Nothing is ever deleted: retiring a record keeps its data and hides it from lists and search. A retired record can still be updated; whether it should be is for the core to decide. `unretire_record` brings a retired record back as it was, with the same `expected_version` check; un-retiring a live record does nothing. Only an undo asks for it ([ADR 15](adr/0015-undoing-a-create-or-a-retire.md)): the core checks that no live record has taken one of its unique values since.

### History is written for you

The store writes the history itself, in the same transaction as the change, so no record changes without an event ([ADR 8](adr/0008-store-guarantees.md)):

| Change | Events |
|--------|--------|
| `create_record` | one `create` event, with the data as `after` |
| `update_record` | one `set` event per changed field, with its `before` and `after` (a missing field counts as `None`) |
| `retire_record` | one `retire` event |
| `unretire_record` | one `unretire` event |
| a change that changes nothing | none: the version is still checked, but nothing is bumped or logged |

Each record event also carries `version`, the version the change gave the record, so a record's version and times can be rebuilt from its history (the snapshot relies on this). The events of one change share it. The seed event, which covers the whole register, has none.

Values are compared as JSON, so `true` and `1` are different, and the order of an object's keys doesn't matter. Read the history with `list_events`, filtered by `table`, `rid` or `op`:

```python
[(e.op, e.field, e.before, e.after) for e in store.list_events(rid="F001")]
```

### The seed import

The first import of a spreadsheet fills an empty register in one go, with a single seed event for all of it ([ADR 5](adr/0005-agents-propose-people-accept.md)). The seeded records get no events of their own: the seed event, which names no record, is their history until someone changes them.

```python
from watchbook.store import RegisterNotEmpty

empty = open_store(load_project(empty_project_folder), create=True)
seed = empty.seed_records(
    [("licences", "L001", {"name": "BSD 3-Clause"}), ("frameworks", "F001", {"name": "Django"})],
    actor="preethi",
)
seed.after  # {"records": {"licences": 1, "frameworks": 1}}
try:
    empty.seed_records([("licences", "L002", {"name": "MIT"})], actor="preethi")
except RegisterNotEmpty:
    pass  # a register can be seeded only once, while it has no records at all
empty.close()
```

A mistaken seed can be replaced while nobody has built on it ([ADR 9](adr/0009-replace-an-unused-seed.md)). `replace_seed` takes the same records as `seed_records`; in one transaction it removes the seeded records and the seed event and seeds again. It raises `RegisterNotEmpty`, and changes nothing, once the history holds anything besides the seed event or the store holds any proposal, review, source, claim or page text. On an empty register it simply seeds. It is the only write that deletes. Seeding and replacing run in a savepoint of their own, so a failure undoes their deletes and inserts even inside a transaction that catches the error and carries on.

## Transactions

Each write is a transaction of its own. To make several writes one (all happen or none do), put them inside `store.transaction()`. Reads inside it see its writes. Each thread has its own transaction.

A transaction inside another is a savepoint: if it fails, only its own writes are undone, and the outer one carries on. That is how bulk accept tries each proposal and keeps going after one fails:

```python
from watchbook.store import StoreError


def accept(proposal_id: int, reviewer: str) -> None:
    """Apply one proposal, record the decision, and mark it accepted, all or nothing."""
    with store.transaction():
        proposal = store.get_proposal(proposal_id)
        record = store.get(proposal.rid)
        store.update_record(
            record.rid,
            {**record.data, proposal.field: proposal.value},
            expected_version=record.version,
            actor=reviewer,
            proposal_id=proposal.id,
        )
        store.add_review(proposal_id=proposal.id, decision="accept", reviewer=reviewer)
        store.set_proposal_status(proposal.id, "accepted")


def accept_all(proposal_ids: list[int], reviewer: str) -> dict[int, str]:
    """Accept each proposal in its own savepoint; one failure doesn't undo the others."""
    failed: dict[int, str] = {}
    with store.transaction():
        for proposal_id in proposal_ids:
            try:
                with store.transaction():  # a savepoint
                    accept(proposal_id, reviewer)
            except StoreError as error:
                failed[proposal_id] = str(error)
    return failed
```

Deciding which proposals are stale, before trying them, is the core's job (see [Proposals, reviews, sources and claims](#proposals-reviews-sources-and-claims)).

Errors raised inside a transaction or savepoint are the store's own (see [Errors](#errors)), so a caller can catch one and carry on.

### When the store is busy

Several processes can share one store file: the CLI, the web UI, the MCP server and scheduled agents. Readers never wait for writers. Writers take turns, but SQLite doesn't queue them: a waiting writer retries until its busy timeout passes, so under heavy contention a write can give up with `StoreBusy` even when no one held the lock for long. Wrap each whole write transaction in `retry_busy`, which runs it again a few times after a short random delay:

```python
from watchbook.store import retry_busy

pending = [proposal.id for proposal in store.list_proposals(status="pending")]
failed = retry_busy(lambda: accept_all(pending, "reviewer"))
```

The function you pass must open and finish its own `store.transaction()`, so a retry repeats the whole transaction from the start. Don't call `retry_busy` inside another transaction: that one already holds the write lock.

Keep the store file on a local disk. SQLite's WAL mode needs every process to share memory on one machine, so a network drive or a folder a sync service copies can corrupt it (see [formats.md](formats.md#project-config-watchbookyaml)).

## The whole state: dump and load

`dump()` reads every row the store holds, in one read transaction, as a `StoreState`: records in the order they were created, and events, proposals, reviews, sources, claims, page texts and candidates in ID order. `load(state)` writes a state into a store that holds nothing at all, in one transaction, keeping every ID and time, and writes no event of its own. It raises `RegisterNotEmpty` if the store holds any row, `RecordExists` if a record ID repeats, and `StoreError` for a value it can't keep or a reference to a row that isn't there. These are what the YAML snapshot and `watchbook restore` are built on ([ADR 8](adr/0008-store-guarantees.md)); the snapshot's format is in [formats.md](formats.md#snapshot).

```python
state = store.dump()
last = [(e.rid, e.field, e.version) for e in state.events if e.rid == "F001"][-1]
last  # ('F001', 'status', 2): the change that made F001's version 2 set its status
```

## Proposals, reviews, sources and claims

The store records these; the rules about them live in the core ([ADR 5](adr/0005-agents-propose-people-accept.md)).

- **Proposals** (`add_proposal`, `get_proposal`, `list_proposals`, `set_proposal_status`, `set_quote_check`) start as `pending`. A set proposal carries `field`, `value`, the `current_value` it expects to replace and the `record_version` it was made against; a create carries `fields`. `list_proposals` filters by `status` (one or a list), `table`, `rid`, `field`, `origin`, `run`, `confidence` (as the proposer gave it, not as the core caps it for a reviewer) and `quote_result` (the `result` in its `quote_check`, such as `verified`).
- **Staleness is per field** ([ADR 8](adr/0008-store-guarantees.md)). A set proposal is stale only when its record has moved on *and* its field no longer holds `current_value`, or the record has been retired. A retire or unretire proposal is stale when its record has moved on at all ([ADR 15](adr/0015-undoing-a-create-or-a-retire.md)). An unchanged `record_version` is the quick check that nothing is stale. The core decides and sets the status; the store keeps the version.
- **Reviews** (`add_review`, `list_reviews`) record each decision on a proposal; a proposal can have several (spot checks). A review records `spot_check` for a decision on a proposal held back from bulk accept, `bulk` for one accepted in one go without being looked at on its own, and the `seed` that drew the spot-check sample for either ([ADR 10](adr/0010-reviewing-in-bulk.md)). `list_reviews()` with no proposal lists every review in the register, for the spot-check report.
- **Sources** (`source_for`, `get_source`) are stored once per normalised URL; the core normalises it first. A known URL keeps the title it was first stored with.
- **Claims** (`add_claim`, `list_claims`) hold the evidence behind an accepted value and point at a source. A claim with no `field` (and no value) holds the evidence for retiring a record.
- **Page text** (`add_page_text`, `get_page_text`) is the text the quote check read from a page, stored once per hash ([ADR 8](adr/0008-store-guarantees.md)). The core computes the hash (`sha256:` and the hex digest of the text); adding a hash the store already holds returns the row it has. Proposals and claims name it as `text_hash` in their `quote_check`, so a reviewer can read the quote in context and a recheck still has the text after the page changes.
- **Candidates** (`add_candidate`, `get_candidate`, `list_candidates`, `set_candidate_status`) are the inbox: what source adapters found, waiting for triage before anything becomes a proposal. A candidate records the adapter that found it (`source`), the `query`, a `title`, its `external_ids` (`url`, `doi`, `arxiv`, a repository ID and so on), its own `date`, a `snippet`, its `licence` as the source names it, and the adapter's raw `payload`. It starts as `new`; `set_candidate_status` makes it `proposed`, `dismissed` or `duplicate`, recording who decided and when, the `reason`, and the `proposal_id` made from it, each call replacing the last decision. Nothing is deleted. `list_candidates` filters by `status` (one or a list) and `source`.

Closed lists (a proposal's kind, origin, confidence and status, a review's decision and a candidate's status) are checked as they are written: a value outside the list is refused with a `StoreError` that lists the values allowed.

```python
proposal = store.add_proposal(
    kind="set",
    table="frameworks",
    origin="cli",
    rid="F001",
    field="status",
    record_version=store.get("F001").version,
    current_value="maintenance",
    value="archived",
    confidence="high",
    reason="The repository is archived",
)
accept(proposal.id, "reviewer")
source = store.source_for("https://github.com/django/django", title="Django on GitHub")
store.add_claim(
    table="frameworks",
    rid="F001",
    field="status",
    value="archived",
    source_id=source.id,
    quote="This repository has been archived by the owner",
    proposal_id=proposal.id,
)
```

## Errors

Every error the store raises on purpose is a `StoreError`. None of its methods lets a raw SQLAlchemy or SQLite error escape for a problem with the database itself.

| Error | When |
|-------|------|
| `StoreNotFound` | Opening a store that doesn't exist, or an empty database, without `create=True` |
| `StoreFormatError` | The database was made by a newer Watchbook, belongs to another app, isn't a SQLite database, lacks a table or column this Watchbook uses (made by a build from before store format 1 last changed), or can't be upgraded because its tables aren't the ones its format makes or its rows don't refer to each other properly |
| `StoreBusy` | A write couldn't get the write lock, a read stayed blocked, or every connection was busy, for longer than the busy timeout |
| `VersionConflict` | The record isn't at the version the change expected |
| `RecordExists` | Creating or seeding an ID that is already taken, in any table |
| `RecordNotFound`, `ProposalNotFound`, `SourceNotFound`, `CandidateNotFound` | No row has that ID |
| `RegisterNotEmpty` | Seeding a register that already has records, replacing a seed someone has built on (any proposal, review, source, claim, page text or candidate counts), or loading a state into a store that holds any row |
| `StoreError` itself | A value the store can't keep, a value outside a closed list, a damaged, read-only or unopenable database, a full disk, or a store URL it can't use |

A filter on a list or object, or on an integer too large for SQLite, raises `ValueError` or `TypeError`: those are mistakes in the calling code, not in the data.

## The store format and upgrades

A store records its format number in its `meta` table. Opening an older store upgrades it one step at a time, in one transaction; a newer one is refused. Store format 1 was edited in place until the first release, 0.1.0a1; since then every change to the tables bumps the format and adds an upgrade step ([ADR 8](adr/0008-store-guarantees.md), and the checklist in [CONTRIBUTING.md](../CONTRIBUTING.md#changing-the-formats-or-the-cli-contract)). Because format 1 changed in place, opening a store at the current format also checks it has every table and column this Watchbook uses, and refuses one that doesn't with a `StoreFormatError` naming what is missing, rather than failing later on a raw SQLite error.

| Format | Since | Change | Upgrade step |
|--------|-------|--------|--------------|
| 1 | 0.1.0a1 | The first release's tables | |
| 2 | after 0.1.0a2 | `unretire` joins the event ops and proposal kinds ([ADR 15](adr/0015-undoing-a-create-or-a-retire.md)) | Rebuilds `events` and `proposals`, whose closed lists are CHECK constraints SQLite can't alter, from their own definitions with the list widened, keeping every row |
| 3 | after 0.1.0a2 | The `candidates` table, the inbox of what source adapters find | Creates the table and its indexes; nothing already stored changes |
| 4 | after 0.1.0a2 | A candidate's `licence` | Rebuilds `candidates` with the new column after `snippet`, keeping every row; a candidate from before has no licence |

An upgrade step runs with foreign keys off, as SQLite requires to rebuild a table that others refer to, and the upgrade checks every reference before it commits; if one is broken, or a table isn't the one its format makes, the store is refused and left as it was.

## Capacity

Filters, search and lists read every record in a table, which suits registers of up to about 20,000 records. On a laptop, search takes about 3 ms per 1,000 records and a lookup by ID 0.1 ms at any size. Past that, the next steps are paging for the review UI, an index or a link table for back-links and unique checks, and full-text search; the measured figures are in the `sql.py` docstring.

## Testing a store

`tests/store/test_contract.py` is the contract every store must pass: each test runs against an in-memory and an on-disk SQLite store, and a second store (Postgres, files) joins by adding one line to `STORES`. Tests that are specific to SQLite are in `test_sql_store.py`, opening from a project in `test_open.py`, and tests that share one store file between real OS processes in `test_processes.py`. Tests never touch the network.
