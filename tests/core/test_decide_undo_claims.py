"""Refusals on the decision, same-value competitors, undo with evidence, and retire claims."""

import shutil
from contextlib import closing
from pathlib import Path

import pytest

from watchbook.core.apply import apply_change
from watchbook.core.decide import accept, accept_in_transaction
from watchbook.core.history import history
from watchbook.core.policy import why_not_eligible
from watchbook.core.proposals import Draft, Evidence, propose
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.core.undo import propose_undo
from watchbook.io.snapshot import restore, write_snapshot
from watchbook.schema import load_project
from watchbook.store import Proposal, open_store

README = "https://raw.githubusercontent.com/django/django/6.0/README.rst"
SUMMARY = (
    "Django is a high-level Python web framework that encourages rapid development and "
    "clean, pragmatic design."
)
NEW_SUMMARY = "Django: a high-level Python web framework for perfectionists."


def status(register: Register, value: str, rid: str = "F001") -> Proposal:
    return propose(register, Draft(kind="set", rid=rid, field="status", value=value))


def evidenced_summary(register: Register) -> Proposal:
    draft = Draft(
        kind="set",
        rid="F001",
        field="summary",
        value=NEW_SUMMARY,
        evidence=Evidence(README, SUMMARY),
    )
    return propose(register, draft)


def test_a_stale_accept_comes_back_on_the_decision_and_keeps_its_status(
    register: Register,
) -> None:
    proposal = status(register, "archived")
    apply_change(
        register,
        kind="set",
        table="frameworks",
        rid="F001",
        values={"status": "maintenance"},
        actor="t",
    )

    with register.store.transaction():
        decision = accept_in_transaction(register, proposal.id, reviewer="r")

    assert decision.refused is not None and decision.refused.code == "proposal.stale"
    assert decision.review is None
    stored = register.store.get_proposal(proposal.id)
    assert stored is not None and stored.status == "stale"


def test_accept_raises_a_stale_refusal_after_keeping_the_status(register: Register) -> None:
    proposal = status(register, "archived")
    apply_change(
        register,
        kind="set",
        table="frameworks",
        rid="F001",
        values={"status": "maintenance"},
        actor="t",
    )

    with pytest.raises(Refused) as refused:
        accept(register, proposal.id, reviewer="r")

    assert refused.value.code == "proposal.stale"
    stored = register.store.get_proposal(proposal.id)
    assert stored is not None and stored.status == "stale"


def test_a_competitor_proposing_the_same_value_becomes_already(register: Register) -> None:
    chosen = status(register, "archived")
    same = status(register, "archived")
    other = status(register, "maintenance")

    decision = accept(register, chosen.id, reviewer="r")

    assert (decision.already, decision.superseded) == ([same.id], [other.id])
    statuses = {p.id: p.status for p in register.store.list_proposals()}
    assert statuses == {chosen.id: "accepted", same.id: "already", other.id: "superseded"}


def test_undoing_an_undo_carries_the_restored_values_evidence(register: Register) -> None:
    change = evidenced_summary(register)
    accept(register, change.id, reviewer="r")
    first_undo = propose_undo(register, change.id, by="r")  # back to the seeded value
    accept(register, first_undo.id, reviewer="r")

    redo = propose_undo(register, first_undo.id, by="r")

    assert first_undo.evidence is None  # the seeded value had no claim
    assert first_undo.quote_check == {"result": "not_required"}
    assert redo.value == NEW_SUMMARY
    assert redo.evidence == {"url": README, "quote": SUMMARY}
    [claim] = register.store.list_claims(rid="F001", field="summary")
    assert redo.quote_check["result"] == "verified"
    assert redo.quote_check["restored_from_claim"] == claim.id
    assert "an undo is reviewed on its own" in why_not_eligible(register, redo)

    accept(register, redo.id, reviewer="r")

    claims = register.store.list_claims(rid="F001", field="summary")
    assert [(c.value, c.proposal_id) for c in claims] == [
        (NEW_SUMMARY, change.id),
        (NEW_SUMMARY, redo.id),
    ]


def test_an_undo_already_undone_says_by_which(register: Register) -> None:
    change = status(register, "archived")
    accept(register, change.id, reviewer="r")
    undo = propose_undo(register, change.id, by="r")
    accept(register, undo.id, reviewer="r")

    with pytest.raises(Refused) as refused:
        propose_undo(register, change.id, by="r")

    assert refused.value.code == "review.undo"
    assert str(refused.value) == f"proposal {change.id} was already undone by #{undo.id}"


def test_undo_refuses_a_retired_record(register: Register) -> None:
    change = propose(register, Draft(kind="set", rid="L004", field="permissive", value=True))
    accept(register, change.id, reviewer="r")
    apply_change(register, kind="retire", table="licences", rid="L004", actor="t")

    with pytest.raises(Refused) as refused:
        propose_undo(register, change.id, by="r")

    assert refused.value.code == "record.retired"


def test_a_retires_evidence_is_kept_as_a_claim_on_no_field(register: Register) -> None:
    retire = propose(register, Draft(kind="retire", rid="L004", evidence=Evidence(README, SUMMARY)))

    accept(register, retire.id, reviewer="r")

    [claim] = register.store.list_claims(rid="L004")
    assert (claim.field, claim.value, claim.quote, claim.proposal_id) == (
        None,
        None,
        SUMMARY,
        retire.id,
    )
    assert claim.quote_check is not None and claim.quote_check["result"] == "verified"
    [retired] = [entry for entry in history(register, "L004") if entry.op == "retire"]
    assert retired.claims == [claim]


def test_a_retire_claim_survives_a_snapshot_round_trip(register: Register, tmp_path: Path) -> None:
    retire = propose(register, Draft(kind="retire", rid="L004", evidence=Evidence(README, SUMMARY)))
    accept(register, retire.id, reviewer="r")
    folder = write_snapshot(register.project, register.store, tmp_path / "snap").folder
    example = Path(__file__).parents[2] / "examples" / "frameworks"
    copy = shutil.copytree(example, tmp_path / "other", ignore=shutil.ignore_patterns("data"))
    other = load_project(copy)

    restore(other, folder)

    with closing(open_store(other)) as restored:
        [claim] = restored.list_claims(rid="L004")
    assert (claim.field, claim.value, claim.quote) == (None, None, SUMMARY)
