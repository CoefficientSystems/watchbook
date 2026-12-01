"""A record's history: every change, who made it, the proposal behind it and its claims.

History is append-only and never rewritten (ADR 5). The store writes the events
(ADR 8): one ``create``, one ``set`` per changed field, or one ``retire``. A
seeded record nobody has edited has no events of its own; its history is the
register-wide seed event, so the timeline starts with that.

Accepting evidence for a value the record already holds changes nothing, so it
writes no event, but it does record a claim. Such a claim appears in the
timeline as an entry of its own, with op ``claim``, so the history shows who
vouched for the value and with what quote.

An undo shows as ordinary ``set`` events from a proposal with origin ``undo``.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from watchbook.core.register import Register
from watchbook.core.shapes import when
from watchbook.store import Claim, Event


@dataclass(frozen=True)
class Entry:
    """One step in a record's timeline: an event, or a claim recorded without one.

    ``event`` is None for a claim-only entry (op ``claim``), whose time and
    actor come from the claim and the review that accepted it.
    """

    at: datetime
    actor: str
    op: str
    event: Event | None = None
    origin: str | None = None
    claims: list[Claim] = field(default_factory=list[Claim])

    @property
    def field(self) -> str | None:
        if self.event is not None:
            return self.event.field
        return self.claims[0].field if self.claims else None

    @property
    def proposal_id(self) -> int | None:
        if self.event is not None:
            return self.event.proposal_id
        return self.claims[0].proposal_id if self.claims else None

    def as_json(self) -> dict[str, Any]:
        """The entry in ``history --json``'s timeline (docs/cli.md): an event or a claim.

        Each kind carries only its own keys, so a claim entry has no event
        keys standing empty.
        """
        if self.event is None:
            [claim] = self.claims
            return {
                "kind": "claim",
                "at": when(self.at),
                "actor": self.actor,
                "field": self.field,
                "proposal": self.proposal_id,
                "origin": self.origin,
                "claim": _claim_json(claim),
            }
        e = self.event
        return {
            "kind": "event",
            "id": e.id,
            "at": when(self.at),
            "actor": self.actor,
            "op": self.op,
            "field": self.field,
            "before": e.before,
            "after": e.after,
            "version": e.version,
            "proposal": self.proposal_id,
            "origin": self.origin,
            "claims": [_claim_json(c) for c in self.claims],
        }


def _claim_json(claim: Claim) -> dict[str, Any]:
    return {
        "field": claim.field,
        "value": claim.value,
        "quote": claim.quote,
        "source": claim.source_id,
        "quote_check": claim.quote_check,
    }


def history(register: Register, rid: str) -> list[Entry]:
    """``rid``'s timeline, oldest first, starting with the seed event if it was seeded.

    Returns an empty list for an ID the register has never held.
    """
    store = register.store
    events = store.list_events(rid=rid)
    seeded = store.get(rid) is not None and not any(e.op == "create" for e in events)
    if seeded:
        events = [e for e in store.list_events(op="seed") if e.rid is None] + events
    claims = store.list_claims(rid=rid)
    shown: set[int] = set()
    entries: list[Entry] = []
    for event in events:
        related = [
            c
            for c in claims
            if c.proposal_id is not None
            and c.proposal_id == event.proposal_id
            and (event.op != "set" or c.field == event.field)
        ]
        shown.update(c.id for c in related)
        origin = _origin(register, event.proposal_id)
        entries.append(Entry(event.at, event.actor, event.op, event, origin, related))
    for claim in claims:
        if claim.id in shown:
            continue
        reviews = store.list_reviews(claim.proposal_id) if claim.proposal_id else []
        actor = reviews[-1].reviewer if reviews else ""
        origin = _origin(register, claim.proposal_id)
        entries.append(Entry(claim.recorded_at, actor, "claim", None, origin, [claim]))
    return sorted(entries, key=lambda entry: entry.at)


def _origin(register: Register, proposal_id: int | None) -> str | None:
    if proposal_id is None:
        return None
    proposal = register.store.get_proposal(proposal_id)
    return proposal.origin if proposal else None
