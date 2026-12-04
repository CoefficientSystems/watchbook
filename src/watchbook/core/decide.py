"""People's decisions: accept, edit-then-accept and reject a proposal (ADR 5).

This module is for people's surfaces only: ``watchbook review``, ``accept`` and
``reject`` at a terminal, and the review UI. The MCP server and the bundled
agent skills never import it, and a test checks that agent-facing modules
don't.

Accepting checks the proposal is still pending and still applies (per-field
staleness, ADR 8), then writes through ``apply_change``, records the review,
and marks other pending proposals for the same field superseded, all in one
transaction retried when the store is busy. A proposal found stale is marked
stale, and the accept is refused with ``proposal.stale``.
"""

from dataclasses import dataclass, field
from typing import Any

from watchbook.core.apply import ClaimEvidence, apply_change
from watchbook.core.policy import why_not_eligible
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.core.staleness import judge
from watchbook.core.validate import Violation, has_value, validate_record
from watchbook.core.values import same_value, without_empty
from watchbook.store import Proposal, Record, Review, StoreError, retry_busy
from watchbook.store.interface import JSON

UNSET: Any = object()
"""Accept the proposed value as it is (rather than an edited one)."""


@dataclass(frozen=True)
class Decision:
    """What a decision did: the proposal as it now is, the review, and any side effects.

    ``refused`` is set, and nothing else was done, when the proposal turned out
    to be stale or already done: its status changed, and the caller raises the
    refusal once that change is committed. ``superseded`` lists the competing
    proposals for the same field that the accept made superseded; ``already``
    those that proposed the very value written. ``lint`` lists how a record
    brought back by an unretire breaks the schema as it is now: only a unique
    value taken since refuses one (ADR 15), so the rest is reported here, as
    ``watchbook lint`` would report it.
    """

    proposal: Proposal
    review: Review | None
    record: Record | None = None
    superseded: list[int] = field(default_factory=list[int])
    already: list[int] = field(default_factory=list[int])
    refused: Refused | None = None
    lint: list[Violation] = field(default_factory=list[Violation])


def accept(
    register: Register,
    proposal_id: int,
    *,
    reviewer: str,
    note: str = "",
    value: JSON = UNSET,
    spot_check: bool = False,
    seed: int | None = None,
) -> Decision:
    """Accept a pending proposal, or with ``value`` edit it and accept. Raises Refused.

    ``value`` replaces a set proposal's value (decision ``edit``); the evidence
    stays, so the claim records the edited value against the same quote.
    """

    def run() -> Decision:
        with register.store.transaction():
            return accept_in_transaction(
                register,
                proposal_id,
                reviewer=reviewer,
                note=note,
                value=value,
                spot_check=spot_check,
                seed=seed,
            )

    decision = retry_busy(run)
    if decision.refused is not None:
        raise decision.refused  # after the commit, so the proposal's new status is kept
    return decision


def accept_in_transaction(
    register: Register,
    proposal_id: int,
    *,
    reviewer: str,
    note: str = "",
    value: JSON = UNSET,
    spot_check: bool = False,
    bulk: bool = False,
    seed: int | None = None,
) -> Decision:
    """Accept inside a transaction the caller opened (bulk accept uses a savepoint each).

    A stale or already-done proposal gets its new status, which the caller's
    transaction keeps, and the refusal comes back on ``Decision.refused``
    rather than raised, so the status change isn't rolled back. Any other
    refusal is raised.
    """
    store = register.store
    proposal = _pending(register, proposal_id)
    verdict, why = judge(store, proposal)
    if verdict != "current":
        changed = store.set_proposal_status(proposal.id, verdict)
        code = "proposal.stale" if verdict == "stale" else "proposal.not_pending"
        refused = Refused.one(code, f"proposal {proposal.id} is {verdict}: {why}", proposal.rid)
        return Decision(changed, None, refused=refused)
    edited = value is not UNSET
    if edited and proposal.kind != "set":
        raise Refused.one(
            "proposal.invalid",
            f"only a set proposal can be edited; {proposal.id} is a {proposal.kind}",
        )
    assert proposal.rid is not None
    final = (value if has_value(value) else None) if edited else proposal.value
    match proposal.kind:
        case "set":
            assert proposal.field is not None
            record = apply_change(
                register,
                kind="set",
                table=proposal.table,
                rid=proposal.rid,
                values={proposal.field: final},
                actor=reviewer,
                proposal_id=proposal.id,
                claims=_claims(proposal, {proposal.field: final}, edited=edited),
            )
        case "create":
            fields = without_empty(dict(proposal.fields or {}))
            record = apply_change(
                register,
                kind="create",
                table=proposal.table,
                rid=proposal.rid,
                values=fields,
                actor=reviewer,
                proposal_id=proposal.id,
                claims=_claims(proposal, fields),
            )
        case "retire":
            record = apply_change(
                register,
                kind="retire",
                table=proposal.table,
                rid=proposal.rid,
                actor=reviewer,
                proposal_id=proposal.id,
                claims=_claims(proposal, {}),
            )
        case "unretire":
            record = apply_change(
                register,
                kind="unretire",
                table=proposal.table,
                rid=proposal.rid,
                actor=reviewer,
                proposal_id=proposal.id,
            )
    lint: list[Violation] = []
    if proposal.kind == "unretire":
        lint = validate_record(register.schema, record.table, record.rid, record.data, store)
    review = store.add_review(
        proposal_id=proposal.id,
        decision="edit" if edited else "accept",
        reviewer=reviewer,
        final_value=final if edited else None,
        note=note,
        spot_check=spot_check,
        bulk=bulk,
        seed=seed,
    )
    accepted = store.set_proposal_status(proposal.id, "accepted")
    superseded: list[int] = []
    already: list[int] = []
    if proposal.kind == "set":
        for other in store.list_proposals(status="pending", rid=proposal.rid, field=proposal.field):
            done = same_value(other.value, final)
            store.set_proposal_status(other.id, "already" if done else "superseded")
            (already if done else superseded).append(other.id)
    return Decision(accepted, review, record, superseded, already, lint=lint)


def reject(
    register: Register,
    proposal_id: int,
    *,
    reviewer: str,
    note: str = "",
    spot_check: bool = False,
    seed: int | None = None,
) -> Decision:
    """Reject a pending proposal, with an optional note for the proposer. Raises Refused."""
    store = register.store

    def run() -> Decision:
        with store.transaction():
            proposal = _pending(register, proposal_id)
            review = store.add_review(
                proposal_id=proposal.id,
                decision="reject",
                reviewer=reviewer,
                note=note,
                spot_check=spot_check,
                seed=seed,
            )
            return Decision(store.set_proposal_status(proposal.id, "rejected"), review)

    return retry_busy(run)


@dataclass(frozen=True)
class BulkResult:
    """What bulk accept did: the proposals accepted, and why each of the others wasn't.

    ``already`` lists those that needed nothing by their turn, because accepting
    an earlier one in the batch gave the record the same value (ADR 11).
    """

    accepted: list[int]
    skipped: dict[int, str]
    already: list[int] = field(default_factory=list[int])


def bulk_accept(
    register: Register,
    proposal_ids: list[int],
    *,
    reviewer: str,
    note: str = "",
    seed: int | None = None,
) -> BulkResult:
    """Accept every proposal in ``proposal_ids`` that is eligible (watchbook.core.policy).

    Eligibility is checked again here, whatever the caller decided, so a
    proposal whose quote isn't verified is never bulk accepted. Stale ones are
    marked stale first. The rest are tried in one transaction, each in a
    savepoint of its own, so one that fails leaves the others accepted. Each
    review is marked ``bulk`` and records ``seed``, the spot-check sample's
    (ADR 10).
    """
    store = register.store

    def run() -> BulkResult:
        accepted: list[int] = []
        skipped: dict[int, str] = {}
        already: list[int] = []
        with store.transaction():
            ready: list[int] = []
            for proposal_id in proposal_ids:
                proposal = store.get_proposal(proposal_id)
                if proposal is None:
                    skipped[proposal_id] = f"there is no proposal {proposal_id}"
                    continue
                verdict, why = judge(store, proposal)
                if proposal.status == "pending" and verdict != "current":
                    store.set_proposal_status(proposal.id, verdict)
                    skipped[proposal_id] = f"it is {verdict}: {why}"
                    continue
                reasons = why_not_eligible(register, proposal)
                if reasons:
                    skipped[proposal_id] = "; ".join(reasons)
                    continue
                ready.append(proposal_id)
            for proposal_id in ready:
                current = store.get_proposal(proposal_id)
                if current is not None and current.status == "already":
                    already.append(proposal_id)  # an earlier accept set the same value
                    continue
                try:
                    with store.transaction():  # a savepoint
                        decision = accept_in_transaction(
                            register,
                            proposal_id,
                            reviewer=reviewer,
                            note=note,
                            bulk=True,
                            seed=seed,
                        )
                    if decision.refused is not None:
                        skipped[proposal_id] = str(decision.refused)
                    else:
                        accepted.append(proposal_id)
                except (Refused, StoreError) as error:
                    skipped[proposal_id] = str(error)
        return BulkResult(accepted, skipped, already)

    return retry_busy(run)


def _pending(register: Register, proposal_id: int) -> Proposal:
    proposal = register.store.get_proposal(proposal_id)
    if proposal is None:
        raise Refused.one("proposal.not_found", f"there is no proposal {proposal_id}")
    if proposal.status != "pending":
        raise Refused.one(
            "proposal.not_pending",
            f"proposal {proposal_id} is {proposal.status}, so it can't be decided again",
            proposal.rid,
        )
    return proposal


def _claims(
    proposal: Proposal, values: dict[str, JSON], *, edited: bool = False
) -> list[ClaimEvidence]:
    """A claim for each value that came with evidence, carrying its quote-check result.

    When a person edited the value before accepting, the quote was checked for
    the proposed value, not the one written, so the claim's quote check is
    marked ``"edited": true``.
    """
    evidence = proposal.evidence or {}
    check = proposal.quote_check or {}
    if proposal.kind == "retire":
        # Evidence for retiring the record as a whole: a claim on no field.
        if not evidence:
            return []
        return [
            ClaimEvidence(
                field=None,
                value=None,
                url=evidence["url"],
                quote=evidence["quote"],
                title=evidence.get("title"),
                quote_check=check or None,
                confidence=proposal.confidence,
            )
        ]
    if proposal.kind == "set":
        by_field = {proposal.field: evidence} if evidence else {}
        checks = {proposal.field: check}
    else:
        by_field = dict(evidence)
        checks = dict(check.get("fields") or {})
    return [
        ClaimEvidence(
            field=name,
            value=values.get(name),
            url=item["url"],
            quote=item["quote"],
            title=item.get("title"),
            quote_check={**checks[name], "edited": True}
            if edited and checks.get(name)
            else checks.get(name),
            confidence=proposal.confidence,
        )
        for name, item in by_field.items()
        if name is not None and name in values
    ]
