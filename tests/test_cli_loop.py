"""The agent-first CLI: read, propose and the people-only decisions, offline."""

import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from watchbook.cli import app
from watchbook.cli.output import Exit
from watchbook.core.register import Register
from watchbook.schema import load_project
from watchbook.schema.codes import CODES, REFUSED_INPUT
from watchbook.store import open_store

runner = CliRunner()

README = "https://raw.githubusercontent.com/django/django/6.0/README.rst"
SUMMARY = (
    "Django is a high-level Python web framework that encourages rapid development and "
    "clean, pragmatic design."
)


@pytest.fixture
def folder(register: Register, pages: object) -> Path:
    """The seeded example project's folder, with the recorded pages served to the CLI."""
    register.store.close()
    return register.project.root


def run(folder: Path, *args: str, input: str | None = None) -> Any:
    return runner.invoke(app, [*args, "--project", str(folder)], input=input)


def ok_json(folder: Path, *args: str, input: str | None = None) -> Any:
    result = run(folder, *args, "--json", input=input)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    return payload["data"]


def failed(folder: Path, *args: str, code: int, input: str | None = None) -> list[dict[str, Any]]:
    result = run(folder, *args, "--json", input=input)
    assert result.exit_code == code, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["data"] is None
    assert all(error["code"] in CODES for error in payload["errors"])
    return payload["errors"]


def propose_summary(folder: Path, quote: str = SUMMARY) -> dict[str, Any]:
    return ok_json(
        folder,
        "propose",
        "set",
        "F001",
        "summary",
        "Django: a high-level Python web framework.",
        "--url",
        README,
        "--quote",
        quote,
        "--confidence",
        "high",
        "--reason",
        "The README's first line.",
    )["proposals"][0]


# Reading


def test_search_filters_by_field_and_text(folder: Path) -> None:
    by_tag = ok_json(folder, "search", "frameworks", "--where", "tags=async")["records"]
    by_text = ok_json(folder, "search", "frameworks", "--text", "flask")["records"]
    both = ok_json(folder, "search", "frameworks", "-w", "licence=L001", "-w", "status=active")

    assert {r["id"] for r in by_tag} >= {"F004"}
    assert [r["id"] for r in by_text] == ["F002"]
    assert all(r["data"]["licence"] == "L001" for r in both["records"])
    people = run(folder, "search", "licences")
    assert people.exit_code == 0
    assert "L001  BSD 3-Clause" in people.stdout
    assert people.stdout.strip().endswith("4 records")


def test_search_refuses_an_unknown_table_or_field(folder: Path) -> None:
    assert (
        failed(folder, "search", "licenses", code=Exit.ERROR)[0]["code"] == "schema.unknown_table"
    )
    unknown = failed(folder, "search", "licences", "-w", "colour=red", code=Exit.DATA_INVALID)
    assert unknown[0]["code"] == "record.unknown_field"


def test_search_refuses_a_derived_field(folder: Path) -> None:
    derived = failed(
        folder, "search", "frameworks", "-w", "licence_class=permissive", code=Exit.DATA_INVALID
    )

    assert derived[0]["code"] == "record.derived"


def test_search_looks_for_a_value_that_breaks_the_schema(folder: Path) -> None:
    # Seed import and restore keep such values, and lint asks people to find them.
    vocab = ok_json(folder, "search", "frameworks", "-w", "status=Active")
    date = ok_json(folder, "search", "frameworks", "-w", "first_pypi_release=2010/07/21")

    assert (vocab["records"], date["records"]) == ([], [])


def test_get_shows_the_record_its_links_claims_and_pending_proposals(folder: Path) -> None:
    proposal = propose_summary(folder)

    data = ok_json(folder, "get", "F001")
    people = run(folder, "get", "L001")

    assert data["record"]["id"] == "F001"
    assert data["record"]["data"]["name"] == "Django"
    assert data["linked_by"] == [
        {"rid": "R0001", "field": "framework"},
        {"rid": "R0002", "field": "framework"},
    ]
    assert [p["id"] for p in data["pending"]] == [proposal["id"]]
    assert data["claims"] == []
    assert (
        'name: "BSD 3-Clause \\"New\\" or \\"Revised\\" License"  (no claim yet)' in people.stdout
    )
    assert "Linked from: F001.licence, F002.licence" in people.stdout
    assert failed(folder, "get", "F099", code=Exit.ERROR)[0]["code"] == "record.not_found"


def test_history_shows_the_seed_for_an_unedited_record(folder: Path) -> None:
    events = ok_json(folder, "history", "F001")["timeline"]

    assert [e["op"] for e in events] == ["seed"]
    assert "seeded by preethi" in run(folder, "history", "F001").stdout
    assert failed(folder, "history", "F099", code=Exit.ERROR)[0]["code"] == "record.not_found"


def test_history_help_describes_the_timeline(folder: Path) -> None:
    help_text = " ".join(runner.invoke(app, ["history", "--help"]).output.split())
    entry = ok_json(folder, "history", "F001")["timeline"][0]

    assert "data.timeline" in help_text and "events" not in help_text
    missing = [key for key in entry if key not in help_text]
    assert missing == [], f"describe these in history_command's docstring: {missing}"


# Proposing


def test_propose_set_reports_the_quote_check(folder: Path) -> None:
    proposal = propose_summary(folder)
    paraphrase = run(
        folder,
        "propose",
        "set",
        "F001",
        "summary",
        "Django: a web framework.",
        "--url",
        README,
        "--quote",
        "Django is a high-level web framework for Python that encourages fast development.",
    )

    assert proposal["status"] == "pending"
    assert proposal["quote_check"]["result"] == "verified"
    assert proposal["confidence"] == "high"
    assert paraphrase.exit_code == 0
    assert "[not_found] pending" in paraphrase.stdout
    assert "quote check: not_found: the quote isn't on the page, word for word" in paraphrase.stdout


def test_propose_set_types_the_value_for_its_field(folder: Path) -> None:
    tags = ok_json(folder, "propose", "set", "F002", "tags", "micro, api")["proposals"][0]
    flag = ok_json(folder, "propose", "set", "L004", "permissive", "true")["proposals"][0]

    assert tags["value"] == ["micro", "api"]
    assert flag["value"] is True


def test_propose_refusals_have_codes_and_exit_codes(folder: Path) -> None:
    vocab = failed(folder, "propose", "set", "F001", "status", "abandoned", code=Exit.DATA_INVALID)
    missing = failed(folder, "propose", "set", "F001", "summary", "New.", code=Exit.DATA_INVALID)
    short = failed(
        folder,
        "propose",
        "set",
        "F001",
        "summary",
        "New.",
        "--url",
        README,
        "--quote",
        "Django",
        code=Exit.DATA_INVALID,
    )
    linked = failed(folder, "propose", "retire", "L001", code=Exit.ERROR)
    no_record = failed(folder, "propose", "set", "F099", "status", "active", code=Exit.ERROR)

    assert vocab[0] == {
        "code": "record.vocab",
        "message": vocab[0]["message"],
        "rid": "F001",
        "field": "status",
    }
    assert missing[0]["code"] == "evidence.missing"
    assert short[0]["code"] == "evidence.quote_short"
    assert linked[0]["code"] == "record.linked"
    assert no_record[0]["code"] == "record.not_found"


def test_propose_create_and_retire(folder: Path) -> None:
    created = ok_json(
        folder,
        "propose",
        "create",
        "releases",
        "--set",
        "framework=F002",
        "--set",
        "version=3.1.0",
        "--set",
        "date=2024-11-13",
        "--evidence",
        "date=https://pypi.org/pypi/flask/3.1.0/json 2024-11-13T18:24:36",
    )["proposals"][0]
    retired = ok_json(folder, "propose", "retire", "L004", "--reason", "Nothing uses it")

    assert (created["kind"], created["rid"]) == ("create", "R0011")
    assert created["quote_check"]["fields"]["date"]["result"] == "verified"
    assert retired["proposals"][0]["kind"] == "retire"


def test_propose_jsonl_loads_a_hundred_proposals_in_one_call(folder: Path) -> None:
    line = {
        "kind": "set",
        "rid": "F001",
        "field": "summary",
        "value": "Django: a high-level Python web framework.",
        "evidence": {"url": README, "quote": SUMMARY},
        "confidence": "high",
        "run": "bulk-test",
    }
    text = "\n".join(json.dumps({**line, "note": f"line {n}"}) for n in range(100)) + "\n"

    made = ok_json(folder, "propose", "--jsonl", "-", input=text)["proposals"]

    assert len(made) == 100
    assert {p["quote_check"]["result"] for p in made} == {"verified"}
    listed = ok_json(folder, "proposals", "--run", "bulk-test")["proposals"]
    assert len(listed) == 100


def test_propose_jsonl_is_all_or_nothing_and_reports_lines(folder: Path, tmp_path: Path) -> None:
    file = tmp_path / "proposals.jsonl"
    file.write_text(
        '{"kind": "set", "rid": "F001", "field": "status", "value": "maintenance"}\n'
        "not json\n"
        '{"kind": "set", "rid": "F002", "field": "status", "value": "abandoned"}\n'
        '{"kind": "sett"}\n'
    )

    errors = failed(folder, "propose", "--jsonl", str(file), code=Exit.DATA_INVALID)

    assert [(e["code"], e["line"]) for e in errors] == [
        ("proposal.invalid", 2),
        ("proposal.invalid", 4),
    ]
    assert ok_json(folder, "proposals")["proposals"] == []
    file.write_text('{"kind": "set", "rid": "F002", "field": "status", "value": "abandoned"}\n')
    assert failed(folder, "propose", "--jsonl", str(file), code=Exit.DATA_INVALID)[0]["code"] == (
        "record.vocab"
    )


def test_propose_dry_run_reports_the_quote_check_and_stores_nothing(
    folder: Path, tmp_path: Path
) -> None:
    args = ["propose", "set", "F001", "summary", "New.", "--url", README, "--quote", SUMMARY]
    file = tmp_path / "proposals.jsonl"
    file.write_text(
        json.dumps({"kind": "set", "rid": "F001", "field": "status", "value": "maintenance"}) + "\n"
    )

    data = ok_json(folder, *args, "--dry-run")
    text = run(folder, *args[:-1], "Not on the page at all, word for word.", "--dry-run")
    batch = ok_json(folder, "propose", "--jsonl", str(file), "--dry-run")

    assert data["dry_run"] is True
    proposal = data["proposals"][0]
    assert (proposal["id"], proposal["created_at"]) == (None, None)
    assert (proposal["status"], proposal["quote_check"]["result"]) == ("pending", "verified")
    assert text.exit_code == 0
    assert "(dry run) set F001.summary:" in text.stdout
    assert "quote check: not_found" in text.stdout
    assert "Dry run: would propose 1 change; nothing stored." in text.stdout
    assert batch["proposals"][0]["value"] == "maintenance"
    assert ok_json(folder, "proposals", "--status", "all")["proposals"] == []
    assert run(folder, "propose", "--dry-run", "set", "F001", "status", "active").exit_code == 2


def test_proposals_filters_by_status_and_table(folder: Path) -> None:
    first = propose_summary(folder)
    ok_json(folder, "propose", "set", "F001", "status", "active")  # already

    assert [p["id"] for p in ok_json(folder, "proposals")["proposals"]] == [first["id"]]
    assert len(ok_json(folder, "proposals", "--status", "all")["proposals"]) == 2
    assert len(ok_json(folder, "proposals", "--status", "already")["proposals"]) == 1
    assert ok_json(folder, "proposals", "--table", "licences")["proposals"] == []
    assert run(folder, "proposals", "--status", "maybe").exit_code == 2


def test_evidence_recheck(folder: Path) -> None:
    proposal = propose_summary(folder)

    rechecked = ok_json(folder, "evidence", "recheck")["rechecked"]

    assert rechecked == [
        {"proposal": proposal["id"], "before": "verified", "after": "verified", "timed_out": False}
    ]


def test_evidence_recheck_says_which_results_it_kept(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from watchbook.cli import propose as propose_cli
    from watchbook.core.proposals import Recheck

    proposal = propose_summary(folder)

    def kept(register: Register, ids: object) -> list[Recheck]:
        stored = register.store.get_proposal(proposal["id"])
        assert stored is not None
        return [
            Recheck(stored, "verified", "verified", timed_out=True),
            Recheck(stored, "fetch_failed", "verified", timed_out=True),
        ]

    monkeypatch.setattr(propose_cli, "recheck", kept)
    lines = run(folder, "evidence", "recheck").stdout.splitlines()

    assert lines[0].endswith("verified (not fetched in time; kept)")
    assert lines[1].endswith(
        "fetch_failed -> verified (a page not fetched in time kept its earlier result)"
    )


# Deciding: people only


@pytest.mark.parametrize("command", [["review"], ["accept", "1"], ["reject", "1"]])
def test_people_only_commands_refuse_without_a_terminal(folder: Path, command: list[str]) -> None:
    propose_summary(folder)

    errors = failed(folder, *command, code=Exit.ERROR)

    assert errors[0]["code"] == "review.no_terminal"
    assert ok_json(folder, "proposals")["proposals"][0]["status"] == "pending"


def test_accept_and_reject_with_i_am_human(folder: Path) -> None:
    first = propose_summary(folder)
    second = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]

    accepted = ok_json(folder, "accept", str(first["id"]), "--i-am-human", "--note", "Fine")
    rejected = ok_json(folder, "reject", str(second["id"]), "--i-am-human", "--note", "No")

    assert accepted["proposal"]["status"] == "accepted"
    assert rejected["proposal"]["status"] == "rejected"
    record = ok_json(folder, "get", "F001")
    assert record["record"]["data"]["summary"] == "Django: a high-level Python web framework."
    assert [c["quote"] for c in record["claims"]] == [SUMMARY]
    history = ok_json(folder, "history", "F001")["timeline"]
    assert [(e["op"], e["field"], e["origin"]) for e in history] == [
        ("seed", None, None),
        ("set", "summary", "cli"),
    ]


def test_accept_with_a_value_edits(folder: Path) -> None:
    proposal = ok_json(folder, "propose", "set", "F002", "tags", "api")["proposals"][0]

    ok_json(folder, "accept", str(proposal["id"]), "--value", "micro, api", "--i-am-human")

    assert ok_json(folder, "get", "F002")["record"]["data"]["tags"] == ["micro", "api"]


def test_decision_refusals(folder: Path) -> None:
    proposal = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]
    ok_json(folder, "reject", str(proposal["id"]), "--i-am-human")

    again = failed(folder, "accept", str(proposal["id"]), "--i-am-human", code=Exit.ERROR)
    missing = failed(folder, "reject", "99", "--i-am-human", code=Exit.ERROR)

    assert again[0]["code"] == "proposal.not_pending"
    assert missing[0]["code"] == "proposal.not_found"


def test_undo_proposes_the_reverse(folder: Path) -> None:
    proposal = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]
    ok_json(folder, "accept", str(proposal["id"]), "--i-am-human")

    undo = ok_json(folder, "undo", str(proposal["id"]))["proposals"][0]
    ok_json(folder, "accept", str(undo["id"]), "--i-am-human")

    assert (undo["origin"], undo["value"]) == ("undo", "active")
    assert ok_json(folder, "get", "F002")["record"]["data"]["status"] == "active"
    assert failed(folder, "undo", str(proposal["id"]), code=Exit.ERROR)[0]["code"] == "review.undo"


def test_review_bulk_accepts_then_walks_the_rest(folder: Path) -> None:
    verified = propose_summary(folder)
    status = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]
    tags = ok_json(folder, "propose", "set", "F003", "tags", "api")["proposals"][0]

    # One verified proposal, held back as a spot-check at rate 1; then three to decide.
    result = run(
        folder,
        "review",
        "--i-am-human",
        "--spot-check-rate",
        "1",
        "--seed",
        "3",
        input="a\nr\nStill active\ne\napi, async\nEdited\n",
    )

    assert result.exit_code == 0, result.output
    assert "spot-check" in result.output
    assert "quote check: verified" in result.output
    assert result.output.strip().endswith("Accepted 2, rejected 1, skipped 0.")
    statuses = {
        p["id"]: p["status"] for p in ok_json(folder, "proposals", "-s", "all")["proposals"]
    }
    assert statuses == {
        verified["id"]: "accepted",
        status["id"]: "rejected",
        tags["id"]: "accepted",
    }
    assert ok_json(folder, "get", "F003")["record"]["data"]["tags"] == ["api", "async"]


def test_review_offers_bulk_accept_and_reports_json(folder: Path) -> None:
    propose_summary(folder)
    ok_json(folder, "propose", "set", "F002", "status", "archived")

    result = run(
        folder,
        "review",
        "--i-am-human",
        "--spot-check-rate",
        "0",
        "--seed",
        "1",
        "--json",
        input="y\ns\n",
    )

    assert result.exit_code == 0, result.output
    # Click's test runner echoes typed answers to stdout; a terminal doesn't.
    payload = json.loads(result.stdout[result.stdout.index("{") :])
    assert payload["data"] == {
        "accepted": [],
        "rejected": [],
        "skipped": [2],
        "bulk": [1],
        "seed": 1,
    }
    assert "Accept it?" in result.stderr


def test_review_with_nothing_pending(folder: Path) -> None:
    result = run(folder, "review", "--i-am-human")

    assert result.exit_code == 0
    assert "Nothing to review." in result.output


def test_every_command_has_one_line_of_help() -> None:
    lines = runner.invoke(app, ["--help"]).stdout.split("Commands:")[1].strip().splitlines()
    names = [line.split()[0] for line in lines]

    assert {"search", "get", "proposals", "history", "propose", "evidence", "review"} <= set(names)
    assert "spot-checks" in names
    assert {"accept", "reject", "undo", "lint", "import", "export", "snapshot", "init"} <= set(
        names
    )
    assert not [line for line in lines if line.endswith("...")]


def first_release(folder: Path, rid: str, name: str, version: str, upload: str) -> dict[str, Any]:
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    day = upload[:10]
    args = ["propose", "set", rid, "first_pypi_release", day, "--url", url, "--quote", upload]
    return ok_json(folder, *args)["proposals"][0]


def test_declining_bulk_accept_shows_each_proposal_one_by_one(folder: Path) -> None:
    django = first_release(folder, "F001", "django", "1.2", "2010-05-17T20:04:28")
    flask = first_release(folder, "F002", "flask", "0.1", "2010-04-16T14:29:37")

    result = run(
        folder,
        "review",
        "--i-am-human",
        "--spot-check-rate",
        "0",
        "--seed",
        "1",
        input="n\na\nr\nNot sure\n",
    )

    assert result.exit_code == 0, result.output
    assert "Accept all 2?" in result.output
    assert "[1/2]" in result.output and "[2/2]" in result.output
    assert result.output.strip().endswith("Accepted 1, rejected 1, skipped 0.")
    statuses = {
        p["id"]: p["status"] for p in ok_json(folder, "proposals", "-s", "all")["proposals"]
    }
    assert statuses == {django["id"]: "accepted", flask["id"]: "rejected"}


def test_proposals_say_whether_review_would_offer_them_in_bulk(folder: Path) -> None:
    offered = first_release(folder, "F001", "django", "1.2", "2010-05-17T20:04:28")
    unverified = propose_summary(folder, quote="Django is a web framework that is not on the page.")
    already = ok_json(folder, "propose", "set", "F002", "status", "active")["proposals"][0]

    listed = {p["id"]: p["bulk"] for p in ok_json(folder, "proposals", "-s", "all")["proposals"]}
    pending = {p["id"]: p["bulk"] for p in ok_json(folder, "get", "F001")["pending"]}

    assert listed[offered["id"]]["offered"] is True
    assert listed[unverified["id"]]["offered"] is False
    assert listed[already["id"]] is None
    assert pending == {k: listed[k] for k in (offered["id"], unverified["id"])}


def test_a_proposal_confirming_the_current_value_says_so(folder: Path) -> None:
    first_release(folder, "F001", "django", "1.2", "2010-05-17T20:04:28")

    listed = run(folder, "proposals").stdout

    assert listed.startswith('#1 confirm F001.first_pypi_release: "2010-05-17" [verified] pending')


def test_spot_checks_reports_agreement(folder: Path) -> None:
    assert ok_json(folder, "spot-checks")["agreement"] is None
    assert "No spot-checks yet." in run(folder, "spot-checks").stdout
    first_release(folder, "F001", "django", "1.2", "2010-05-17T20:04:28")
    first_release(folder, "F002", "flask", "0.1", "2010-04-16T14:29:37")
    # Both held back at rate 1: accept one as proposed, reject the other.
    run(folder, "review", "--i-am-human", "--spot-check-rate", "1", "--seed", "1", input="a\nr\n\n")

    data = ok_json(folder, "spot-checks")
    people = run(folder, "spot-checks").stdout

    assert data == {
        "checked": 2,
        "agreed": 1,
        "edited": 0,
        "rejected": 1,
        "agreement": 0.5,
        "disagreements": [2],
    }
    assert "2 spot-checks: 1 accepted as proposed, 0 edited, 1 rejected (50% agreement)." in people


def summary_shown(folder: Path) -> str:
    """The summary line of `watchbook get F001`, as a person sees it."""
    return next(
        line for line in run(folder, "get", "F001").stdout.splitlines() if "summary" in line
    )


def test_get_counts_a_claim_only_for_the_value_held_now(folder: Path) -> None:
    proposal = propose_summary(folder)
    ok_json(folder, "accept", str(proposal["id"]), "--i-am-human")
    assert not summary_shown(folder).endswith("(no claim yet)")

    undo = ok_json(folder, "undo", str(proposal["id"]))["proposals"][0]
    ok_json(folder, "accept", str(undo["id"]), "--i-am-human")

    assert summary_shown(folder).endswith("(no claim yet)")


def test_undo_proposals_are_labelled(folder: Path) -> None:
    proposal = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]
    ok_json(folder, "accept", str(proposal["id"]), "--i-am-human")

    listed = run(folder, "undo", str(proposal["id"])).stdout

    assert f"(undo of #{proposal['id']})" in listed


def test_review_prints_its_seed_and_stops_cleanly_at_end_of_input(folder: Path) -> None:
    propose_summary(folder)
    ok_json(folder, "propose", "set", "F002", "status", "archived")

    result = run(folder, "review", "--i-am-human", "--seed", "42", input="")

    assert result.exit_code == 0, result.output
    assert "Spot-check seed: 42 (repeat this sample with --seed 42)" in result.output
    assert result.output.strip().endswith("Accepted 0, rejected 0, skipped 0.")
    assert {p["status"] for p in ok_json(folder, "proposals", "-s", "all")["proposals"]} == {
        "pending"
    }


@pytest.mark.parametrize(
    "args",
    [
        ["propose", "set", "F001", "status", "archived", "--confidence", "certain"],
        ["propose", "create", "licences", "--set", "name"],
        ["propose", "create", "licences", "--evidence", "name"],
    ],
)
def test_bad_proposal_options_are_json_errors(folder: Path, args: list[str]) -> None:
    errors = failed(folder, *args, code=Exit.DATA_INVALID)

    assert errors[0]["code"] == "proposal.invalid"


def test_the_engine_sets_the_origin_and_a_proposer_cant(folder: Path) -> None:
    line = '{"kind": "set", "rid": "F001", "field": "status", "value": "archived"}\n'
    claimed = line.replace('"kind"', '"origin": "human", "kind"')

    made = ok_json(folder, "propose", "--jsonl", "-", input=line)["proposals"][0]
    option = run(folder, "propose", "set", "F002", "status", "archived", "--origin", "human")
    errors = failed(folder, "propose", "--jsonl", "-", code=Exit.DATA_INVALID, input=claimed)

    assert made["origin"] == "cli"
    assert option.exit_code == Exit.USAGE
    assert "unknown key 'origin'" in errors[0]["message"]


def test_jsonl_lines_split_only_on_line_feeds(folder: Path) -> None:
    lines = [
        json.dumps(
            {"kind": "set", "rid": rid, "field": "status", "value": "archived", "note": note},
            ensure_ascii=False,
        )
        for rid, note in [("F001", "one\u2028two"), ("F002", "three\u2029four"), ("F003", "x\x85y")]
    ]

    made = ok_json(folder, "propose", "--jsonl", "-", input="\r\n".join(lines) + "\r\n")

    assert [p["note"] for p in made["proposals"]] == ["one\u2028two", "three\u2029four", "x\x85y"]


@pytest.mark.parametrize("option", ["--json", "--project"])
def test_options_before_the_propose_subcommand_are_refused(folder: Path, option: str) -> None:
    given = [option] if option == "--json" else [option, str(folder)]
    args = ["propose", *given, "set", "F001", "status", "archived", "--project", str(folder)]

    result = runner.invoke(app, args)

    assert result.exit_code == Exit.USAGE, result.output
    assert "after the subcommand" in result.output


def test_where_refuses_a_bool_that_isnt_true_or_false(folder: Path) -> None:
    errors = failed(
        folder, "search", "licences", "--where", "permissive=ture", code=Exit.DATA_INVALID
    )
    permissive = ok_json(folder, "search", "licences", "--where", "permissive=yes")

    assert errors[0]["code"] == "record.wrong_type"
    assert "true or false" in errors[0]["message"]
    assert permissive["records"]
    assert all(r["data"]["permissive"] is True for r in permissive["records"])


def test_a_failing_create_shows_only_its_fields_reasons(folder: Path) -> None:
    missing = "https://raw.githubusercontent.com/pallets/flask/3.1.0/NO_SUCH_FILE"
    result = run(
        folder,
        "propose",
        "create",
        "licences",
        "--set",
        "name=Zero-Clause BSD",
        "--set",
        "spdx_id=0BSD",
        "--set",
        "permissive=true",
        "--evidence",
        f"name={missing} Zero-Clause BSD licence text",
        "--evidence",
        f"spdx_id={missing} SPDX identifier 0BSD here",
    )

    assert result.exit_code == 0, result.output
    assert "quote check:" not in result.stdout
    assert "    name: fetch_failed: the server answered 404 Not Found" in result.stdout
    assert "    spdx_id: fetch_failed: the server answered 404 Not Found" in result.stdout


def test_the_review_card_marks_a_loose_match(folder: Path) -> None:
    proposal = propose_summary(folder, quote=SUMMARY.upper().replace(",", ""))

    reviewed = run(folder, "review", "--i-am-human", input="q\n")

    assert proposal["quote_check"]["exact"] is False
    assert "quote check: verified (loose match: only with case and punctuation ignored)" in (
        reviewed.stdout
    )


def three_first_releases(folder: Path) -> list[dict[str, Any]]:
    return [
        first_release(folder, "F001", "django", "1.2", "2010-05-17T20:04:28"),
        first_release(folder, "F002", "flask", "0.1", "2010-04-16T14:29:37"),
        first_release(folder, "F003", "fastapi", "0.1.0", "2018-12-08T08:14:13"),
    ]


def test_spot_checks_come_before_the_bulk_offer_and_a_rejection_warns(folder: Path) -> None:
    three_first_releases(folder)

    # One spot-check (10% of three, rounded up): reject it, decline the bulk, skip the two.
    result = run(folder, "review", "--i-am-human", "--seed", "1", input="r\nWrong date\nn\ns\ns\n")

    output = result.output
    assert output.index("[1/1]  spot-check") < output.index("Accept all 2?")
    assert "First, a spot-check: a proposal the engine would accept in one go" in output
    assert "You rejected or edited the spot-check drawn from these" in output
    assert "the value valid and, where it is short, in its quote" in output
    assert '      quote: "2010-' in output
    assert output.strip().endswith("Accepted 0, rejected 1, skipped 2.")


def test_bulk_and_spot_check_reviews_record_the_seed(folder: Path) -> None:
    three_first_releases(folder)

    run(folder, "review", "--i-am-human", "--seed", "5", input="a\ny\n")

    with closing(open_store(load_project(folder))) as store:
        reviews = store.list_reviews()
    assert sorted((r.spot_check, r.bulk, r.seed) for r in reviews) == [
        (False, True, 5),
        (False, True, 5),
        (True, False, 5),
    ]


def test_accepting_one_proposal_records_no_seed(folder: Path) -> None:
    proposal = propose_summary(folder)

    run(folder, "accept", str(proposal["id"]), "--i-am-human")

    with closing(open_store(load_project(folder))) as store:
        [review] = store.list_reviews()
    assert (review.spot_check, review.bulk, review.seed) == (False, False, None)


# Refusals that mean "your input was wrong" exit 4; the rest of these families exit 1.
REFUSED_OTHERWISE = {
    "evidence.recorded",
    "record.not_found",
    "record.retired",
    "record.linked",
    "proposal.not_found",
    "proposal.not_pending",
    "proposal.stale",
    "review.no_terminal",
    "review.undo",
    "candidate.not_found",
    "candidate.triaged",
}


def test_every_refusal_code_has_a_deliberate_exit_code() -> None:
    families = {
        c
        for c in CODES
        if c.split(".")[0] in ("record", "proposal", "evidence", "review", "candidate")
    }

    assert REFUSED_INPUT <= CODES
    assert not REFUSED_INPUT & REFUSED_OTHERWISE
    assert families == REFUSED_INPUT | REFUSED_OTHERWISE


def test_get_shows_a_retires_evidence(folder: Path) -> None:
    retire = ok_json(folder, "propose", "retire", "L004", "--url", README, "--quote", SUMMARY)
    run(folder, "accept", str(retire["proposals"][0]["id"]), "--i-am-human")

    shown = run(folder, "get", "L004").stdout
    data = ok_json(folder, "get", "L004")

    assert f"Retired with evidence: {chr(34)}{SUMMARY}{chr(34)}" in shown
    assert [c["field"] for c in data["claims"]] == [None]


def test_accept_reports_competitors_it_made_already(folder: Path) -> None:
    first = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]
    same = ok_json(folder, "propose", "set", "F002", "status", "archived")["proposals"][0]

    data = ok_json(folder, "accept", str(first["id"]), "--i-am-human")

    assert (data["superseded"], data["already"]) == ([], [same["id"]])


def test_a_value_holding_quotes_prints_unambiguously(folder: Path) -> None:
    name = 'BSD 3-Clause "New" or "Revised" License'
    shown = run(folder, "search", "licences", "--text", "Revised").stdout
    record = ok_json(folder, "search", "licences", "--text", "Revised")["records"][0]

    assert record["data"]["name"] == name
    assert (
        '"BSD 3-Clause \\"New\\" or \\"Revised\\" License"'
        in run(folder, "get", record["id"]).stdout
    )
    assert name in shown


def test_an_unreadable_recorded_pages_manifest_is_an_error_code(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WATCHBOOK_RECORDED_PAGES", str(tmp_path / "missing.json"))

    errors = failed(folder, "get", "F001", code=Exit.ERROR)

    assert errors[0]["code"] == "evidence.recorded"
    assert "missing.json" in errors[0]["message"]


def test_the_card_shows_the_confidence_given_beside_the_capped_one(folder: Path) -> None:
    propose_summary(folder, quote="Words that are certainly not in the README at all")

    card = run(folder, "review", "--i-am-human", input="q\n").stdout

    assert "confidence: low (given high; the quote isn't verified)" in card


def test_a_create_card_groups_each_fields_evidence(folder: Path) -> None:
    missing = "https://raw.githubusercontent.com/pallets/flask/3.1.0/NO_SUCH_FILE"
    run(
        folder,
        "propose",
        "create",
        "licences",
        "--set",
        "name=Zero-Clause BSD",
        "--set",
        "spdx_id=0BSD",
        "--set",
        "permissive=true",
        "--evidence",
        f"name={missing} Zero-Clause BSD licence text",
        "--evidence",
        f"spdx_id={missing} SPDX identifier 0BSD here",
    )

    card = run(folder, "review", "--i-am-human", input="q\n").stdout

    assert f"  evidence for name:\n    source: {missing}\n" in card
    assert '    quote: "Zero-Clause BSD licence text"' in card
    assert "name: source:" not in card


def test_help_lists_commands_in_the_order_people_use_them() -> None:
    names = [
        line.split()[0]
        for line in runner.invoke(app, ["--help"]).stdout.split("Commands:")[1].splitlines()
        if line.strip()
    ]

    assert names == [
        "search",
        "get",
        "proposals",
        "history",
        "spot-checks",
        "lint",
        "schema",
        "propose",
        "evidence",
        "undo",
        "inbox",
        "review",
        "accept",
        "reject",
        "import",
        "export",
        "snapshot",
        "restore",
        "serve",
        "mcp",
        "init",
        "skills",
    ]


# Undoing a create or a retire (ADR 15)


def test_undo_of_a_retire_through_the_cli(folder: Path) -> None:
    retire = ok_json(folder, "propose", "retire", "L004", "--url", README, "--quote", SUMMARY)
    retire_id = retire["proposals"][0]["id"]
    ok_json(folder, "accept", str(retire_id), "--i-am-human")

    listed = run(folder, "undo", str(retire_id)).stdout
    [undo] = ok_json(folder, "proposals", "--status", "pending")["proposals"]
    accepted = ok_json(folder, "accept", str(undo["id"]), "--i-am-human")

    assert f"un-retire L004 (undo of #{retire_id})" in listed
    assert (undo["kind"], undo["origin"], undo["rid"]) == ("unretire", "undo", "L004")
    assert undo["proposer_meta"]["undoes"] == retire_id
    assert (accepted["proposal"]["status"], accepted["lint"]) == ("accepted", [])
    shown = ok_json(folder, "get", "L004")
    assert shown["record"]["retired"] is False
    assert [c["field"] for c in shown["claims"]] == [None], "the retire's evidence stays a claim"
    assert "Retired with evidence" not in run(folder, "get", "L004").stdout
    timeline = ok_json(folder, "history", "L004")["timeline"]
    assert [(e["op"], e["origin"]) for e in timeline][1:] == [
        ("retire", "cli"),
        ("unretire", "undo"),
    ]


def test_undo_of_a_create_through_the_cli(folder: Path) -> None:
    created = ok_json(
        folder,
        "propose",
        "--jsonl",
        "-",
        input=json.dumps(
            {
                "kind": "create",
                "table": "releases",
                "fields": {"framework": "F002", "version": "3.1.1", "date": "2025-05-13"},
                "evidence": {
                    "date": {"url": README, "quote": SUMMARY},
                },
            }
        ),
    )["proposals"][0]
    ok_json(folder, "accept", str(created["id"]), "--i-am-human")

    undo = ok_json(folder, "undo", str(created["id"]))["proposals"][0]
    ok_json(folder, "accept", str(undo["id"]), "--i-am-human")

    assert (undo["kind"], undo["origin"], undo["rid"]) == ("retire", "undo", created["rid"])
    assert ok_json(folder, "get", created["rid"])["record"]["retired"] is True
    again = failed(folder, "undo", str(created["id"]), code=Exit.ERROR)
    assert again[0]["code"] == "review.undo"
    assert f"already undone by #{undo['id']}" in again[0]["message"]


def test_an_unretire_cant_be_proposed_directly(folder: Path) -> None:
    errors = failed(
        folder,
        "propose",
        "--jsonl",
        "-",
        input=json.dumps({"kind": "unretire", "rid": "L004"}),
        code=Exit.DATA_INVALID,
    )

    assert errors[0]["code"] == "proposal.invalid"
    assert "only an undo proposes an unretire" in errors[0]["message"]


def test_review_shows_how_a_record_to_bring_back_breaks_the_schema_now(folder: Path) -> None:
    retire = ok_json(folder, "propose", "retire", "L004")["proposals"][0]
    ok_json(folder, "accept", str(retire["id"]), "--i-am-human")
    ok_json(folder, "undo", str(retire["id"]))
    schema = folder / "schema" / "register.yaml"
    schema.write_text(
        schema.read_text().replace(
            "      permissive:\n        type: bool\n",
            "      osi_approved:\n        type: bool\n        required: true\n"
            "        description: Added after L004 was retired.\n"
            "      permissive:\n        type: bool\n",
        )
    )

    shown = run(folder, "review", "--i-am-human", input="s\n").stdout

    assert "un-retire L004" in shown
    assert "against the schema now: L004.osi_approved" in shown
    assert "bringing back a retired record is decided one by one" in shown
