"""Bulk accept and spot-checks: clearing safe changes quickly (ADR 5).

A pending proposal is eligible for bulk accept only on signals the engine
checks itself: its quote is ``verified`` (every quote, for a create), its value
is still valid, no other pending proposal competes for the same field, and it
isn't stale. Only a set qualifies: a person decides each create, retire and
unretire, and each undo (ADR 10, ADR 15). The proposer's confidence is shown to
the reviewer but never decides anything (ADR 5, D24).

A random sample of the eligible proposals, ``review.spot_check_rate`` of them
(10% by default, rounded up), is held back for a person to look at one by one,
and their decisions are recorded as spot-checks. The sample comes from a seed,
so the same seed and the same queue give the same sample.

Bulk accept runs in one transaction and tries each proposal in a savepoint of
its own, so one that fails on the way leaves the others accepted.

This module only reads, so any surface may show the plan. Accepting is a
person's decision: ``bulk_accept`` lives in watchbook.core.decide, beside accept.
"""

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from watchbook.core.register import Register
from watchbook.core.staleness import judge
from watchbook.core.validate import errors, validate_record
from watchbook.core.values import has_value, same_value, without_empty
from watchbook.evidence.match import date_in_passage, value_in_passage
from watchbook.store import Proposal

Reason = str


@dataclass(frozen=True)
class Plan:
    """What bulk accept would do with the pending queue.

    ``eligible`` would be accepted; ``spot_checks`` are eligible but held back
    for a person; ``ineligible`` maps every other pending proposal to why it
    needs a person.
    """

    eligible: list[int]
    spot_checks: list[int]
    ineligible: dict[int, list[Reason]]
    seed: int


def why_not_eligible(register: Register, proposal: Proposal) -> list[Reason]:
    """Why a pending proposal can't be bulk accepted; empty when it can."""
    reasons: list[Reason] = []
    if proposal.status != "pending":
        return [f"it is {proposal.status}"]
    if proposal.origin == "undo":
        # Its quote check, if any, is a copy from an earlier claim (ADR 10).
        reasons.append("an undo is reviewed on its own")
    # A person decides each create, retire and unretire (ADR 15, revisiting ADR 10).
    if proposal.kind == "create":
        # Fields given without a quote would go in unread, and nothing checks yet
        # whether the record is already in the register under another ID.
        reasons.append("a new record is decided one by one")
    elif proposal.kind == "retire":
        reasons.append("a retire has no value to look for in its quote, so a person decides")
    elif proposal.kind == "unretire":
        reasons.append("bringing back a retired record is decided one by one")
    check = proposal.quote_check or {}
    result = check.get("result")
    if result == "pending":
        reasons.append("its quote check hasn't finished; run `watchbook evidence recheck`")
    elif result in ("not_found", "fetch_failed"):
        reasons.append("its quote isn't verified")
    elif result != "verified":
        reasons.append("it has no quote to verify, so a person decides")
    elif not _exact(check):
        reasons.append("its quote matched only when case and punctuation are ignored")
    else:
        reasons += _values_missing_from_quotes(register, proposal, check)
    verdict, why = judge(register.store, proposal)
    if verdict != "current":
        reasons.append(why)
    elif not _still_valid(register, proposal):
        if proposal.kind == "unretire":
            reasons.append("a live record has taken one of its unique values since")
        else:
            reasons.append("its value no longer passes the schema")
    if conflicts(register, proposal):
        reasons.append("another pending proposal competes for the same field")
    return reasons


def _exact(check: Mapping[str, Any]) -> bool:
    """Whether every quote matched exactly (each field's, for a create)."""
    fields = check.get("fields")
    if fields:
        return all(result.get("exact", True) for result in fields.values())
    return check.get("exact", True)


def _values_missing_from_quotes(
    register: Register, proposal: Proposal, check: Mapping[str, Any]
) -> list[Reason]:
    """Why a verified quote doesn't vouch for a short, closed value it should mention (ADR 10).

    An enum or multienum value, a date, or a link must appear in the passage
    the quote matched: the vocabulary value, the date in ISO or a common
    written form, or the linked record's ID or name. Text, long text, URL and
    bool fields, and cleared values, aren't checked.
    """
    if proposal.kind == "set":
        assert proposal.field is not None
        quoted = [(proposal.field, proposal.value, check.get("matched_passage"))]
    elif proposal.kind == "create":
        fields = dict(proposal.fields or {})
        results: Mapping[str, Any] = check.get("fields") or {}
        quoted = [(name, fields.get(name), r.get("matched_passage")) for name, r in results.items()]
    else:
        return []
    reasons: list[Reason] = []
    for name, value, passage in quoted:
        if _appears(register, proposal.table, name, value, passage or "") is False:
            reasons.append(f"its quote doesn't mention the value it gives {name}")
    return reasons


def _appears(register: Register, table: str, name: str, value: Any, passage: str) -> bool | None:
    """Whether ``value`` appears in ``passage``; None for a field this check doesn't cover."""
    spec = register.schema.tables[table].fields.get(name)
    if spec is None or not has_value(value):
        return None
    items: list[Any] = value if isinstance(value, list) else [value]
    match spec.type:
        case "enum" | "multienum":
            return all(value_in_passage([str(item)], passage) for item in items)
        case "date":
            return all(date_in_passage(str(item), passage) for item in items)
        case "link" | "multilink":
            return all(value_in_passage(_link_forms(register, item), passage) for item in items)
        case _:
            return None


def _link_forms(register: Register, rid: object) -> list[str]:
    """How a passage may name a linked record: its ID, or its name."""
    forms = [str(rid)]
    record = register.store.get(str(rid))
    if record is not None:
        name = record.data.get(register.schema.tables[record.table].name_field)
        if isinstance(name, str):
            forms.append(name)
    return forms


def conflicts(register: Register, proposal: Proposal) -> list[int]:
    """Other pending proposals competing with this one: the same field with another value,
    or another create of the same ID."""
    store = register.store
    if proposal.kind == "set":
        others = store.list_proposals(status="pending", rid=proposal.rid, field=proposal.field)
        return [
            p.id for p in others if p.id != proposal.id and not same_value(p.value, proposal.value)
        ]
    if proposal.kind == "create":
        others = store.list_proposals(status="pending", rid=proposal.rid)
        return [p.id for p in others if p.id != proposal.id and p.kind == "create"]
    return []


def _still_valid(register: Register, proposal: Proposal) -> bool:
    store = register.store
    assert proposal.rid is not None
    if proposal.kind == "retire":
        return True
    if proposal.kind == "unretire":
        # Only a unique value taken since refuses an unretire (ADR 15).
        record = store.get(proposal.rid)
        assert record is not None
        found = validate_record(register.schema, record.table, record.rid, record.data, store)
        return not [v for v in errors(found) if v.code == "record.unique"]
    if proposal.kind == "create":
        data = without_empty(dict(proposal.fields or {}))
        return not errors(
            validate_record(register.schema, proposal.table, proposal.rid, data, store)
        )
    record = store.get(proposal.rid)
    assert record is not None and proposal.field is not None
    data = without_empty({**record.data, proposal.field: proposal.value})
    found = errors(validate_record(register.schema, record.table, record.rid, data, store))
    return not [v for v in found if v.field == proposal.field]


def plan(
    register: Register,
    proposals: Sequence[Proposal] | None = None,
    *,
    rate: float | None = None,
    seed: int | None = None,
) -> Plan:
    """Sort pending proposals into eligible, held back for spot-checks, and ineligible.

    ``rate`` defaults to the project's ``review.spot_check_rate``. Without a
    ``seed`` one is chosen at random and returned, so the sample can be
    reproduced.
    """
    if proposals is None:
        proposals = register.store.list_proposals(status="pending")
    if rate is None:
        rate = register.project.config.review.spot_check_rate
    if seed is None:
        seed = random.SystemRandom().randrange(1, 1_000_000)
    eligible: list[int] = []
    ineligible: dict[int, list[Reason]] = {}
    for proposal in proposals:
        reasons = why_not_eligible(register, proposal)
        if reasons:
            ineligible[proposal.id] = reasons
        else:
            eligible.append(proposal.id)
    held = math.ceil(rate * len(eligible))
    spot_checks = sorted(random.Random(seed).sample(sorted(eligible), held))
    return Plan(
        eligible=[pid for pid in eligible if pid not in spot_checks],
        spot_checks=spot_checks,
        ineligible=ineligible,
        seed=seed,
    )


@dataclass(frozen=True)
class SpotCheckReport:
    """How often people agreed with what bulk accept would have done, on the spot-checks."""

    checked: int
    agreed: int
    edited: int
    rejected: int
    disagreements: list[int] = field(default_factory=list[int])

    @property
    def agreement(self) -> float | None:
        return None if self.checked == 0 else self.agreed / self.checked


def spot_check_report(register: Register) -> SpotCheckReport:
    """Agreement on spot-checks: a spot-checked proposal accepted as it was is agreement.

    An edit or a rejection is a disagreement, listed by proposal ID: bulk accept
    would have taken those as they were.
    """
    reviews = [r for r in register.store.list_reviews() if r.spot_check]
    agreed = sum(1 for r in reviews if r.decision == "accept")
    edited = sum(1 for r in reviews if r.decision == "edit")
    rejected = sum(1 for r in reviews if r.decision == "reject")
    disagreements = [r.proposal_id for r in reviews if r.decision != "accept"]
    return SpotCheckReport(len(reviews), agreed, edited, rejected, disagreements)
