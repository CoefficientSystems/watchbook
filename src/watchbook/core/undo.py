"""Undo: a reverting proposal that goes through review like any other (ADR 5).

Undoing an accepted ``set`` proposes putting the field back to the value it held
before, with origin ``undo``. When a claim stands behind that earlier value, the
undo carries its evidence, so the value keeps its proof once restored. It is
refused (``review.undo``) when the field has changed again since (saying so when
an undo did it), and for a retired record (``record.retired``).

Undoing an accepted ``create`` proposes retiring the record it made, and
undoing an accepted ``retire`` proposes bringing the record back, as an
``unretire`` proposal; only an undo proposes one. An undo of either kind can be
undone in turn (ADR 15). Each is refused once the record has moved on since the
accept, as an undo of a set is once its field has: with ``review.undo``, naming
the undo when one did it, or ``record.retired`` for a record retired since. An
undo that would retire a record is refused while live records link to it
(``record.linked``), as any retire is.
"""

from typing import cast

from watchbook.core.links import refuse_if_linked
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.core.values import has_value, same_value
from watchbook.evidence import NOT_REQUIRED, QuoteCheck
from watchbook.store import Proposal, Record, Store, retry_busy
from watchbook.store.interface import JSON


def propose_undo(register: Register, proposal_id: int, *, by: str, reason: str = "") -> Proposal:
    """Propose reverting accepted proposal ``proposal_id``. Raises Refused."""
    store = register.store
    proposal = store.get_proposal(proposal_id)
    if proposal is None:
        raise Refused.one("proposal.not_found", f"there is no proposal {proposal_id}")
    if proposal.status != "accepted":
        message = (
            f"proposal {proposal_id} is {proposal.status}; only an accepted change can be undone"
        )
        raise Refused.one("review.undo", message, proposal.rid)
    assert proposal.rid is not None
    record = store.get(proposal.rid)
    assert record is not None  # nothing is ever deleted
    reason = reason or f"Undo proposal {proposal_id}"
    meta = {"undoes": proposal_id, "by": by}
    match proposal.kind:
        case "set":
            return _undo_set(register, proposal, record, reason, meta)
        case "create" | "unretire":
            _refuse_if_moved_on(store, proposal, record, live=True)
            refuse_if_linked(register, record.rid)
            back = "retire"
        case "retire":
            _refuse_if_moved_on(store, proposal, record, live=False)
            back = "unretire"

    def store_undo() -> Proposal:
        return store.add_proposal(
            kind=back,
            table=record.table,
            origin="undo",
            rid=record.rid,
            record_version=record.version,
            reason=reason,
            quote_check=NOT_REQUIRED,
            proposer_meta=meta,
        )

    return retry_busy(store_undo)


def _refuse_if_moved_on(store: Store, proposal: Proposal, record: Record, *, live: bool) -> None:
    """Refuse unless ``record`` is as the accept of ``proposal`` left it.

    ``live`` is whether that accept left the record live (a create, an
    unretire) or retired (a retire). The record has moved on when its version
    is past the one the accept's own event gave it.
    """
    pid, rid = proposal.id, record.rid
    if (record.retired_at is None) != live:
        undone = _undone_by(store, proposal)
        if undone is not None:
            raise Refused.one("review.undo", f"proposal {pid} was already undone by #{undone}", rid)
        if live:
            raise Refused.one(
                "record.retired", f"{rid} is retired, so proposal {pid} can't be undone", rid
            )
        raise Refused.one(
            "review.undo", f"{rid} isn't retired any more, so proposal {pid} can't be undone", rid
        )
    events = store.list_events(rid=rid)
    versions = [e.version for e in events if e.proposal_id == pid and e.version is not None]
    if record.version != max(versions, default=None):
        then = ", or propose retiring it" if live else ""
        raise Refused.one(
            "review.undo",
            f"{rid} has changed since proposal {pid} was accepted, so it can't be undone; "
            f"undo the later changes first{then}",
            rid,
        )


def _undo_set(
    register: Register, proposal: Proposal, record: Record, reason: str, meta: dict[str, JSON]
) -> Proposal:
    store = register.store
    assert proposal.rid is not None and proposal.field is not None
    proposal_id = proposal.id
    reviews = store.list_reviews(proposal_id)
    applied = proposal.value
    if reviews and reviews[-1].decision == "edit":
        applied = reviews[-1].final_value
    if record.retired_at is not None:
        message = f"{proposal.rid} is retired, so proposal {proposal_id} can't be undone"
        raise Refused.one("record.retired", message, proposal.rid)
    now = record.data.get(proposal.field)
    if not same_value(now, applied):
        undone = _undone_by(store, proposal)
        if undone is not None:
            message = f"proposal {proposal_id} was already undone by #{undone}"
        else:
            message = (
                f"{proposal.rid}.{proposal.field} has changed again since proposal {proposal_id} "
                f"was accepted (it is now {now!r}), so it can't be undone"
            )
        raise Refused.one("review.undo", message, proposal.rid, proposal.field)
    evidence, quote_check = _restored_evidence(store, proposal)

    def store_undo() -> Proposal:
        with store.transaction():
            undo = store.add_proposal(
                kind="set",
                table=proposal.table,
                origin="undo",
                rid=proposal.rid,
                field=proposal.field,
                record_version=record.version,
                current_value=now,
                value=proposal.current_value,
                reason=reason,
                evidence=evidence,
                quote_check=quote_check,
                proposer_meta=meta,
            )
            # Undoing an accept that changed nothing (it only added evidence) has nothing to do.
            if same_value(now, proposal.current_value):
                undo = store.set_proposal_status(undo.id, "already")
            return undo

    return retry_busy(store_undo)


def _undone_by(store: Store, proposal: Proposal) -> int | None:
    """The accepted undo of ``proposal``, if there is one."""
    for other in store.list_proposals(status="accepted", rid=proposal.rid, origin="undo"):
        if other.proposer_meta.get("undoes") == proposal.id:
            return other.id
    return None


def _restored_evidence(store: Store, proposal: Proposal) -> tuple[JSON, QuoteCheck]:
    """The evidence and quote check of the latest claim behind the value an undo restores.

    A value nobody claimed (a seeded one) has none, and the undo needs none.
    """
    claims = [
        claim
        for claim in store.list_claims(rid=proposal.rid, field=proposal.field)
        if same_value(claim.value, proposal.current_value)
    ]
    if not claims or not has_value(proposal.current_value):
        return None, NOT_REQUIRED
    claim = max(claims, key=lambda c: c.id)
    source = store.get_source(claim.source_id)
    assert source is not None
    evidence: dict[str, str] = {"url": source.url, "quote": claim.quote}
    if source.title:
        evidence["title"] = source.title
    check = cast(QuoteCheck, dict(claim.quote_check or NOT_REQUIRED))
    check["restored_from_claim"] = claim.id
    return evidence, check
