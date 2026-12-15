"""The store interface: everything the core may ask of storage.

It is internal and deliberately narrow (ADR 3), so a second store can be added
without a plug-in mechanism. The store saves and loads data; it doesn't judge
it. Validation, derived fields, proposal statuses and URL normalisation belong
to the core, which calls the store through this interface only. The store does
refuse what it couldn't store faithfully: a value JSON can't hold, or a value
outside one of the closed lists below (a type error, not a judgement).

How to use it, with examples, is in docs/store.md.

Record data is a JSON object of field values (ADR 2), stored as given: empty
fields omitted, dates as ``YYYY-MM-DD`` strings, derived fields never present.
Rows come back as frozen dataclasses; the store assigns their IDs and times,
except in ``load``, which keeps them (a restore).
Their mappings (``Record.data``, ``Proposal.fields`` and ``proposer_meta``, and
``Candidate.external_ids``) are read-only views, so a row can be handed to a
derived rule safely; the lists and objects inside them are plain JSON values.
A row hashes by its identity: a record by its ID and version, every other row
by its ID.
"""

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

# Any value json.dumps accepts: the field values, evidence and quote checks.
type JSON = Any

# An undo is a reverse proposal (ADR 5), so it shows in history as ordinary events:
# undoing a set logs set events, a create's undo a retire and a retire's undo an
# unretire (ADR 15). Only an undo proposes an unretire.
EventOp = Literal["seed", "create", "set", "retire", "unretire"]
ProposalKind = Literal["set", "create", "retire", "unretire"]
ProposalStatus = Literal["pending", "accepted", "rejected", "stale", "superseded", "already"]
Origin = Literal["cli", "mcp", "undo", "import", "ingest", "rule", "lint", "watch"]
"""Where a proposal came in, set by the engine, never claimed by the proposer (ADR 10)."""
Confidence = Literal["high", "medium", "low"]
Decision = Literal["accept", "reject", "edit"]
CandidateStatus = Literal["new", "proposed", "dismissed", "duplicate"]


@dataclass(frozen=True)
class Record:
    """One record. ``version`` starts at 1 and goes up by one on every change.

    ``data`` is read-only at its top level. The lists and objects inside it are
    fresh copies on every read: changing one changes nothing in the store, but
    code that hands a record to a rule shouldn't rely on it being deeply frozen.
    """

    table: str
    rid: str
    data: Mapping[str, JSON]
    version: int
    created_at: datetime
    updated_at: datetime
    retired_at: datetime | None

    def __hash__(self) -> int:
        return hash((self.rid, self.version))


@dataclass(frozen=True)
class Event:
    """One entry in the append-only history.

    A record's events are written by the store as the record changes: one
    ``create`` event holding the data, one ``set`` event per changed field, or
    one ``retire`` or ``unretire`` event. An event with no ``table`` or ``rid`` covers the whole
    register, such as the seed import.

    ``version`` is the record's version after the change, so a record's version
    and times can be rebuilt from its history (the snapshot relies on this). It
    is None for an event that covers the whole register.
    """

    id: int
    at: datetime
    actor: str
    op: EventOp
    table: str | None
    rid: str | None
    field: str | None
    before: JSON
    after: JSON
    proposal_id: int | None
    version: int | None

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class Proposal:
    """A suggested change. A create carries ``fields``; a set carries ``field`` and ``value``.

    ``record_version`` is the version of the target record when the proposal was
    made. Staleness is per field (ADR 8): a set proposal is stale only if the
    record has moved on and its field no longer holds ``current_value``, or the
    record is retired. The core decides; the store only keeps the version.
    """

    id: int
    kind: ProposalKind
    table: str
    rid: str | None
    field: str | None
    record_version: int | None
    current_value: JSON
    value: JSON
    fields: Mapping[str, JSON] | None
    origin: Origin
    run: str | None
    confidence: Confidence | None
    reason: str
    evidence: JSON
    quote_check: JSON
    proposer_meta: Mapping[str, JSON]
    note: str
    status: ProposalStatus
    created_at: datetime

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class Review:
    """A person's decision on a proposal.

    ``spot_check`` marks a decision on a proposal held back from bulk accept to
    be checked one by one; ``bulk`` one made by accepting many at once, which the
    person didn't look at one by one. Both record the ``seed`` that drew the
    spot-check sample (ADR 10).
    """

    id: int
    proposal_id: int
    decision: Decision
    final_value: JSON
    reviewer: str
    note: str
    spot_check: bool
    bulk: bool
    seed: int | None
    decided_at: datetime

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class Source:
    """A cited page, stored once by its normalised URL."""

    id: int
    url: str
    title: str | None
    first_seen: datetime

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class Claim:
    """The evidence behind an accepted value, or (``field`` None) behind retiring a record."""

    id: int
    table: str
    rid: str
    field: str | None
    value: JSON
    source_id: int
    quote: str
    quote_check: JSON
    confidence: Confidence | None
    proposal_id: int | None
    recorded_at: datetime

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class PageText:
    """The text the quote check read from a page, stored once per hash (ADR 8).

    ``text_hash`` is ``sha256:`` and the hex digest of the text. Proposals and
    claims name it in their ``quote_check``, so a reviewer can read the quote in
    context and a recheck still has the text after the page changes.
    """

    id: int
    text_hash: str
    text: str
    first_seen: datetime

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class Candidate:
    """Something a source adapter found, waiting in the inbox for triage.

    ``source`` names the adapter that found it and ``query`` the search that did.
    ``external_ids`` name the item where it came from (``url``, ``doi``,
    ``arxiv``, a repository ID and so on); ``date`` is the item's own date as
    ``YYYY-MM-DD``, if it has one; ``licence`` is its licence as the source
    names it, if it names one; ``payload`` is the adapter's raw result.
    ``reason`` says why it was dismissed, and ``proposal_id`` names the proposal
    made from it. ``triaged_by`` and ``triaged_at`` record the last status change.
    """

    id: int
    source: str
    query: str
    title: str
    external_ids: Mapping[str, JSON]
    date: str | None
    snippet: str | None
    licence: str | None
    payload: JSON
    status: CandidateStatus
    proposal_id: int | None
    reason: str
    found_at: datetime
    triaged_by: str | None
    triaged_at: datetime | None

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True)
class StoreState:
    """Everything a store holds: what ``dump`` reads and ``load`` writes (ADR 8).

    Records are in the order they were created, every other row in ID order.
    """

    records: tuple[Record, ...]
    events: tuple[Event, ...]
    proposals: tuple[Proposal, ...]
    reviews: tuple[Review, ...]
    sources: tuple[Source, ...]
    claims: tuple[Claim, ...]
    page_texts: tuple[PageText, ...] = ()
    candidates: tuple[Candidate, ...] = ()


class StoreError(Exception):
    """Base class for every error a store raises on purpose."""


class StoreNotFound(StoreError):
    """There is no store here yet. Only an explicit create makes one (ADR 8)."""


class StoreFormatError(StoreError):
    """The database was made by a newer Watchbook, or isn't a Watchbook store."""


class RecordExists(StoreError):
    """A record with this ID already exists, in any table."""


class RecordNotFound(StoreError):
    """No record has this ID."""


class ProposalNotFound(StoreError):
    """No proposal has this ID."""


class SourceNotFound(StoreError):
    """No source has this ID."""


class CandidateNotFound(StoreError):
    """No candidate has this ID."""


class RegisterNotEmpty(StoreError):
    """The register already holds data, so it can't be seeded or loaded."""


class StoreBusy(StoreError):
    """The store stayed locked, or every connection to it busy, for longer than the busy timeout."""


class VersionConflict(StoreError):
    """The record changed since the caller read it, so the write was refused."""


class StoreReader(Protocol):
    """The store's read methods: what code that must only read the register gets.

    Exporters get a ``ReadOnlyStore`` (store/reader.py), which offers only these,
    so a write fails at once (ADR 5, ADR 14).
    """

    # Records. IDs are unique across the register, so an ID alone finds a record.

    def get(self, rid: str) -> Record | None:
        """The record with this ID, retired or not, or None."""
        ...

    def list_records(
        self,
        table: str,
        *,
        where: Mapping[str, JSON] | None = None,
        include_retired: bool = False,
    ) -> list[Record]:
        """Records in ``table`` whose fields match every ``where`` entry.

        A field matches when it equals the value or, for a list field, holds it.
        None matches an empty field: absent, null, empty text or an empty list.
        """
        ...

    def search(
        self, text: str, *, table: str | None = None, include_retired: bool = False
    ) -> list[Record]:
        """Records whose ID or any text value contains ``text``, ignoring case.

        Blank ``text`` matches every record, as an empty search box would.
        """
        ...

    def dump(self) -> StoreState:
        """Every row the store holds, read in one transaction so it is consistent."""
        ...


class Store(StoreReader, Protocol):
    """Storage for one register.

    Every write runs in a transaction of its own unless it is inside
    ``transaction()``, which makes all the writes in it one: they all happen or
    none do. A ``transaction()`` inside another is a savepoint: if it fails, its
    own writes are undone and the outer one carries on. Lists come back in the
    order the rows were created.

    The store writes every event itself (ADR 8), so a record can't change
    without one. A change that would leave a record as it is does nothing:
    the version is still checked, but nothing is bumped or logged.

    The read methods (get, list_records, search and dump) are StoreReader's.
    """

    def transaction(self) -> AbstractContextManager[None]: ...

    def close(self) -> None: ...

    def create_record(
        self,
        table: str,
        rid: str,
        data: Mapping[str, JSON],
        *,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        """Add a record at version 1, with a ``create`` event.

        Raises RecordExists if the ID is taken, or ProposalNotFound.
        """
        ...

    def update_record(
        self,
        rid: str,
        data: Mapping[str, JSON],
        *,
        expected_version: int,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        """Replace a record's data, bump its version and log a ``set`` event per changed field.

        A field missing from ``data`` counts as None. Values are compared as
        JSON, so ``true`` and ``1`` differ. A retired record can still be
        updated; whether it should be is for the core to decide.

        Raises RecordNotFound, ProposalNotFound, or VersionConflict if the
        record isn't at ``expected_version``.
        """
        ...

    def retire_record(
        self,
        rid: str,
        *,
        expected_version: int,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        """Mark a record retired, bump its version and log a ``retire`` event.

        Nothing is ever deleted. Retiring a retired record does nothing.
        """
        ...

    def unretire_record(
        self,
        rid: str,
        *,
        expected_version: int,
        actor: str,
        proposal_id: int | None = None,
    ) -> Record:
        """Bring a retired record back, bump its version and log an ``unretire`` event.

        Its data is as it was when retired. Un-retiring a live record does
        nothing. Only an undo asks for this (ADR 15); whether the record still
        fits the schema is for the core to decide.

        Raises RecordNotFound, ProposalNotFound, or VersionConflict if the
        record isn't at ``expected_version``.
        """
        ...

    def seed_records(
        self, records: Sequence[tuple[str, str, Mapping[str, JSON]]], *, actor: str
    ) -> Event:
        """Fill an empty register in one go: the seed import (ADR 5).

        Each item is ``(table, rid, data)``, created at version 1. One seed event
        covers them all, with the number of records per table; the records get
        no events of their own, so the seed event is their history (ADR 8).
        Raises RegisterNotEmpty if any record exists, retired or not,
        RecordExists if an ID repeats, and ValueError if there is nothing to seed.
        """
        ...

    def replace_seed(
        self, records: Sequence[tuple[str, str, Mapping[str, JSON]]], *, actor: str
    ) -> Event:
        """Seed the register again while nobody has built on its seed (ADR 9).

        In one transaction: if the register holds nothing but its seed (the seed
        event and the seeded records, and no other event, proposal, review,
        source or claim), remove them and seed ``records`` as ``seed_records``
        does. An empty register is simply seeded. Raises RegisterNotEmpty, and
        changes nothing, if anything else is there; otherwise raises what
        ``seed_records`` raises, leaving the old seed in place, even inside a
        caller's transaction that catches the error.
        """
        ...

    # The whole state, for snapshot and restore (ADR 8); dump is StoreReader's.

    def load(self, state: StoreState) -> None:
        """Write ``state`` into a store that holds nothing, keeping every ID and time.

        It writes no events of its own: ``state.events`` is the history. All or
        nothing, in one transaction. Raises RegisterNotEmpty if the store holds
        any row, RecordExists if a record ID repeats, and StoreError for a value
        it can't keep or a reference to a row that isn't there.
        """
        ...

    # History.

    def list_events(
        self, *, table: str | None = None, rid: str | None = None, op: EventOp | None = None
    ) -> list[Event]: ...

    # Proposals and reviews. Status rules live in the core; the store only records them.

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
        """Add a proposal with status pending."""
        ...

    def get_proposal(self, proposal_id: int) -> Proposal | None: ...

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
        """Proposals matching every filter given.

        ``confidence`` is the confidence the proposer gave, not the one shown to
        a reviewer, which the core caps. ``quote_result`` matches the ``result``
        in a proposal's ``quote_check``, such as ``verified`` or ``not_found``.
        """
        ...

    def set_proposal_status(self, proposal_id: int, status: ProposalStatus) -> Proposal:
        """Raises ProposalNotFound if there is no such proposal."""
        ...

    def set_quote_check(self, proposal_id: int, quote_check: JSON) -> Proposal:
        """Replace a proposal's quote-check result, after a recheck."""
        ...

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
    ) -> Review: ...

    def list_reviews(self, proposal_id: int | None = None) -> list[Review]:
        """One proposal's reviews, or every review in the register."""
        ...

    # Evidence.

    def source_for(self, url: str, *, title: str | None = None) -> Source:
        """The source with this URL, added first if it is new. ``url`` is already normalised."""
        ...

    def get_source(self, source_id: int) -> Source | None: ...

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
    ) -> Claim: ...

    def list_claims(
        self, *, table: str | None = None, rid: str | None = None, field: str | None = None
    ) -> list[Claim]: ...

    def add_page_text(self, text_hash: str, text: str) -> PageText:
        """The page text with this hash, added first if it is new. The core computes the hash."""
        ...

    def get_page_text(self, text_hash: str) -> PageText | None: ...

    # The inbox: candidates found by source adapters. Triage rules live in the core.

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
        """Add a candidate with status new."""
        ...

    def get_candidate(self, candidate_id: int) -> Candidate | None: ...

    def list_candidates(
        self,
        *,
        status: CandidateStatus | Sequence[CandidateStatus] | None = None,
        source: str | None = None,
    ) -> list[Candidate]: ...

    def set_candidate_status(
        self,
        candidate_id: int,
        status: CandidateStatus,
        *,
        actor: str,
        reason: str = "",
        proposal_id: int | None = None,
    ) -> Candidate:
        """Record a triage decision: the status, who made it and when, why, and any proposal made.

        Each call replaces the last decision. Raises CandidateNotFound, or
        ProposalNotFound if ``proposal_id`` names no proposal.
        """
        ...
