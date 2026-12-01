"""Bulk accept and spot-checks (WB-10), history and undo (WB-11), on the seeded example."""

import pytest

from watchbook.core.apply import apply_change
from watchbook.core.decide import accept, bulk_accept, reject
from watchbook.core.history import history
from watchbook.core.policy import conflicts, plan, spot_check_report, why_not_eligible
from watchbook.core.proposals import Draft, Evidence, propose
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.core.undo import propose_undo
from watchbook.store import Proposal

PYPI = "https://pypi.org/pypi/{name}/{version}/json"
# (record, PyPI name, first version, the upload time quoted, the date it gives)
FIRST_RELEASES = [
    ("F001", "django", "1.2", "2010-05-17T20:04:28", "2010-05-17"),
    ("F002", "flask", "0.1", "2010-04-16T14:29:37", "2010-04-16"),
    ("F003", "fastapi", "0.1.0", "2018-12-08T08:14:13", "2018-12-08"),
    ("F004", "starlette", "0.1.0", "2018-06-25T13:13:07", "2018-06-25"),
    ("F005", "litestar", "1.0.0a0", "2023-04-01T10:24:34", "2023-04-01"),
    ("F006", "falcon", "0.0.1", "2013-01-22T22:50:01", "2013-01-22"),
    ("F007", "bottle", "0.4.3", "2009-07-07T02:55:02", "2009-07-07"),
    ("F008", "tornado", "0.2", "2010-05-18T11:03:55", "2010-05-18"),
]


def first_release(register: Register, index: int, quote: str | None = None) -> Proposal:
    """A verified proposal confirming a framework's first PyPI release date."""
    rid, name, version, upload, day = FIRST_RELEASES[index]
    evidence = Evidence(PYPI.format(name=name, version=version), quote or upload)
    return propose(
        register,
        Draft(kind="set", rid=rid, field="first_pypi_release", value=day, evidence=evidence),
    )


def status_of(register: Register, proposal: Proposal) -> str:
    found = register.store.get_proposal(proposal.id)
    assert found is not None
    return found.status


# Eligibility


def test_only_verified_current_unconflicted_proposals_are_eligible(register: Register) -> None:
    verified = first_release(register, 0)
    unverified = first_release(register, 1, quote="2010-04-16T00:00:00 was the day")
    no_quote = propose(register, Draft(kind="set", rid="F003", field="status", value="archived"))
    first = first_release(register, 3)
    rival = propose(
        register,
        Draft(
            kind="set",
            rid="F004",
            field="first_pypi_release",
            value="2018-06-26",
            evidence=Evidence(
                PYPI.format(name="starlette", version="0.1.0"), "2018-06-25T13:13:07"
            ),
        ),
    )

    assert why_not_eligible(register, verified) == []
    assert why_not_eligible(register, unverified) == ["its quote isn't verified"]
    assert why_not_eligible(register, no_quote) == [
        "it has no quote to verify, so a person decides"
    ]
    assert conflicts(register, first) == [rival.id]
    assert why_not_eligible(register, first) == [
        "another pending proposal competes for the same field"
    ]


def test_a_stale_proposal_isnt_eligible(register: Register) -> None:
    proposal = first_release(register, 0)
    apply_change(
        register,
        kind="set",
        table="frameworks",
        rid="F001",
        values={"first_pypi_release": "2005-07-21"},
        actor="test",
    )

    assert why_not_eligible(register, proposal)[0].startswith("F001.first_pypi_release has changed")


def test_confidence_never_decides_eligibility(register: Register) -> None:
    rid, name, version, upload, day = FIRST_RELEASES[0]
    low = propose(
        register,
        Draft(
            kind="set",
            rid=rid,
            field="first_pypi_release",
            value=day,
            evidence=Evidence(PYPI.format(name=name, version=version), upload),
            confidence="low",
        ),
    )

    assert why_not_eligible(register, low) == []


# The plan and its spot-check sample


def test_the_spot_check_sample_is_reproducible_from_a_seed(register: Register) -> None:
    for index in range(len(FIRST_RELEASES)):
        first_release(register, index)

    one = plan(register, rate=0.25, seed=7)
    again = plan(register, rate=0.25, seed=7)
    other_seeds = {tuple(plan(register, rate=0.25, seed=seed).spot_checks) for seed in range(20)}

    assert one == again
    assert len(one.spot_checks) == 2
    assert sorted(one.eligible + one.spot_checks) == list(range(1, 9))
    assert len(other_seeds) > 1


def test_the_plan_uses_the_project_rate_rounded_up_and_reports_its_seed(register: Register) -> None:
    for index in range(3):
        first_release(register, index)
    propose(register, Draft(kind="set", rid="F005", field="status", value="archived"))

    made = plan(register)

    assert len(made.spot_checks) == 1  # 10% of 3, rounded up
    assert len(made.eligible) == 2
    assert made.ineligible == {4: ["it has no quote to verify, so a person decides"]}
    assert plan(register, seed=made.seed) == made


def test_no_spot_checks_at_rate_zero_or_with_nothing_eligible(register: Register) -> None:
    assert plan(register, rate=0.1, seed=1).spot_checks == []
    first_release(register, 0)
    assert plan(register, rate=0, seed=1).spot_checks == []


# Bulk accept


def test_bulk_accept_never_touches_a_proposal_that_isnt_verified(register: Register) -> None:
    verified = first_release(register, 0)
    unverified = first_release(register, 1, quote="2010-04-16T00:00:00 was the day")
    no_quote = propose(register, Draft(kind="set", rid="F003", field="status", value="archived"))

    result = bulk_accept(register, [verified.id, unverified.id, no_quote.id], reviewer="preethi")

    assert result.accepted == [verified.id]
    assert result.skipped == {
        unverified.id: "its quote isn't verified",
        no_quote.id: "it has no quote to verify, so a person decides",
    }
    assert status_of(register, unverified) == status_of(register, no_quote) == "pending"
    assert [c.field for c in register.store.list_claims(rid="F001")] == ["first_pypi_release"]


def test_bulk_accept_reports_a_same_value_proposal_as_already_not_failed(
    register: Register,
) -> None:
    first = first_release(register, 0)
    twin = first_release(register, 0)
    assert why_not_eligible(register, first) == why_not_eligible(register, twin) == []

    result = bulk_accept(register, [first.id, twin.id], reviewer="r")

    assert (result.accepted, result.skipped, result.already) == ([first.id], {}, [twin.id])
    assert status_of(register, twin) == "already"


def test_bulk_accept_marks_stale_proposals_and_carries_on(register: Register) -> None:
    stale = first_release(register, 0)
    good = first_release(register, 1)
    apply_change(
        register,
        kind="set",
        table="frameworks",
        rid="F001",
        values={"first_pypi_release": "2005-07-21"},
        actor="test",
    )

    result = bulk_accept(register, [stale.id, good.id, 99], reviewer="r")

    assert result.accepted == [good.id]
    assert result.skipped[stale.id].startswith("it is stale")
    assert result.skipped[99] == "there is no proposal 99"
    assert status_of(register, stale) == "stale"


def test_one_failure_in_bulk_accept_leaves_the_others_accepted(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = (first_release(register, index) for index in range(3))
    from watchbook.core import decide

    real = decide.apply_change

    def failing(register: Register, **kwargs: object):
        written = real(register, **kwargs)  # pyright: ignore[reportArgumentType]
        if kwargs["rid"] == "F002":
            # Fail after the write and its claim, so only a savepoint can undo them.
            raise Refused.one("record.wrong_type", "made to fail for the test", "F002")
        return written

    monkeypatch.setattr(decide, "apply_change", failing)

    result = bulk_accept(register, [first.id, second.id, third.id], reviewer="r")

    assert result.accepted == [first.id, third.id]
    assert result.skipped == {second.id: "made to fail for the test"}
    assert status_of(register, second) == "pending"
    assert register.store.list_reviews(second.id) == []
    assert [e.rid for e in register.store.list_events(op="set")] == []  # values were unchanged
    assert {c.rid for c in register.store.list_claims()} == {"F001", "F003"}


# Spot-check agreement


def test_spot_check_agreement_can_be_reported(register: Register) -> None:
    agreed = first_release(register, 0)
    edited = first_release(register, 1)
    rejected = first_release(register, 2)
    not_a_spot_check = first_release(register, 3)
    accept(register, agreed.id, reviewer="r", spot_check=True)
    accept(register, edited.id, reviewer="r", value="2010-04-17", spot_check=True)
    reject(register, rejected.id, reviewer="r", spot_check=True)
    accept(register, not_a_spot_check.id, reviewer="r")

    report = spot_check_report(register)

    assert (report.checked, report.agreed, report.edited, report.rejected) == (3, 1, 1, 1)
    assert report.disagreements == [edited.id, rejected.id]
    assert report.agreement == pytest.approx(1 / 3)


def test_an_empty_spot_check_report(register: Register) -> None:
    assert spot_check_report(register).agreement is None


# History


def test_an_unedited_seeded_record_shows_the_seed_event(register: Register) -> None:
    [entry] = history(register, "F001")

    assert entry.op == "seed"
    assert entry.actor == "preethi"
    assert entry.as_json()["op"] == "seed"


def test_history_lists_each_change_with_its_proposal_and_claim(register: Register) -> None:
    proposal = first_release(register, 0)
    accept(register, proposal.id, reviewer="r")
    status = propose(register, Draft(kind="set", rid="F001", field="status", value="maintenance"))
    accept(register, status.id, reviewer="r")

    entries = history(register, "F001")

    assert [(e.op, e.field) for e in entries] == [
        ("seed", None),
        ("claim", "first_pypi_release"),
        ("set", "status"),
    ]
    # Confirming a seeded value changes nothing: no event, but its claim shows.
    assert entries[1].event is None
    assert entries[1].actor == "r"
    assert entries[1].proposal_id == proposal.id
    assert [c.quote for c in entries[1].claims] == ["2010-05-17T20:04:28"]
    claim_entry = entries[1].as_json()
    assert claim_entry["kind"] == "claim"
    assert "op" not in claim_entry and "before" not in claim_entry
    assert claim_entry["claim"]["quote"] == "2010-05-17T20:04:28"
    assert entries[2].as_json()["kind"] == "event"
    assert entries[2].origin == "cli"
    assert entries[2].proposal_id == status.id
    assert entries[2].claims == []


def test_history_of_a_created_record_starts_with_its_create(register: Register) -> None:
    apply_change(
        register,
        kind="create",
        table="licences",
        rid="L005",
        values={"name": "ISC License", "spdx_id": "ISC", "permissive": True},
        actor="test",
    )

    assert [e.op for e in history(register, "L005")] == ["create"]
    assert history(register, "L999") == []


# Undo


def test_accept_then_undo_then_accept_restores_the_value_and_history_shows_all_three(
    register: Register,
) -> None:
    change = propose(register, Draft(kind="set", rid="F001", field="status", value="archived"))
    accept(register, change.id, reviewer="preethi")

    undo = propose_undo(register, change.id, by="preethi")
    accept(register, undo.id, reviewer="preethi")

    record = register.store.get("F001")
    assert record is not None and record.data["status"] == "active"
    assert (undo.origin, undo.value, undo.current_value) == ("undo", "active", "archived")
    entries = history(register, "F001")
    assert [(e.op, e.event and e.event.after, e.origin) for e in entries][1:] == [
        ("set", "archived", "cli"),
        ("set", "active", "undo"),
    ]
    again = propose(register, Draft(kind="set", rid="F001", field="status", value="archived"))
    accept(register, again.id, reviewer="preethi")
    assert [e.event and e.event.after for e in history(register, "F001")][1:] == [
        "archived",
        "active",
        "archived",
    ]


def test_undo_of_an_edited_accept_reverts_the_edited_value(register: Register) -> None:
    change = propose(register, Draft(kind="set", rid="F001", field="status", value="archived"))
    accept(register, change.id, reviewer="r", value="maintenance")

    undo = propose_undo(register, change.id, by="r")

    assert (undo.current_value, undo.value) == ("maintenance", "active")


def test_undo_is_refused_when_it_cant_apply(register: Register) -> None:
    pending = propose(register, Draft(kind="set", rid="F001", field="status", value="archived"))
    moved = propose(register, Draft(kind="set", rid="F002", field="status", value="archived"))
    accept(register, moved.id, reviewer="r")
    apply_change(
        register, kind="set", table="frameworks", rid="F002", values={"status": "active"}, actor="t"
    )
    retire = propose(register, Draft(kind="retire", rid="L004"))
    accept(register, retire.id, reviewer="r")

    for proposal_id, message in [
        (pending.id, "only an accepted change can be undone"),
        (moved.id, "has changed again since"),
        (retire.id, "is a retire, which can't be undone yet"),
    ]:
        with pytest.raises(Refused) as refused:
            propose_undo(register, proposal_id, by="r")
        assert refused.value.code == "review.undo"
        assert message in str(refused.value)
    with pytest.raises(Refused) as unknown:
        propose_undo(register, 99, by="r")
    assert unknown.value.code == "proposal.not_found"


def test_undoing_an_accept_that_changed_nothing_is_already(register: Register) -> None:
    confirm = first_release(register, 0)
    accept(register, confirm.id, reviewer="r")

    undo = propose_undo(register, confirm.id, by="r")

    assert undo.status == "already"
    assert undo.current_value == undo.value


def test_an_edited_accept_marks_its_claim_edited(register: Register) -> None:
    proposal = first_release(register, 1)
    plain = first_release(register, 0)

    accept(register, proposal.id, reviewer="r", value="2010-04-17")
    accept(register, plain.id, reviewer="r")

    [edited] = register.store.list_claims(rid="F002")
    [kept] = register.store.list_claims(rid="F001")
    assert edited.quote_check["edited"] is True
    assert edited.quote_check["result"] == "verified"
    assert "edited" not in kept.quote_check
