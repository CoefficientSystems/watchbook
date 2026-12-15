"""Triaging the inbox: turning a candidate into a proposal, or dismissing it.

Both are safe for agents (ADR 5): proposing from a candidate only adds a
proposal, which a person then reviews, and dismissing changes no record. A
candidate is triaged once: either refuses one that isn't ``new``.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace

from watchbook.core.proposals import Draft, Evidence, _propose_then
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.store import Candidate, Proposal, retry_busy
from watchbook.store.interface import JSON, Confidence, Origin


@dataclass(frozen=True)
class FromCandidate:
    """A proposal made from a candidate, and the candidate as triaged."""

    proposal: Proposal
    candidate: Candidate


def propose_from_candidate(
    register: Register,
    candidate_id: int,
    *,
    table: str,
    fields: Mapping[str, JSON],
    quotes: Mapping[str, str] | None = None,
    evidence_url: str | None = None,
    by: str,
    rid: str | None = None,
    confidence: Confidence | None = None,
    reason: str = "",
    run: str | None = None,
    note: str = "",
    proposer_meta: Mapping[str, JSON] | None = None,
    origin: Origin = "cli",
    dry_run: bool = False,
) -> FromCandidate:
    """Propose a new record from a ``new`` candidate, and mark the candidate ``proposed``.

    Each field in ``quotes`` cites a page with its quote, and a checkable field
    needs one, as for any create. The page is the candidate's own ``url``, unless
    ``evidence_url`` names another: the publisher's page, say, for a candidate
    found through an aggregator or a redirect link, as research cites the
    primary source. ``proposer_meta`` gains ``candidate``, its ID. The proposal and
    the triage are stored together or not at all. Raises Refused. With
    ``dry_run``, nothing is kept, and the candidate comes back as it would be,
    with no ``proposal_id`` or ``triaged_at``.
    """
    candidate = _untriaged(register, candidate_id)
    if evidence_url is not None and not quotes:
        # Without a quote there is nothing to cite it for, and dropping it would hide that.
        message = (
            "a page to cite was given, but no quotes: give a quote for each field the page supports"
        )
        raise Refused.one("evidence.missing", message)
    evidence: dict[str, Evidence] = {}
    if quotes:
        own = candidate.external_ids.get("url")
        url = evidence_url or own
        if not isinstance(url, str) or not url:
            message = (
                f"candidate {candidate_id} has no url, so it can't be cited as evidence: "
                "give the page to cite"
            )
            raise Refused.one("evidence.missing", message)
        # The candidate's title names its own page, not another one cited instead.
        title = candidate.title if url == own else None
        evidence = {name: Evidence(url, quote, title) for name, quote in quotes.items()}
    draft = Draft(
        kind="create",
        table=table,
        rid=rid,
        fields=fields,
        evidence_by_field=evidence or None,
        confidence=confidence,
        reason=reason,
        run=run,
        note=note,
        proposer_meta={**(proposer_meta or {}), "candidate": candidate_id},
    )
    triaged: list[Candidate] = []

    def mark(made: list[Proposal]) -> None:
        _untriaged(register, candidate_id)  # again, now the store is locked
        marked = register.store.set_candidate_status(
            candidate_id, "proposed", actor=by, proposal_id=made[0].id
        )
        triaged.append(marked)

    [proposal] = _propose_then(register, [draft], origin=origin, dry_run=dry_run, then=mark)
    shown = triaged[-1]
    if dry_run:
        shown = replace(shown, proposal_id=None, triaged_at=None)
    return FromCandidate(proposal, shown)


def dismiss_candidate(register: Register, candidate_id: int, reason: str, *, by: str) -> Candidate:
    """Dismiss a ``new`` candidate, saying why. Raises Refused."""
    if not reason.strip():
        raise Refused.one("candidate.invalid", "say why the candidate is dismissed: give a reason")

    def dismiss() -> Candidate:
        with register.store.transaction():
            _untriaged(register, candidate_id)
            return register.store.set_candidate_status(
                candidate_id, "dismissed", actor=by, reason=reason.strip()
            )

    return retry_busy(dismiss)


def _untriaged(register: Register, candidate_id: int) -> Candidate:
    candidate = register.store.get_candidate(candidate_id)
    if candidate is None:
        raise Refused.one("candidate.not_found", f"no candidate has ID {candidate_id}")
    if candidate.status != "new":
        made = f" as proposal #{candidate.proposal_id}" if candidate.proposal_id else ""
        message = f"candidate {candidate_id} is already {candidate.status}{made}"
        raise Refused.one("candidate.triaged", message)
    return candidate
