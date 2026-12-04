"""Undoing a create or a retire: the round trips, and the refusals that keep them honest."""

import pytest

from watchbook.core.apply import apply_change
from watchbook.core.decide import accept
from watchbook.core.history import history
from watchbook.core.policy import why_not_eligible
from watchbook.core.proposals import Draft, Evidence, draft_from_json, propose
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.core.undo import propose_undo
from watchbook.schema import load_project
from watchbook.store import Proposal


def new_licence(spdx: str = "ISC", name: str = "ISC License") -> Draft:
    url = f"https://spdx.org/licenses/{spdx}.html"
    return Draft(
        kind="create",
        table="licences",
        fields={"name": name, "spdx_id": spdx, "permissive": True},
        evidence_by_field={
            "name": Evidence(url, f"Full name {name}"),
            "spdx_id": Evidence(url, f"Short identifier {spdx}"),
        },
    )


def accepted(register: Register, draft: Draft) -> Proposal:
    proposal = propose(register, draft)
    accept(register, proposal.id, reviewer="preethi")
    return proposal


def undone(register: Register, proposal: Proposal) -> Proposal:
    """Undo ``proposal`` and accept the undo."""
    undo = propose_undo(register, proposal.id, by="preethi")
    accept(register, undo.id, reviewer="preethi")
    return undo


def live(register: Register, table: str) -> list[str]:
    return [r.rid for r in register.store.list_records(table)]


def refusal(register: Register, proposal: Proposal) -> Refused:
    with pytest.raises(Refused) as refused:
        propose_undo(register, proposal.id, by="preethi")
    return refused.value


def link_to(register: Register, rid: str) -> None:
    """Make F001 link to ``rid`` through its licence (a checkable field, so written
    directly here rather than proposed with evidence)."""
    apply_change(
        register, kind="set", table="frameworks", rid="F001", values={"licence": rid}, actor="t"
    )


# The round trips


def test_undo_of_a_create_retires_it_and_history_shows_all_three(register: Register) -> None:
    """Accept, undo, accept takes the register back to how it was: the record is
    out of every list, though nothing is deleted and its ID stays taken. Undoing
    that undo brings it back, so its history shows all three steps."""
    before = live(register, "licences")
    create = accepted(register, new_licence())
    assert live(register, "licences") == [*before, "L005"]

    undo = undone(register, create)

    assert (undo.kind, undo.origin, undo.rid) == ("retire", "undo", "L005")
    assert undo.proposer_meta["undoes"] == create.id
    assert live(register, "licences") == before
    l005 = register.store.get("L005")
    assert l005 is not None and l005.retired_at is not None
    assert l005.data["spdx_id"] == "ISC"

    again = undone(register, undo)

    assert again.kind == "unretire"
    assert live(register, "licences") == [*before, "L005"]
    steps = [(e.op, e.origin, e.proposal_id) for e in history(register, "L005")]
    assert steps == [
        ("create", "cli", create.id),
        ("retire", "undo", undo.id),
        ("unretire", "undo", again.id),
    ]


def test_undo_of_a_retire_brings_it_back_and_history_shows_all_three(register: Register) -> None:
    l004 = register.store.get("L004")
    assert l004 is not None
    retire = accepted(register, Draft(kind="retire", rid="L004"))

    undo = undone(register, retire)

    assert (undo.kind, undo.origin, undo.proposer_meta["undoes"]) == ("unretire", "undo", retire.id)
    back = register.store.get("L004")
    assert back is not None
    assert (back.retired_at, back.data, back.version) == (None, l004.data, l004.version + 2)
    assert "L004" in live(register, "licences")
    again = accepted(register, Draft(kind="retire", rid="L004"))
    steps = [(e.op, e.origin, e.proposal_id) for e in history(register, "L004")][1:]
    assert steps == [
        ("retire", "cli", retire.id),
        ("unretire", "undo", undo.id),
        ("retire", "cli", again.id),
    ]


def test_an_undo_carries_no_evidence_and_needs_none(register: Register) -> None:
    undo = propose_undo(register, accepted(register, new_licence()).id, by="preethi")

    assert undo.evidence is None
    assert undo.quote_check == {"result": "not_required"}
    assert undo.record_version == 1


# Refused undos of a create


def test_undoing_a_create_edited_since_is_refused(register: Register) -> None:
    create = accepted(register, new_licence())
    accepted(register, Draft(kind="set", rid="L005", field="permissive", value=False))

    refused = refusal(register, create)

    assert refused.code == "review.undo"
    assert "L005 has changed since" in str(refused)
    assert "undo the later changes first, or propose retiring it" in str(refused)


def test_undoing_a_create_retired_since_is_refused(register: Register) -> None:
    create = accepted(register, new_licence())
    accepted(register, Draft(kind="retire", rid="L005"))

    refused = refusal(register, create)

    assert (refused.code, refused.problems[0].rid) == ("record.retired", "L005")


def test_undoing_a_create_twice_names_the_undo_that_did_it(register: Register) -> None:
    create = accepted(register, new_licence())
    undo = undone(register, create)

    refused = refusal(register, create)

    assert refused.code == "review.undo"
    assert f"already undone by #{undo.id}" in str(refused)


def test_undoing_a_create_that_records_link_to_is_refused(register: Register) -> None:
    create = accepted(register, new_licence())
    link_to(register, "L005")

    refused = refusal(register, create)

    assert refused.code == "record.linked"
    assert "F001.licence" in str(refused)


def test_a_link_made_after_the_undo_was_proposed_refuses_the_accept(register: Register) -> None:
    create = accepted(register, new_licence())
    undo = propose_undo(register, create.id, by="preethi")
    link_to(register, "L005")

    with pytest.raises(Refused) as refused:
        accept(register, undo.id, reviewer="preethi")

    assert refused.value.code == "record.linked"
    pending = register.store.get_proposal(undo.id)
    assert pending is not None and pending.status == "pending"
    l005 = register.store.get("L005")
    assert l005 is not None and l005.retired_at is None


# Refused undos of a retire, and stale unretires


def test_undoing_a_retire_twice_names_the_undo_that_did_it(register: Register) -> None:
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    undo = undone(register, retire)

    refused = refusal(register, retire)

    assert refused.code == "review.undo"
    assert f"already undone by #{undo.id}" in str(refused)


def test_undoing_a_retire_after_the_record_changed_while_retired_is_refused(
    register: Register,
) -> None:
    """Nothing in the engine changes a retired record, but the store allows it."""
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    l004 = register.store.get("L004")
    assert l004 is not None
    register.store.update_record(
        "L004", {**l004.data, "permissive": True}, expected_version=l004.version, actor="t"
    )

    refused = refusal(register, retire)

    assert refused.code == "review.undo"
    assert "L004 has changed since" in str(refused)
    assert "or propose retiring it" not in str(refused)


def test_a_second_unretire_is_already_done(register: Register) -> None:
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    first = propose_undo(register, retire.id, by="preethi")
    second = propose_undo(register, retire.id, by="preethi")
    accept(register, first.id, reviewer="preethi")

    with pytest.raises(Refused) as refused:
        accept(register, second.id, reviewer="preethi")

    assert refused.value.code == "proposal.not_pending"
    assert "L004 isn't retired" in str(refused.value)
    found = register.store.get_proposal(second.id)
    assert found is not None and found.status == "already"


def test_an_unretire_is_stale_once_the_record_moves_on(register: Register) -> None:
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    undo = propose_undo(register, retire.id, by="preethi")
    l004 = register.store.get("L004")
    assert l004 is not None
    register.store.update_record(
        "L004", {**l004.data, "permissive": True}, expected_version=l004.version, actor="t"
    )

    with pytest.raises(Refused) as refused:
        accept(register, undo.id, reviewer="preethi")

    assert refused.value.code == "proposal.stale"
    found = register.store.get_proposal(undo.id)
    assert found is not None and found.status == "stale"


# Accepting an unretire against the schema as it is now


def test_an_unretire_is_refused_when_a_live_record_has_taken_a_unique_value(
    register: Register,
) -> None:
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    # A retired record holds no unique value, so a new record may take its SPDX ID.
    accepted(register, new_licence(spdx="LGPL-3.0-only", name="LGPL 3.0 only"))
    undo = propose_undo(register, retire.id, by="preethi")

    assert "a live record has taken one of its unique values since" in why_not_eligible(
        register, undo
    )
    with pytest.raises(Refused) as refused:
        accept(register, undo.id, reviewer="preethi")

    assert refused.value.code == "record.unique"
    assert (refused.value.problems[0].rid, refused.value.problems[0].field) == ("L004", "spdx_id")
    found = register.store.get_proposal(undo.id)
    assert found is not None and found.status == "pending"
    l004 = register.store.get("L004")
    assert l004 is not None and l004.retired_at is not None


def test_an_unretire_reports_but_isnt_refused_for_a_schema_changed_since(
    register: Register,
) -> None:
    """A retired record can't be fixed, so a problem it already had doesn't block
    bringing it back, as one elsewhere in a record never blocks a set."""
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    undo = propose_undo(register, retire.id, by="preethi")
    schema = register.project.root / "schema" / "register.yaml"
    schema.write_text(
        schema.read_text().replace(
            "      permissive:\n        type: bool\n",
            "      osi_approved:\n        type: bool\n        required: true\n"
            "        description: Added after L004 was retired.\n"
            "      permissive:\n        type: bool\n",
        )
    )
    changed = Register(load_project(register.project.root), register.store, register.transport)

    decision = accept(changed, undo.id, reviewer="preethi")

    assert decision.record is not None and decision.record.retired_at is None
    assert [(v.code, v.rid, v.field) for v in decision.lint] == [
        ("record.required", "L004", "osi_approved")
    ]


def test_other_accepts_report_no_lint(register: Register) -> None:
    proposal = propose(register, Draft(kind="set", rid="F001", field="status", value="archived"))

    assert accept(register, proposal.id, reviewer="preethi").lint == []


# Who may propose an unretire, and bulk accept


def test_only_an_undo_proposes_an_unretire(register: Register) -> None:
    accepted(register, Draft(kind="retire", rid="L004"))

    with pytest.raises(Refused) as refused:
        draft_from_json({"kind": "unretire", "rid": "L004"})

    assert refused.value.code == "proposal.invalid"
    assert "only an undo proposes an unretire" in str(refused.value)


def test_undos_of_creates_and_retires_are_never_bulk_accepted(register: Register) -> None:
    create = accepted(register, new_licence())
    retire = accepted(register, Draft(kind="retire", rid="L004"))

    retire_back = propose_undo(register, create.id, by="preethi")
    unretire = propose_undo(register, retire.id, by="preethi")

    assert why_not_eligible(register, retire_back)[:2] == [
        "an undo is reviewed on its own",
        "a retire has no value to look for in its quote, so a person decides",
    ]
    assert why_not_eligible(register, unretire)[:2] == [
        "an undo is reviewed on its own",
        "bringing back a retired record is decided one by one",
    ]


def test_an_unretire_undone_proposes_the_retire_again(register: Register) -> None:
    retire = accepted(register, Draft(kind="retire", rid="L004"))
    undo = undone(register, retire)

    again = propose_undo(register, undo.id, by="preethi")

    assert (again.kind, again.rid, again.proposer_meta["undoes"]) == ("retire", "L004", undo.id)
