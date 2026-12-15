"""The store: a narrow internal interface and its one implementation, SQLAlchemy Core.

How to use it, with examples: docs/store.md. What it guarantees: ADR 8.
"""

from watchbook.store.interface import (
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
    StoreBusy,
    StoreError,
    StoreFormatError,
    StoreNotFound,
    StoreReader,
    StoreState,
    VersionConflict,
)
from watchbook.store.open import open_store
from watchbook.store.retry import retry_busy

__all__ = [
    "Candidate",
    "CandidateNotFound",
    "Claim",
    "Event",
    "PageText",
    "Proposal",
    "ProposalNotFound",
    "Record",
    "RecordExists",
    "RecordNotFound",
    "RegisterNotEmpty",
    "Review",
    "Source",
    "SourceNotFound",
    "Store",
    "StoreBusy",
    "StoreError",
    "StoreFormatError",
    "StoreNotFound",
    "StoreReader",
    "StoreState",
    "VersionConflict",
    "open_store",
    "retry_busy",
]
