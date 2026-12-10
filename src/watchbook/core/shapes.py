"""The JSON shapes of records, proposals and candidates that the CLI and MCP give agents.

They are part of the public CLI contract (docs/cli.md), so a field is added
here, never renamed or removed.
"""

from datetime import datetime
from typing import Any

from watchbook.core.links import Link
from watchbook.core.policy import why_not_eligible
from watchbook.core.proposals import shown_confidence
from watchbook.core.register import Register
from watchbook.store import Candidate, Claim, Proposal, Record


def when(moment: datetime | None) -> str | None:
    """A time as ISO 8601 UTC text with a Z, to the second."""
    if moment is None:
        return None
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def proposal_json(proposal: Proposal) -> dict[str, Any]:
    return {
        "id": proposal.id,
        "kind": proposal.kind,
        "status": proposal.status,
        "table": proposal.table,
        "rid": proposal.rid,
        "field": proposal.field,
        "current_value": proposal.current_value,
        "value": proposal.value,
        "fields": None if proposal.fields is None else dict(proposal.fields),
        "evidence": proposal.evidence,
        "quote_check": proposal.quote_check,
        "confidence": shown_confidence(proposal),
        "confidence_given": proposal.confidence,
        "reason": proposal.reason,
        "origin": proposal.origin,
        "run": proposal.run,
        "note": proposal.note,
        "proposer_meta": dict(proposal.proposer_meta),
        "record_version": proposal.record_version,
        "created_at": when(proposal.created_at),
    }


def candidate_json(candidate: Candidate) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "status": candidate.status,
        "source": candidate.source,
        "query": candidate.query,
        "title": candidate.title,
        "external_ids": dict(candidate.external_ids),
        "date": candidate.date,
        "snippet": candidate.snippet,
        "licence": candidate.licence,
        "payload": candidate.payload,
        "proposal_id": candidate.proposal_id,
        "reason": candidate.reason,
        "found_at": when(candidate.found_at),
        "triaged_by": candidate.triaged_by,
        "triaged_at": when(candidate.triaged_at),
    }


def dry_run_proposal_json(proposal: Proposal) -> dict[str, Any]:
    """A proposal from a dry run: its ID and creation time were never kept, so both are null."""
    return {**proposal_json(proposal), "id": None, "created_at": None}


def listed_proposal_json(register: Register, proposal: Proposal) -> dict[str, Any]:
    """A proposal with ``bulk``: whether review would offer it in one go, and why not."""
    reasons = why_not_eligible(register, proposal) if proposal.status == "pending" else None
    bulk = None if reasons is None else {"offered": not reasons, "reasons": reasons}
    return {**proposal_json(proposal), "bulk": bulk}


def claim_json(claim: Claim) -> dict[str, Any]:
    return {
        "field": claim.field,
        "value": claim.value,
        "quote": claim.quote,
        "source": claim.source_id,
        "quote_check": claim.quote_check,
        "proposal": claim.proposal_id,
        "recorded_at": when(claim.recorded_at),
    }


def record_json(record: Record) -> dict[str, Any]:
    return {
        "id": record.rid,
        "table": record.table,
        "data": dict(record.data),
        "version": record.version,
        "retired": record.retired_at is not None,
        "updated_at": when(record.updated_at),
    }


def link_json(link: Link) -> dict[str, str]:
    return {"rid": link.rid, "field": link.field}
