"""Proposals, decisions and the single write path, on the seeded example register."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from watchbook.core.apply import apply_change
from watchbook.core.decide import accept, reject
from watchbook.core.links import Link, linking_to
from watchbook.core.proposals import (
    Draft,
    Evidence,
    draft_from_json,
    next_id,
    parse_value,
    propose,
    propose_many,
    recheck,
    shown_confidence,
)
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.store import StoreError

README = "https://raw.githubusercontent.com/django/django/6.0/README.rst"
SUMMARY = (
    "Django is a high-level Python web framework that encourages rapid development and "
    "clean, pragmatic design."
)
PARAPHRASE = "Django is a high-level web framework for Python that encourages fast development."
MISSING = "https://raw.githubusercontent.com/pallets/flask/3.1.0/NO_SUCH_FILE"
MIT = "https://spdx.org/licenses/MIT.html"


# Licences the example doesn't have yet, served as SPDX-style pages beside the recorded ones.
NEW_LICENCES = {"ISC": "ISC License", "0BSD": "BSD Zero Clause License"}


@pytest.fixture(autouse=True)
def more_licences(register: Register) -> Iterator[None]:
    recorded = register.transport
    assert recorded is not None

    def serve(request: httpx.Request) -> httpx.Response:
        for spdx, name in NEW_LICENCES.items():
            if str(request.url) == f"https://spdx.org/licenses/{spdx}.html":
                html = f"<h2>Full name</h2><p>{name}</p><h2>Short identifier</h2><p>{spdx}</p>"
                return httpx.Response(200, headers={"content-type": "text/html"}, text=html)
        return recorded.handle_request(request)

    register.transport = httpx.MockTransport(serve)
    yield


def codes(refused: pytest.ExceptionInfo[Refused]) -> list[str]:
    return [problem.code for problem in refused.value.problems]


def summary(register: Register, quote: str = SUMMARY, url: str = README, **kw: Any):
    return propose(
        register,
        Draft(
            kind="set",
            rid="F001",
            field="summary",
            value="Django: a high-level Python web framework for perfectionists.",
            evidence=Evidence(url, quote),
            confidence="high",
            reason="The README's first line says so.",
            **kw,
        ),
    )


def status(register: Register, value: str, rid: str = "F001"):
    return propose(register, Draft(kind="set", rid=rid, field="status", value=value))


# Proposing a set


def test_a_set_proposal_records_what_it_replaces_and_its_quote_check(register: Register) -> None:
    proposal = summary(register, run="r1", proposer_meta={"model": "test-model"})

    assert proposal.status == "pending"
    assert proposal.origin == "cli"
    assert proposal.table == "frameworks"
    assert proposal.record_version == 1
    assert proposal.current_value.startswith("A high-level Python web framework")
    assert proposal.evidence == {"url": README, "quote": SUMMARY}
    assert proposal.quote_check["result"] == "verified"
    assert proposal.quote_check["text_hash"].startswith("sha256:")
    assert proposal.run == "r1"
    assert dict(proposal.proposer_meta) == {"model": "test-model"}
    assert shown_confidence(proposal) == "high"


def test_a_quote_that_doesnt_verify_is_kept_with_low_confidence(register: Register) -> None:
    paraphrase = summary(register, quote=PARAPHRASE)
    dead = summary(register, url=MISSING, quote="anything at all on this page")

    assert paraphrase.quote_check["result"] == "not_found"
    assert dead.quote_check["result"] == "fetch_failed"
    assert dead.quote_check["reason"] == "the server answered 404 Not Found"
    assert paraphrase.confidence == "high"  # as the agent gave it
    assert shown_confidence(paraphrase) == shown_confidence(dead) == "low"


def test_a_field_that_isnt_checkable_needs_no_evidence(register: Register) -> None:
    proposal = status(register, "maintenance")

    assert proposal.status == "pending"
    assert proposal.quote_check == {"result": "not_required"}
    assert proposal.evidence is None


def test_a_checkable_field_needs_evidence(register: Register) -> None:
    with pytest.raises(Refused) as no_evidence:
        propose(register, Draft(kind="set", rid="F001", field="summary", value="New summary."))
    with pytest.raises(Refused) as short:
        summary(register, quote="web framework")
    with pytest.raises(Refused) as no_url:
        summary(register, url="www.example.org")

    assert codes(no_evidence) == ["evidence.missing"]
    assert "needs evidence" in str(no_evidence.value)
    assert codes(short) == ["evidence.quote_short"]
    assert codes(no_url) == ["evidence.missing"]
    assert register.store.list_proposals() == []


def test_clearing_a_checkable_field_needs_no_quote(register: Register) -> None:
    proposal = propose(register, Draft(kind="set", rid="F003", field="built_on", value=[]))

    assert proposal.value is None
    assert proposal.quote_check == {"result": "not_required"}


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("status", "abandoned", "record.vocab"),
        ("licence", "L999", "record.link"),
        ("licence", "F002", "record.link"),
        ("first_pypi_release", "17 May 2010", "record.date"),
        ("name", "Flask", "record.unique"),
        ("name", None, "record.required"),
        ("nmae", "Django", "record.unknown_field"),
        ("licence_class", "permissive", "record.derived"),
    ],
)
def test_an_invalid_value_is_refused_and_nothing_stored(
    register: Register, field: str, value: Any, code: str
) -> None:
    evidence = Evidence(README, SUMMARY)
    with pytest.raises(Refused) as refused:
        propose(
            register, Draft(kind="set", rid="F001", field=field, value=value, evidence=evidence)
        )

    assert codes(refused) == [code]
    assert refused.value.problems[0].rid == "F001"
    assert register.store.list_proposals() == []


def test_a_derived_field_cant_be_proposed(register: Register) -> None:
    with pytest.raises(Refused) as refused:
        propose(register, Draft(kind="set", rid="F001", field="licence_class", value="permissive"))

    [problem] = refused.value.problems
    assert problem.message == "licence_class is derived, so it can't be proposed"


def test_a_set_on_a_missing_or_retired_record_is_refused(register: Register) -> None:
    accept(register, propose(register, Draft(kind="retire", rid="L004")).id, reviewer="r")

    with pytest.raises(Refused) as missing:
        status(register, "active", rid="F099")
    with pytest.raises(Refused) as retired:
        propose(register, Draft(kind="set", rid="L004", field="permissive", value=False))

    assert codes(missing) == ["record.not_found"]
    assert codes(retired) == ["record.retired"]


def test_a_value_the_record_already_holds_is_already(register: Register) -> None:
    same = status(register, "active")
    with_evidence = propose(
        register,
        Draft(
            kind="set",
            rid="F002",
            field="first_pypi_release",
            value="2010-04-16",
            evidence=Evidence("https://pypi.org/pypi/flask/0.1/json", "2010-04-16T14:29:37"),
        ),
    )

    assert same.status == "already"
    assert with_evidence.status == "pending"  # confirming a seeded value records its claim


# Proposing a create


def test_a_create_gets_the_next_free_id_and_checks_each_quote(register: Register) -> None:
    proposal = propose(register, new_licence())

    assert proposal.kind == "create"
    assert proposal.rid == "L005"
    assert proposal.fields == {"name": "ISC License", "spdx_id": "ISC", "permissive": True}
    assert proposal.quote_check["result"] == "verified"
    assert set(proposal.quote_check["fields"]) == {"name", "spdx_id"}
    assert propose(register, new_licence(spdx="0BSD", name="BSD Zero Clause License")).rid == "L006"


def test_a_create_needs_evidence_for_every_checkable_value(register: Register) -> None:
    draft = Draft(
        kind="create",
        table="licences",
        fields={"name": "ISC License", "spdx_id": "ISC", "permissive": True},
    )
    with pytest.raises(Refused) as refused:
        propose(register, draft)

    assert codes(refused) == ["evidence.missing", "evidence.missing"]
    assert [p.field for p in refused.value.problems] == ["name", "spdx_id"]


def test_a_create_with_a_taken_or_malformed_id_is_refused(register: Register) -> None:
    with pytest.raises(Refused) as taken:
        propose(register, new_licence(rid="L001"))
    with pytest.raises(Refused) as malformed:
        propose(register, new_licence(rid="F100"))
    with pytest.raises(Refused) as table:
        propose(register, Draft(kind="create", table="licenses", fields={}))

    assert codes(taken) == ["record.id"]
    assert codes(malformed) == ["record.id"]
    assert codes(table) == ["schema.unknown_table"]


def test_next_id_counts_retired_records_and_every_create(register: Register) -> None:
    rejected = propose(register, new_licence())
    reject(register, rejected.id, reviewer="r")

    assert next_id(register, "licences") == "L006"
    assert next_id(register, "releases") == "R0011"


# Proposing a retire


def test_retiring_a_linked_record_is_refused_listing_each_link(register: Register) -> None:
    with pytest.raises(Refused) as refused:
        propose(register, Draft(kind="retire", rid="L003"))

    assert codes(refused) == ["record.linked"]
    assert (
        str(refused.value)
        == "L003 can't be retired while live records link to it: F006.licence, F008.licence"
    )


def test_retiring_a_retired_record_is_already(register: Register) -> None:
    accept(register, propose(register, Draft(kind="retire", rid="L004")).id, reviewer="r")

    assert propose(register, Draft(kind="retire", rid="L004")).status == "already"


def test_links_to_itself_dont_count(register: Register) -> None:
    store = register.store
    starlette = store.get("F004")
    assert starlette is not None
    # Straight through the store, as only a test may: a framework built on itself.
    store.update_record(
        "F004", {**starlette.data, "built_on": ["F004"]}, expected_version=1, actor="test"
    )

    links = linking_to(register.schema, store, "F004")

    assert links == [Link("F003", "built_on"), Link("R0006", "framework")]


# Batches


def test_propose_many_stores_all_or_nothing(register: Register) -> None:
    good = Draft(kind="set", rid="F001", field="status", value="maintenance")
    bad = Draft(kind="set", rid="F002", field="status", value="abandoned")

    with pytest.raises(Refused) as refused:
        propose_many(register, [good, bad, bad])

    assert [(p.code, p.line) for p in refused.value.problems] == [
        ("record.vocab", 2),
        ("record.vocab", 3),
    ]
    assert register.store.list_proposals() == []
    assert len(propose_many(register, [good, good])) == 2


def test_two_creates_in_a_batch_get_different_ids(register: Register) -> None:
    first, second = propose_many(
        register, [new_licence(), new_licence(spdx="0BSD", name="BSD Zero Clause License")]
    )

    assert (first.rid, second.rid) == ("L005", "L006")


def test_a_dry_run_checks_everything_and_stores_nothing(register: Register) -> None:
    drafts = [
        Draft(
            kind="set",
            rid="F001",
            field="summary",
            value="New.",
            evidence=Evidence(README, SUMMARY),
        ),
        Draft(kind="set", rid="F001", field="status", value="active"),
        new_licence(),
        new_licence(spdx="0BSD", name="BSD Zero Clause License"),
    ]

    verified, already, first, second = propose_many(register, drafts, dry_run=True)

    assert verified.status == "pending"
    assert verified.quote_check["result"] == "verified"
    assert already.status == "already"
    assert (first.rid, second.rid) == ("L005", "L006")
    assert register.store.list_proposals() == []
    assert register.store.get_page_text(verified.quote_check["text_hash"]) is None
    with pytest.raises(Refused) as refused:
        propose(register, Draft(kind="set", rid="F001", field="status", value="x"), dry_run=True)
    assert codes(refused) == ["record.vocab"]
    stored = propose(register, drafts[0])
    assert stored.quote_check["matched_passage"] == verified.quote_check["matched_passage"]


# Reading drafts from JSON


def test_draft_from_json_reads_the_reference_shape() -> None:
    draft = draft_from_json(
        {
            "kind": "set",
            "table": "frameworks",
            "rid": "F003",
            "field": "licence",
            "value": "L002",
            "evidence": {"url": "https://e.org/LICENSE", "quote": "The MIT License (MIT)"},
            "confidence": "high",
            "reason": "The LICENSE file says so.",
            "run": "licences-2026-11-17",
            "note": "",
            "proposer_meta": {"agent": "claude-code"},
        }
    )

    assert draft.evidence == Evidence("https://e.org/LICENSE", "The MIT License (MIT)")
    assert draft.confidence == "high"


def test_draft_from_json_reads_create_evidence_per_field() -> None:
    draft = draft_from_json(
        {
            "kind": "create",
            "table": "licences",
            "fields": {"name": "MIT License"},
            "evidence": {"name": {"url": MIT, "quote": "Full name MIT License"}},
        }
    )

    assert draft.evidence is None
    assert draft.evidence_by_field == {"name": Evidence(MIT, "Full name MIT License")}


def test_create_evidence_is_per_field_even_for_a_field_called_url() -> None:
    evidence = {"url": "https://e.org/about", "quote": "Our home page is at e.org/about"}
    draft = draft_from_json(
        {
            "kind": "create",
            "table": "sites",
            "fields": {"url": "https://e.org"},
            "evidence": {"url": evidence},
        }
    )

    assert draft.evidence_by_field == {"url": Evidence(evidence["url"], evidence["quote"])}


def test_a_create_given_one_url_and_quote_is_told_to_name_its_fields() -> None:
    with pytest.raises(Refused) as refused:
        draft_from_json(
            {"kind": "create", "evidence": {"url": "https://e.org", "quote": "Some words here"}}
        )

    assert refused.value.code == "proposal.invalid"
    assert "evidence for url must be an object with url and quote" in str(refused.value)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "a proposal is a JSON object"),
        ({"kind": "delete"}, "kind must be one of set, create, retire"),
        ({"kind": "set", "vaule": 1}, "unknown key 'vaule'; did you mean 'value'?"),
        ({"kind": "set", "confidence": "certain"}, "confidence must be one of"),
        ({"kind": "set", "evidence": "a url"}, "evidence must be an object"),
        ({"kind": "set", "evidence": {"url": "u", "page": 1}}, "unknown key 'page'"),
        ({"kind": "set", "rid": 7}, "rid must be text"),
        ({"kind": "set", "evidence": {"url": 7, "quote": "q"}}, "has a url that isn't text"),
        ({"kind": "create", "evidence": "a url"}, "a create's evidence must be an object"),
    ],
)
def test_draft_from_json_refuses_a_malformed_proposal(data: Any, message: str) -> None:
    with pytest.raises(Refused) as refused:
        draft_from_json(data)

    assert refused.value.code == "proposal.invalid"
    assert message in str(refused.value)


def test_parse_value_gives_each_field_its_stored_shape(register: Register) -> None:
    assert parse_value(register, "licences", "permissive", "true") is True
    assert parse_value(register, "licences", "permissive", "No") is False
    assert parse_value(register, "frameworks", "tags", "api, async") == ["api", "async"]
    assert parse_value(register, "frameworks", "tags", '["api"]') == ["api"]
    assert parse_value(register, "frameworks", "summary", "6.0") == "6.0"
    assert parse_value(register, "frameworks", "summary", "") is None


# Accepting and rejecting


def test_accepting_writes_the_value_logs_it_and_keeps_the_claim(register: Register) -> None:
    proposal = summary(register)

    decision = accept(register, proposal.id, reviewer="preethi", note="Checked the README")

    store = register.store
    record = store.get("F001")
    assert record is not None
    assert record.data["summary"] == proposal.value
    assert decision.proposal.status == "accepted"
    assert decision.review is not None
    assert (decision.review.decision, decision.review.reviewer) == ("accept", "preethi")
    [event] = store.list_events(rid="F001")
    assert (event.op, event.field, event.actor, event.proposal_id) == (
        "set",
        "summary",
        "preethi",
        proposal.id,
    )
    [claim] = store.list_claims(rid="F001")
    assert (claim.field, claim.value, claim.quote) == ("summary", proposal.value, SUMMARY)
    assert claim.quote_check == proposal.quote_check
    source = store.get_source(claim.source_id)
    assert source is not None and source.url == README


def test_edit_then_accept_writes_the_edited_value(register: Register) -> None:
    proposal = summary(register)

    decision = accept(register, proposal.id, reviewer="r", value="Django, edited by a person.")

    record = register.store.get("F001")
    assert record is not None and record.data["summary"] == "Django, edited by a person."
    assert decision.review is not None
    assert (decision.review.decision, decision.review.final_value) == (
        "edit",
        "Django, edited by a person.",
    )
    assert register.store.list_claims(rid="F001")[0].value == "Django, edited by a person."


def test_an_edit_is_validated(register: Register) -> None:
    proposal = status(register, "maintenance")

    with pytest.raises(Refused) as refused:
        accept(register, proposal.id, reviewer="r", value="abandoned")

    assert codes(refused) == ["record.vocab"]
    assert register.store.get_proposal(proposal.id).status == "pending"  # pyright: ignore[reportOptionalMemberAccess]


def test_rejecting_keeps_the_note_and_changes_nothing(register: Register) -> None:
    proposal = status(register, "archived")

    decision = reject(register, proposal.id, reviewer="r", note="Still has commits this month")

    assert decision.proposal.status == "rejected"
    assert decision.review is not None and decision.review.note == "Still has commits this month"
    assert register.store.get("F001").data["status"] == "active"  # pyright: ignore[reportOptionalMemberAccess]
    assert register.store.list_events(rid="F001") == []


def test_accepting_a_create_and_a_retire(register: Register) -> None:
    created = accept(register, propose(register, new_licence()).id, reviewer="r")
    retired = accept(register, propose(register, Draft(kind="retire", rid="L004")).id, reviewer="r")

    assert created.record is not None and created.record.rid == "L005"
    assert [c.field for c in register.store.list_claims(rid="L005")] == ["name", "spdx_id"]
    assert retired.record is not None and retired.record.retired_at is not None


def test_a_decided_or_unknown_proposal_cant_be_decided(register: Register) -> None:
    proposal = status(register, "maintenance")
    reject(register, proposal.id, reviewer="r")

    with pytest.raises(Refused) as again:
        accept(register, proposal.id, reviewer="r")
    with pytest.raises(Refused) as unknown:
        reject(register, 99, reviewer="r")
    with pytest.raises(Refused) as already:
        accept(register, status(register, "active").id, reviewer="r")

    assert codes(again) == ["proposal.not_pending"]
    assert codes(unknown) == ["proposal.not_found"]
    assert codes(already) == ["proposal.not_pending"]


# Staleness and superseding


def test_a_proposal_made_against_an_old_value_goes_stale(register: Register) -> None:
    old = status(register, "maintenance")
    set_directly(register, "F001", status="archived")

    with pytest.raises(Refused) as refused:
        accept(register, old.id, reviewer="r")

    assert codes(refused) == ["proposal.stale"]
    assert str(refused.value) == (
        f"proposal {old.id} is stale: F001.status has changed since this was proposed: "
        "it was 'active' and is now 'archived'"
    )
    assert register.store.get_proposal(old.id).status == "stale"  # pyright: ignore[reportOptionalMemberAccess]
    assert register.store.get("F001").data["status"] == "archived"  # pyright: ignore[reportOptionalMemberAccess]


def set_directly(register: Register, rid: str, **values: Any) -> None:
    """Change a record as a test, through the write path, with no proposal."""
    record = register.store.get(rid)
    assert record is not None
    apply_change(register, kind="set", table=record.table, rid=rid, values=values, actor="test")


def test_staleness_is_per_field(register: Register) -> None:
    on_status = status(register, "maintenance")
    accept(
        register,
        propose(register, Draft(kind="set", rid="F001", field="tags", value=["api"])).id,
        reviewer="r",
    )

    decision = accept(register, on_status.id, reviewer="r")

    record = register.store.get("F001")
    assert record is not None
    assert decision.proposal.status == "accepted"
    assert (record.data["status"], record.data["tags"], record.version) == (
        "maintenance",
        ["api"],
        3,
    )


def test_a_field_changed_back_leaves_a_proposal_current(register: Register) -> None:
    waiting = status(register, "archived")
    set_directly(register, "F001", status="maintenance")
    set_directly(register, "F001", status="active")

    assert accept(register, waiting.id, reviewer="r").proposal.status == "accepted"


def test_a_field_that_came_to_hold_the_value_is_already(register: Register) -> None:
    waiting = status(register, "archived")
    set_directly(register, "F001", status="archived")

    with pytest.raises(Refused) as refused:
        accept(register, waiting.id, reviewer="r")

    assert codes(refused) == ["proposal.not_pending"]
    assert register.store.get_proposal(waiting.id).status == "already"  # pyright: ignore[reportOptionalMemberAccess]


def test_a_stale_retire_or_create(register: Register) -> None:
    retire = propose(register, Draft(kind="retire", rid="L004"))
    set_directly(register, "L004", permissive=True)
    create = propose(register, new_licence())
    apply_change(
        register,
        kind="create",
        table="licences",
        rid="L005",
        values={"name": "Other", "spdx_id": "Other", "permissive": True},
        actor="test",
    )

    with pytest.raises(Refused) as stale_retire:
        accept(register, retire.id, reviewer="r")
    with pytest.raises(Refused) as stale_create:
        accept(register, create.id, reviewer="r")

    assert codes(stale_retire) == codes(stale_create) == ["proposal.stale"]
    assert "the ID L005 has been taken" in str(stale_create.value)


def test_accepting_one_of_two_competing_proposals_supersedes_the_other(register: Register) -> None:
    first = status(register, "maintenance")
    second = status(register, "archived")
    elsewhere = status(register, "archived", rid="F002")

    decision = accept(register, second.id, reviewer="r")

    assert decision.superseded == [first.id]
    assert register.store.get_proposal(first.id).status == "superseded"  # pyright: ignore[reportOptionalMemberAccess]
    assert register.store.get_proposal(elsewhere.id).status == "pending"  # pyright: ignore[reportOptionalMemberAccess]


def test_a_second_retire_of_the_same_record_is_already(register: Register) -> None:
    first = propose(register, Draft(kind="retire", rid="L004"))
    second = propose(register, Draft(kind="retire", rid="L004"))
    accept(register, first.id, reviewer="r")

    with pytest.raises(Refused) as refused:
        accept(register, second.id, reviewer="r")

    assert codes(refused) == ["proposal.not_pending"]
    assert register.store.get_proposal(second.id).status == "already"  # pyright: ignore[reportOptionalMemberAccess]


def test_a_retire_is_refused_when_a_link_appears_after_it_was_proposed(register: Register) -> None:
    retire = propose(register, Draft(kind="retire", rid="L004"))
    licence = Evidence(
        "https://raw.githubusercontent.com/falconry/falcon/4.0.0/LICENSE",
        "Apache License Version 2.0, January 2004",
    )
    accept(
        register,
        propose(
            register, Draft(kind="set", rid="F006", field="licence", value="L004", evidence=licence)
        ).id,
        reviewer="r",
    )

    with pytest.raises(Refused) as refused:
        accept(register, retire.id, reviewer="r")

    assert codes(refused) == ["record.linked"]
    assert str(refused.value) == "L004 can't be retired while live records link to it: F006.licence"


def test_retiring_a_retired_record_through_apply_change_changes_nothing(register: Register) -> None:
    accept(register, propose(register, Draft(kind="retire", rid="L004")).id, reviewer="r")
    events = register.store.list_events()

    record = apply_change(register, kind="retire", table="licences", rid="L004", actor="r")

    assert record.retired_at is not None
    assert register.store.list_events() == events


def new_licence(rid: str | None = None, spdx: str = "ISC", name: str = "ISC License") -> Draft:
    url = f"https://spdx.org/licenses/{spdx}.html"
    return Draft(
        kind="create",
        table="licences",
        rid=rid,
        fields={"name": name, "spdx_id": spdx, "permissive": True},
        evidence_by_field={
            "name": Evidence(url, f"Full name {name}"),
            "spdx_id": Evidence(url, f"Short identifier {spdx}"),
        },
    )


def test_recheck_runs_the_quote_check_again_for_pending_proposals(register: Register) -> None:
    verified = summary(register)
    dead = summary(register, url=MISSING, quote="anything at all on this page")
    no_evidence = status(register, "maintenance")
    decided = summary(register)
    reject(register, decided.id, reviewer="r")
    # The missing page comes back, with the quote on it.
    recorded = register.transport
    assert recorded is not None

    def serve(request: httpx.Request) -> httpx.Response:
        if str(request.url) == MISSING:
            return httpx.Response(200, text="Now there is anything at all on this page.")
        return recorded.handle_request(request)

    register.transport = httpx.MockTransport(serve)

    done = recheck(register)

    assert [(r.proposal.id, r.before, r.after) for r in done] == [
        (verified.id, "verified", "verified"),
        (dead.id, "fetch_failed", "verified"),
    ]
    assert register.store.get_proposal(dead.id).quote_check["result"] == "verified"  # pyright: ignore[reportOptionalMemberAccess]
    assert shown_confidence(register.store.get_proposal(dead.id)) == "high"  # pyright: ignore[reportArgumentType]
    assert register.store.get_proposal(no_evidence.id).quote_check == {"result": "not_required"}  # pyright: ignore[reportOptionalMemberAccess]
    assert recheck(register, [dead.id])[0].proposal.id == dead.id


def test_accepting_evidence_for_a_seeded_value_adds_a_claim_and_no_event(
    register: Register,
) -> None:
    quote = "2010-04-16T14:29:37"
    confirm = propose(
        register,
        Draft(
            kind="set",
            rid="F002",
            field="first_pypi_release",
            value="2010-04-16",
            evidence=Evidence("https://pypi.org/pypi/flask/0.1/json", quote),
        ),
    )

    accept(register, confirm.id, reviewer="r")

    record = register.store.get("F002")
    assert record is not None and record.version == 1
    assert register.store.list_events(rid="F002") == []
    assert [(c.field, c.quote) for c in register.store.list_claims(rid="F002")] == [
        ("first_pypi_release", quote)
    ]


def test_an_automatic_id_skips_one_named_later_in_the_same_batch(register: Register) -> None:
    auto, named = propose_many(
        register,
        [new_licence(), new_licence(rid="L005", spdx="0BSD", name="BSD Zero Clause License")],
    )

    assert (auto.rid, named.rid) == ("L006", "L005")


def test_a_batch_that_fails_to_store_leaves_no_page_text(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_: object) -> None:
        raise StoreError("made to fail for the test")

    monkeypatch.setattr(register.store, "add_proposal", refuse)

    with pytest.raises(StoreError):
        summary(register)

    assert register.store.dump().page_texts == ()
    monkeypatch.undo()
    stored = summary(register)
    assert register.store.get_page_text(stored.quote_check["text_hash"]) is not None
