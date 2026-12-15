"""Triaging the inbox: proposing a record from a candidate, or dismissing it, in core and CLI."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from watchbook.cli import app
from watchbook.core import Refused, dismiss_candidate, propose_from_candidate
from watchbook.core.register import Register
from watchbook.evidence.recorded import RECORDED_PAGES, recorded_transport
from watchbook.store import Candidate, StoreBusy

runner = CliRunner()

ISC = "https://spdx.org/licenses/ISC.html"
FIELDS = {"name": "ISC License", "spdx_id": "ISC", "permissive": True}
QUOTES = {"name": "Full name ISC License", "spdx_id": "Short identifier ISC"}


@pytest.fixture
def isc(register: Register, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ISC licence's page, recorded, for the register and for commands run in the test."""
    (tmp_path / "isc.html").write_text("<p>Full name ISC License. Short identifier ISC.</p>")
    entry = {"url": ISC, "file": "isc.html", "status": 200, "content_type": "text/html"}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([entry]))
    register.transport = recorded_transport(manifest)
    monkeypatch.setenv(RECORDED_PAGES, str(manifest))


def found(register: Register, title: str = "ISC License", source: str = "fake") -> Candidate:
    return register.store.add_candidate(
        source=source,
        query="permissive licences",
        title=title,
        external_ids={"url": ISC, "spdx": "ISC"},
        snippet="A permissive licence.",
    )


def codes(refused: pytest.ExceptionInfo[Refused]) -> list[str]:
    return [problem.code for problem in refused.value.problems]


# Proposing from a candidate


def test_a_candidate_becomes_a_create_citing_its_link(register: Register, isc: None) -> None:
    candidate = found(register)

    made = propose_from_candidate(
        register, candidate.id, table="licences", fields=FIELDS, quotes=QUOTES, by="agent"
    )

    proposal = made.proposal
    assert (proposal.kind, proposal.table, proposal.status) == ("create", "licences", "pending")
    assert dict(proposal.fields or {}) == FIELDS
    assert proposal.evidence == {
        name: {"url": ISC, "quote": quote, "title": "ISC License"} for name, quote in QUOTES.items()
    }
    assert (proposal.quote_check or {})["result"] == "verified"
    assert proposal.proposer_meta["candidate"] == candidate.id
    assert (made.candidate.status, made.candidate.proposal_id) == ("proposed", proposal.id)
    assert made.candidate.triaged_by == "agent" and made.candidate.triaged_at is not None
    assert register.store.get_candidate(candidate.id) == made.candidate


def test_a_refused_proposal_leaves_the_candidate_new(register: Register) -> None:
    candidate = found(register)

    with pytest.raises(Refused) as refused:
        propose_from_candidate(register, candidate.id, table="licences", fields=FIELDS, by="agent")

    assert codes(refused) == ["evidence.missing", "evidence.missing"]
    assert register.store.get_candidate(candidate.id) == candidate
    assert register.store.list_proposals() == []


def test_a_candidate_triaged_during_the_quote_check_gets_no_proposal(register: Register) -> None:
    """The page is fetched before the store is locked, so another triage can land meanwhile."""
    candidate = found(register)
    recorded = register.transport
    assert recorded is not None

    def serve(request: httpx.Request) -> httpx.Response:
        if register.store.get_candidate(candidate.id) == candidate:
            register.store.set_candidate_status(candidate.id, "dismissed", actor="r", reason="no")
        return recorded.handle_request(request)

    racing = replace(register, transport=httpx.MockTransport(serve))
    with pytest.raises(Refused) as refused:
        propose_from_candidate(
            racing, candidate.id, table="licences", fields=FIELDS, quotes=QUOTES, by="agent"
        )

    assert codes(refused) == ["candidate.triaged"]
    assert register.store.list_proposals() == []
    stored = register.store.get_candidate(candidate.id)
    assert stored is not None and stored.status == "dismissed"


def test_a_dry_run_keeps_nothing(register: Register) -> None:
    candidate = found(register)

    made = propose_from_candidate(
        register,
        candidate.id,
        table="licences",
        fields=FIELDS,
        quotes=QUOTES,
        by="agent",
        dry_run=True,
    )

    assert made.proposal.status == "pending"
    assert (made.candidate.status, made.candidate.proposal_id) == ("proposed", None)
    assert made.candidate.triaged_at is None
    assert register.store.get_candidate(candidate.id) == candidate
    assert register.store.list_proposals() == []


def test_a_candidate_without_a_url_cant_be_cited(register: Register) -> None:
    candidate = register.store.add_candidate(
        source="fake", query="q", title="No link", external_ids={"doi": "10.1000/1"}
    )

    with pytest.raises(Refused) as refused:
        propose_from_candidate(
            register, candidate.id, table="licences", fields=FIELDS, quotes=QUOTES, by="agent"
        )

    assert codes(refused) == ["evidence.missing"]
    assert "has no url" in str(refused.value)


def test_another_page_can_be_cited_instead_of_the_candidates(register: Register, isc: None) -> None:
    """A candidate found through an aggregator, citing the publisher's page instead."""
    candidate = register.store.add_candidate(
        source="news",
        query="q",
        title="ISC License, via an aggregator",
        external_ids={"url": "https://aggregator.example/story/1"},
    )

    made = propose_from_candidate(
        register,
        candidate.id,
        table="licences",
        fields=FIELDS,
        quotes=QUOTES,
        evidence_url=ISC,
        by="agent",
    )

    # The page cited, with no title: the candidate's title names its own page.
    assert made.proposal.evidence == {
        name: {"url": ISC, "quote": quote} for name, quote in QUOTES.items()
    }
    assert (made.proposal.quote_check or {})["result"] == "verified"
    assert made.candidate.status == "proposed"


def test_a_candidate_without_a_url_can_cite_another_page(register: Register, isc: None) -> None:
    candidate = register.store.add_candidate(
        source="fake", query="q", title="No link", external_ids={"doi": "10.1000/1"}
    )

    made = propose_from_candidate(
        register,
        candidate.id,
        table="licences",
        fields=FIELDS,
        quotes=QUOTES,
        evidence_url=ISC,
        by="agent",
    )

    assert {e["url"] for e in (made.proposal.evidence or {}).values()} == {ISC}


def test_an_evidence_url_that_isnt_a_web_page_is_refused(register: Register) -> None:
    candidate = found(register)

    with pytest.raises(Refused) as refused:
        propose_from_candidate(
            register,
            candidate.id,
            table="licences",
            fields=FIELDS,
            quotes=QUOTES,
            evidence_url="javascript:alert(1)",
            by="agent",
        )

    assert set(codes(refused)) == {"evidence.missing"}
    assert register.store.get_candidate(candidate.id) == candidate


def test_a_busy_store_runs_the_proposal_and_the_triage_again_together(
    register: Register, isc: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = found(register)
    real = register.store.set_candidate_status
    calls: list[int] = []

    def busy_once(*args: Any, **kwargs: Any) -> Candidate:
        calls.append(1)
        if len(calls) == 1:
            raise StoreBusy("the store is locked")  # rolls the proposal back too
        return real(*args, **kwargs)

    monkeypatch.setattr(register.store, "set_candidate_status", busy_once)

    made = propose_from_candidate(
        register, candidate.id, table="licences", fields=FIELDS, quotes=QUOTES, by="agent"
    )

    assert len(calls) == 2
    assert [p.id for p in register.store.list_proposals()] == [made.proposal.id]
    stored = register.store.get_candidate(candidate.id)
    assert stored is not None and stored.proposal_id == made.proposal.id


# Dismissing


def test_dismissing_records_who_and_why(register: Register) -> None:
    candidate = found(register)

    dismissed = dismiss_candidate(register, candidate.id, "  Not a licence.  ", by="preethi")

    assert (dismissed.status, dismissed.reason, dismissed.triaged_by) == (
        "dismissed",
        "Not a licence.",
        "preethi",
    )
    assert register.store.get_candidate(candidate.id) == dismissed


def test_dismissing_needs_a_reason(register: Register) -> None:
    candidate = found(register)

    with pytest.raises(Refused) as refused:
        dismiss_candidate(register, candidate.id, " ", by="preethi")

    assert codes(refused) == ["candidate.invalid"]
    assert register.store.get_candidate(candidate.id) == candidate


def test_a_candidate_is_triaged_once(register: Register) -> None:
    candidate = found(register)
    dismiss_candidate(register, candidate.id, "Not a licence.", by="preethi")

    with pytest.raises(Refused) as again:
        dismiss_candidate(register, candidate.id, "Twice.", by="preethi")
    with pytest.raises(Refused) as proposed:
        propose_from_candidate(
            register, candidate.id, table="licences", fields=FIELDS, quotes=QUOTES, by="agent"
        )
    with pytest.raises(Refused) as unknown:
        dismiss_candidate(register, 99, "Missing.", by="preethi")

    assert codes(again) == codes(proposed) == ["candidate.triaged"]
    assert "already dismissed" in str(again.value)
    assert codes(unknown) == ["candidate.not_found"]
    assert register.store.list_proposals() == []


# The CLI


def inbox(register: Register, *args: str) -> Any:
    return runner.invoke(app, ["inbox", *args, "--project", str(register.project.root)])


def data(result: Any) -> Any:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)["data"]


def test_inbox_lists_new_candidates_unless_told_otherwise(register: Register) -> None:
    first, other, last = found(register, "One"), found(register, "Two", "other"), found(register)
    dismiss_candidate(register, last.id, "Old.", by="preethi")

    listed = data(inbox(register, "--json"))["candidates"]
    every = data(inbox(register, "--status", "all", "--json"))["candidates"]
    by_source = data(inbox(register, "--source", "other", "--json"))["candidates"]
    text = inbox(register)

    assert [c["id"] for c in listed] == [first.id, other.id]
    assert [c["status"] for c in every] == ["new", "new", "dismissed"]
    assert [c["id"] for c in by_source] == [other.id]
    assert list(listed[0]) == [
        "id",
        "status",
        "source",
        "query",
        "title",
        "external_ids",
        "date",
        "snippet",
        "licence",
        "payload",
        "proposal_id",
        "reason",
        "found_at",
        "triaged_by",
        "triaged_at",
    ]
    assert text.stdout.splitlines() == [
        f"#{first.id} new fake: One {ISC}",
        f"#{other.id} new other: Two {ISC}",
        "2 candidates",
    ]


def test_inbox_refuses_an_unknown_status(register: Register) -> None:
    result = inbox(register, "--status", "maybe")

    assert result.exit_code == 2
    assert "'maybe' isn't one of new, proposed, dismissed, duplicate or all" in result.output


def test_inbox_propose_reports_the_proposal_and_the_candidate(
    register: Register, isc: None
) -> None:
    candidate = found(register)
    quotes = [f"--quote={name}={quote}" for name, quote in QUOTES.items()]

    made = data(
        inbox(
            register,
            "propose",
            str(candidate.id),
            "--table",
            "licences",
            "--fields",
            json.dumps(FIELDS),
            *quotes,
            "--json",
        )
    )

    [proposal] = made["proposals"]
    assert (proposal["kind"], proposal["origin"]) == ("create", "cli")
    assert proposal["quote_check"]["result"] == "verified"
    assert made["candidate"]["status"] == "proposed"
    assert made["candidate"]["proposal_id"] == proposal["id"]
    text = inbox(
        register,
        "propose",
        str(found(register).id),
        "--table",
        "licences",
        "--fields",
        json.dumps({**FIELDS, "name": "ISC", "spdx_id": "ISC-2"}),
        "--quote",
        f"name={QUOTES['name']}",
        "--quote",
        f"spdx_id={QUOTES['spdx_id']}",
    )
    assert text.stdout.splitlines()[-2:] == [
        "Proposed 1 change for review.",
        f"Candidate #{candidate.id + 1} is now proposed.",
    ]


def test_inbox_propose_dry_run_stores_nothing_and_says_so(register: Register, isc: None) -> None:
    candidate = found(register)
    args = ["propose", str(candidate.id), "--table", "licences", "--fields", json.dumps(FIELDS)]
    quotes = [f"--quote={name}={quote}" for name, quote in QUOTES.items()]

    shown = data(inbox(register, *args, *quotes, "--dry-run", "--json"))
    text = inbox(register, *args, *quotes, "--dry-run")

    assert shown["dry_run"] is True
    assert shown["proposals"][0]["id"] is None
    assert (shown["candidate"]["status"], shown["candidate"]["proposal_id"]) == ("proposed", None)
    assert text.exit_code == 0
    assert "Dry run: would propose 1 change; nothing stored." in text.stdout
    assert "is now proposed" not in text.stdout
    assert register.store.get_candidate(candidate.id) == candidate
    assert register.store.list_proposals() == []


NOTES = """tables:
  notes:
    label: Notes
    description: Notes that need no evidence.
    id_pattern: "N{n:03}"
    name_field: title
    fields:
      title:
        type: text
        required: true
        description: The note's title.
"""


def test_inbox_propose_url_without_quotes_is_refused(register: Register) -> None:
    """On a table whose fields need no evidence, a page to cite with nothing to cite it for
    would otherwise be dropped without a word."""
    schema = register.project.root / "schema" / "register.yaml"
    schema.write_text(schema.read_text().replace("tables:\n", NOTES, 1))
    candidate = found(register)
    fields = json.dumps({"title": "A note"})

    for url in ("https://publisher.example/story", "javascript:alert(1)"):
        result = inbox(
            register,
            "propose",
            str(candidate.id),
            "--table",
            "notes",
            "--fields",
            fields,
            "--url",
            url,
            "--json",
        )

        assert result.exit_code == 4, result.output
        [error] = json.loads(result.stdout)["errors"]
        assert error["code"] == "evidence.missing"
        assert "a page to cite was given, but no quotes" in error["message"]
    assert register.store.get_candidate(candidate.id) == candidate
    assert register.store.list_proposals() == []
    # Without --url, the same proposal needs no evidence and is made.
    made = data(
        inbox(
            register, "propose", str(candidate.id), "--table", "notes", "--fields", fields, "--json"
        )
    )
    assert made["proposals"][0]["evidence"] is None


def test_inbox_propose_url_cites_another_page(register: Register, isc: None) -> None:
    candidate = register.store.add_candidate(
        source="news",
        query="q",
        title="Via an aggregator",
        external_ids={"url": "https://agg.example/1"},
    )
    quotes = [f"--quote={name}={quote}" for name, quote in QUOTES.items()]

    made = data(
        inbox(
            register,
            "propose",
            str(candidate.id),
            "--table",
            "licences",
            "--fields",
            json.dumps(FIELDS),
            *quotes,
            "--url",
            ISC,
            "--json",
        )
    )

    assert {e["url"] for e in made["proposals"][0]["evidence"].values()} == {ISC}


@pytest.mark.parametrize(
    ("fields", "message"),
    [("{not json", "--fields isn't valid JSON"), ("[1]", "--fields must be a JSON object")],
    ids=["not-json", "not-an-object"],
)
def test_inbox_propose_refuses_bad_fields(register: Register, fields: str, message: str) -> None:
    candidate = found(register)

    result = inbox(
        register, "propose", str(candidate.id), "--table", "licences", "--fields", fields
    )

    assert result.exit_code == 4
    assert message in result.output


def test_inbox_dismiss_reports_the_candidate(register: Register) -> None:
    candidate = found(register)

    dismissed = data(inbox(register, "dismiss", str(candidate.id), "--reason", "Old.", "--json"))
    again = inbox(register, "dismiss", str(candidate.id), "--reason", "Old.", "--json")
    blank = inbox(register, "dismiss", str(found(register).id), "--reason", " ", "--json")

    assert dismissed["candidate"]["status"] == "dismissed"
    assert again.exit_code == 1
    assert json.loads(again.stdout)["errors"][0]["code"] == "candidate.triaged"
    assert blank.exit_code == 4
    assert json.loads(blank.stdout)["errors"][0]["code"] == "candidate.invalid"


@pytest.mark.parametrize(
    ("before", "message"),
    [
        (["--json"], "put --json and --project after the subcommand"),
        (["--status", "all"], "--status and --source filter the list"),
    ],
    ids=["json", "status"],
)
def test_inbox_options_go_after_the_subcommand(before: list[str], message: str) -> None:
    result = runner.invoke(app, ["inbox", *before, "dismiss", "1", "--reason", "Old."])

    assert result.exit_code == 2
    assert message in result.output
