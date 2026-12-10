"""The store's tables, in SQLAlchemy Core.

Record data is one JSON column (ADR 2): there is no table per register table,
so a schema change needs no migration.

Changing these tables is different: every change bumps STORE_FORMAT and adds
an upgrade step in watchbook.store.format (ADR 8). Format 1 was edited in place
until the first release, 0.1.0a1; format 2 is the first change since (ADR 15),
format 3 adds the candidates inbox, and format 4 a candidate's licence.
"""

from datetime import UTC, datetime
from typing import Any, get_args

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Dialect,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    TypeDecorator,
)

from watchbook.store.interface import (
    CandidateStatus,
    Confidence,
    Decision,
    EventOp,
    Origin,
    ProposalKind,
    ProposalStatus,
)

STORE_FORMAT = 4


def one_of(column: str, values: Any) -> CheckConstraint:
    """A CHECK that ``column`` holds one of a Literal's values (NULL passes).

    Built from the interface's Literal types, so the database and the type
    checker can't disagree about the closed lists.
    """
    allowed = ", ".join(f"'{value}'" for value in get_args(values))
    return CheckConstraint(f'"{column}" IN ({allowed})', name=column)


class UTCDateTime(TypeDecorator[datetime]):
    """An aware datetime, stored as ISO 8601 text in UTC.

    Text sorts and diffs the same on every database, and keeps the time zone,
    which SQLite's own DateTime drops.
    """

    impl = String(32)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(f"store times must be timezone-aware, got {value!r}")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def process_result_value(self, value: str | None, dialect: Dialect) -> datetime | None:
        return None if value is None else datetime.fromisoformat(value)


# JSON columns that may hold nothing store SQL NULL rather than the JSON text "null".
OptionalJSON = JSON(none_as_null=True)

# Constraint names carry their table, so they are unique on every database.
metadata = MetaData(naming_convention={"ck": "ck_%(table_name)s_%(constraint_name)s"})

meta = Table(
    "meta",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)

# IDs are unique across the register (docs/formats.md), so rid is unique on its own.
records = Table(
    "records",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("table", String(64), nullable=False),
    Column("rid", String(64), nullable=False, unique=True),
    Column("data", JSON, nullable=False),
    Column("version", Integer, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    Column("retired_at", UTCDateTime),
    Index("ix_records_table", "table"),
)

proposals = Table(
    "proposals",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("kind", String(16), nullable=False),
    Column("table", String(64), nullable=False),
    Column("rid", String(64)),
    Column("field", String(64)),
    # The version of the record the proposal was made against (ADR 8).
    Column("record_version", Integer),
    Column("current_value", OptionalJSON),
    Column("value", OptionalJSON),
    Column("fields", OptionalJSON),
    Column("origin", String(16), nullable=False),
    Column("run", Text),
    Column("confidence", String(8)),
    Column("reason", Text, nullable=False),
    Column("evidence", OptionalJSON),
    Column("quote_check", OptionalJSON),
    Column("proposer_meta", JSON, nullable=False),
    Column("note", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    one_of("kind", ProposalKind),
    one_of("origin", Origin),
    one_of("confidence", Confidence),
    one_of("status", ProposalStatus),
    Index("ix_proposals_status", "status"),
    Index("ix_proposals_target", "table", "rid", "field"),
)

# Append-only: rows are inserted and never updated. The one deletion is replacing
# a seed nobody has built on, when the seed event is the whole history (ADR 9).
events = Table(
    "events",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("at", UTCDateTime, nullable=False),
    Column("actor", Text, nullable=False),
    Column("op", String(16), nullable=False),
    # No table or record for an event that covers the whole register (the seed).
    Column("table", String(64)),
    Column("rid", String(64)),
    Column("field", String(64)),
    Column("before", OptionalJSON),
    Column("after", OptionalJSON),
    Column("proposal_id", Integer, ForeignKey("proposals.id")),
    Column("version", Integer),
    one_of("op", EventOp),
    Index("ix_events_target", "table", "rid"),
)

reviews = Table(
    "reviews",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("proposal_id", Integer, ForeignKey("proposals.id"), nullable=False),
    Column("decision", String(8), nullable=False),
    Column("final_value", OptionalJSON),
    Column("reviewer", Text, nullable=False),
    Column("note", Text, nullable=False),
    Column("spot_check", Boolean, nullable=False),
    Column("bulk", Boolean, nullable=False),
    Column("seed", Integer),
    Column("decided_at", UTCDateTime, nullable=False),
    one_of("decision", Decision),
    Index("ix_reviews_proposal", "proposal_id"),
)

sources = Table(
    "sources",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("url", Text, nullable=False, unique=True),
    Column("title", Text),
    Column("first_seen", UTCDateTime, nullable=False),
)

claims = Table(
    "claims",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("table", String(64), nullable=False),
    Column("rid", String(64), nullable=False),
    Column("field", String(64)),  # none for evidence about the whole record (a retire)
    Column("value", OptionalJSON),
    Column("source_id", Integer, ForeignKey("sources.id"), nullable=False),
    Column("quote", Text, nullable=False),
    Column("quote_check", OptionalJSON),
    Column("confidence", String(8)),
    Column("proposal_id", Integer, ForeignKey("proposals.id")),
    Column("recorded_at", UTCDateTime, nullable=False),
    one_of("confidence", Confidence),
    Index("ix_claims_target", "table", "rid", "field"),
)

# The text the quote check read from a page, one row per distinct text (ADR 8).
# Proposals and claims name it by hash in their quote_check.
page_texts = Table(
    "page_texts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("text_hash", String(80), nullable=False, unique=True),
    Column("text", Text, nullable=False),
    Column("first_seen", UTCDateTime, nullable=False),
)

# The inbox: what source adapters found, for triage before anything becomes a
# proposal. A candidate's status changes as it is triaged; nothing is deleted.
candidates = Table(
    "candidates",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source", String(64), nullable=False),
    Column("query", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("external_ids", JSON, nullable=False),
    Column("date", String(10)),
    Column("snippet", Text),
    Column("licence", Text),
    Column("payload", OptionalJSON),
    Column("status", String(16), nullable=False),
    Column("proposal_id", Integer, ForeignKey("proposals.id")),
    Column("reason", Text, nullable=False),
    Column("found_at", UTCDateTime, nullable=False),
    Column("triaged_by", Text),
    Column("triaged_at", UTCDateTime),
    one_of("status", CandidateStatus),
    Index("ix_candidates_status", "status"),
    Index("ix_candidates_source", "source"),
)
