"""People's commands: ``review``, ``accept`` and ``reject`` (ADR 5).

They refuse to run without an interactive terminal unless ``--i-am-human`` is
passed. That is a speed bump against an agent accepting its own work by
accident, not a security boundary: the real guard is that the MCP server and
the bundled skills never offer accept.
"""

import sys
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

import typer

from watchbook.cli.output import (
    JsonOption,
    ProjectOption,
    count,
    echo_violation,
    emit_json,
    person,
    reports_errors,
)
from watchbook.cli.records import open_register, summary_line
from watchbook.core import Refused, Register, parse_value, plan, shown_confidence, why_not_eligible
from watchbook.core.decide import UNSET, accept, bulk_accept, reject
from watchbook.core.shapes import proposal_json
from watchbook.core.validate import validate_record
from watchbook.store import Proposal

HumanOption = Annotated[
    bool,
    typer.Option(
        "--i-am-human",
        help="Run without an interactive terminal. Only for a person, never an agent.",
    ),
]
NoteOption = Annotated[str, typer.Option("--note", help="A note kept with the decision.")]

# People take longer than scripts, so wait longer for another process's write.
INTERACTIVE_BUSY_TIMEOUT = 30.0


def require_person(i_am_human: bool) -> None:
    """Refuse with ``review.no_terminal`` unless a person is at a terminal, or says they are."""
    if i_am_human or sys.stdin.isatty():
        return
    raise Refused.one(
        "review.no_terminal",
        "accepting and rejecting are for people, at an interactive terminal; an agent should "
        "propose and leave the decision to a person (pass --i-am-human only if you are one)",
    )


@reports_errors()
def accept_command(
    proposal_id: Annotated[int, typer.Argument(metavar="ID", help="The proposal to accept.")],
    value: Annotated[
        str | None,
        typer.Option(
            "--value", help="Accept with this value instead (an edit). Set proposals only."
        ),
    ] = None,
    note: NoteOption = "",
    i_am_human: HumanOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Accept a proposal and write it to the register. For people only.

    Refused if the record has changed since (proposal.stale). With --json,
    data holds proposal (as it now is), superseded (the IDs of competing
    proposals for the same field), already, and lint: for an un-retire, how the
    record breaks the schema as it is now (empty otherwise).
    """
    require_person(i_am_human)
    with open_register(project, busy_timeout=INTERACTIVE_BUSY_TIMEOUT) as register:
        reviewer = person(register.project, "reviewing")
        final = UNSET
        if value is not None:
            final = _typed(register, proposal_id, value)
        decision = accept(register, proposal_id, reviewer=reviewer, note=note, value=final)
    if as_json:
        emit_json(
            {
                "proposal": proposal_json(decision.proposal),
                "superseded": decision.superseded,
                "already": decision.already,
                "lint": [asdict(violation) for violation in decision.lint],
            }
        )
        return
    for violation in decision.lint:
        echo_violation(violation)
    typer.echo(f"Accepted {summary_line(decision.proposal)}")
    if decision.superseded:
        typer.echo("Superseded " + ", ".join(f"#{i}" for i in decision.superseded))
    if decision.already:
        typer.echo("Already done by this: " + ", ".join(f"#{i}" for i in decision.already))


@reports_errors()
def reject_command(
    proposal_id: Annotated[int, typer.Argument(metavar="ID", help="The proposal to reject.")],
    note: NoteOption = "",
    i_am_human: HumanOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Reject a proposal, with an optional note for whoever proposed it. For people only.

    With --json, data holds proposal, as it now is.
    """
    require_person(i_am_human)
    with open_register(project, busy_timeout=INTERACTIVE_BUSY_TIMEOUT) as register:
        reviewer = person(register.project, "reviewing")
        decision = reject(register, proposal_id, reviewer=reviewer, note=note)
    if as_json:
        emit_json({"proposal": proposal_json(decision.proposal)})
        return
    typer.echo(f"Rejected {summary_line(decision.proposal)}")


@reports_errors()
def review_command(
    seed: Annotated[
        int | None,
        typer.Option("--seed", help="Seed for the spot-check sample, to repeat a review."),
    ] = None,
    rate: Annotated[
        float | None,
        typer.Option(
            "--spot-check-rate",
            min=0,
            max=1,
            help="Share of bulk-acceptable proposals held back to check one by one "
            "(review.spot_check_rate by default).",
        ),
    ] = None,
    i_am_human: HumanOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Review pending proposals at the terminal. For people only.

    First shows a random sample of the proposals the engine can vouch for
    (every quote verified exactly, the value valid and in the quote where it
    is short, no competing proposal, not stale), one by one as spot-checks.
    Then offers to accept the rest of those in one go, listing each with its
    quote, and warns if you rejected or edited any spot-check. Then shows the
    remaining proposals one at a time: a to accept, r to reject, e to edit the
    value and accept, s to skip, q to stop.

    With --json, prompts go to stderr and data holds accepted, rejected and
    skipped (proposal IDs), bulk (the IDs accepted in one go) and seed.
    """
    require_person(i_am_human)
    out = _Screen(err=as_json)
    with open_register(project, busy_timeout=INTERACTIVE_BUSY_TIMEOUT) as register:
        reviewer = person(register.project, "reviewing")
        made = plan(register, rate=rate, seed=seed)
        tally: dict[str, list[int]] = {"accepted": [], "rejected": [], "skipped": [], "bulk": []}
        if made.eligible or made.spot_checks:
            out.say(f"Spot-check seed: {made.seed} (repeat this sample with --seed {made.seed})")
        if not made.eligible and not made.spot_checks and not made.ineligible:
            out.say("Nothing to review.")
        try:
            disagreed = 0
            stopped = False
            if made.spot_checks:
                if len(made.spot_checks) == 1:
                    intro = "First, a spot-check: a proposal the engine would accept in one go"
                else:
                    intro = (
                        f"First, {len(made.spot_checks)} spot-checks: proposals the engine would "
                        "accept in one go"
                    )
                out.say(f"{intro}, for you to check one by one.")
            for position, proposal_id in enumerate(made.spot_checks, start=1):
                outcome = _walk(
                    out,
                    register,
                    proposal_id,
                    reviewer,
                    tally,
                    made.seed,
                    spot=True,
                    where=f"[{position}/{len(made.spot_checks)}]  spot-check",
                )
                if outcome == "quit":
                    stopped = True
                    break
                disagreed += outcome in ("rejected", "edited")
            one_by_one: list[int] = []
            if not stopped and made.eligible:
                one_by_one = _offer_bulk(
                    out,
                    register,
                    made.eligible,
                    reviewer,
                    tally,
                    made.seed,
                    checked=len(made.spot_checks),
                    disagreed=disagreed,
                )
            rest = sorted([*one_by_one, *made.ineligible])
            for position, proposal_id in enumerate(rest if not stopped else [], start=1):
                outcome = _walk(
                    out,
                    register,
                    proposal_id,
                    reviewer,
                    tally,
                    made.seed,
                    spot=False,
                    where=f"[{position}/{len(rest)}]",
                )
                if outcome == "quit":
                    break
        except typer.Abort:
            # Ctrl-D, end of input or Ctrl-C: stop here, as q does. Each decision is already saved.
            out.say("")
    summary = (
        f"Accepted {len(tally['accepted']) + len(tally['bulk'])}, rejected "
        f"{len(tally['rejected'])}, skipped {len(tally['skipped'])}."
    )
    if as_json:
        out.say(summary)
        emit_json({**tally, "seed": made.seed})
    else:
        typer.echo(summary)


def _offer_bulk(
    out: "_Screen",
    register: Register,
    eligible: list[int],
    reviewer: str,
    tally: dict[str, list[int]],
    seed: int,
    *,
    checked: int,
    disagreed: int,
) -> list[int]:
    """Offer to accept ``eligible`` in one go. Returns the IDs left to review one by one."""
    proposals = [p for p in map(register.store.get_proposal, eligible) if p is not None]
    proposals = [p for p in proposals if p.status == "pending"]
    if not proposals:
        return []
    out.say("")
    out.say(
        f"{count(len(proposals), 'proposal')} can be accepted in one go: every quote verified "
        "exactly, the value valid and, where it is short, in its quote, nothing competing, "
        "not stale."
    )
    for proposal in proposals:
        for line in _bulk_lines(proposal):
            out.say(line)
    if disagreed:
        which = "the spot-check" if checked == 1 else f"{disagreed} of the {checked} spot-checks"
        out.say(
            f"You rejected or edited {which} drawn from these, so check them one by one "
            "unless you're sure."
        )
    ids = [p.id for p in proposals]
    question = "Accept it?" if len(ids) == 1 else f"Accept all {len(ids)}?"
    if not out.confirm(question):
        return ids
    result = bulk_accept(register, ids, reviewer=reviewer, seed=seed)
    tally["bulk"] = result.accepted
    for proposal_id in result.already:
        out.say(f"  #{proposal_id} needed nothing: an earlier one set the same value")
    for proposal_id, why in result.skipped.items():
        out.say(f"  #{proposal_id} not accepted: {why}")
    return list(result.skipped)


def _bulk_lines(proposal: Proposal) -> list[str]:
    """A proposal in the bulk list: its change, a create's fields, and each quote."""
    lines = [f"  {summary_line(proposal)}"]
    if proposal.kind == "create":
        lines += [f"      {name}: {value}" for name, value in (proposal.fields or {}).items()]
        evidence: dict[str, Any] = dict(proposal.evidence or {})
        lines += [f"      {name} quote: {_clip(item['quote'])}" for name, item in evidence.items()]
    elif proposal.evidence:
        lines.append(f"      quote: {_clip(proposal.evidence['quote'])}")
    return lines


def _clip(quote: str, width: int = 100) -> str:
    shown = quote if len(quote) <= width else quote[: width - 3] + "..."
    return f'"{shown}"'


def _walk(
    out: "_Screen",
    register: Register,
    proposal_id: int,
    reviewer: str,
    tally: dict[str, list[int]],
    seed: int,
    *,
    spot: bool,
    where: str,
) -> str:
    """Show one proposal and ask about it. Returns what happened (``quit`` to stop)."""
    proposal = register.store.get_proposal(proposal_id)
    if proposal is None or proposal.status != "pending":
        return "gone"
    out.say("")
    out.say(where)
    _card(out, register, proposal)
    return _decide(out, register, proposal, reviewer, spot, seed, tally)


class _Screen:
    """Where review talks to the person: stdout, or stderr when stdout carries JSON."""

    def __init__(self, err: bool) -> None:
        self.err = err

    def say(self, text: str) -> None:
        typer.echo(text, err=self.err)

    def confirm(self, question: str) -> bool:
        return typer.confirm(question, default=False, err=self.err)

    def ask(self, question: str, default: str = "") -> str:
        return typer.prompt(question, default=default, show_default=False, err=self.err)


def _card(out: _Screen, register: Register, proposal: Proposal) -> None:
    out.say(summary_line(proposal))
    if proposal.kind == "create":
        for name, value in (proposal.fields or {}).items():
            out.say(f"  {name}: {value}")
    if proposal.confidence or proposal.reason:
        shown = shown_confidence(proposal)
        confidence = shown or "not given"
        if shown != proposal.confidence:
            confidence += f" (given {proposal.confidence}; the quote isn't verified)"
        out.say(f"  confidence: {confidence}" + (f"; {proposal.reason}" if proposal.reason else ""))
    evidence: Any = proposal.evidence
    checks: Any = proposal.quote_check or {}
    if proposal.kind == "create" and evidence:
        for name, item in evidence.items():
            out.say(f"  evidence for {name}:")
            _evidence(out, "    ", item, (checks.get("fields") or {}).get(name, {}))
    elif evidence:
        _evidence(out, "  ", evidence, checks)
    if proposal.note:
        out.say(f"  note: {proposal.note}")
    if proposal.kind == "unretire" and proposal.rid is not None:
        _against_the_schema_now(out, register, proposal.rid)
    reasons = why_not_eligible(register, proposal)
    if reasons:
        out.say(f"  needs a person because {'; '.join(reasons)}")


def _against_the_schema_now(out: _Screen, register: Register, rid: str) -> None:
    """How a retired record breaks the schema as it is now, before bringing it back."""
    record = register.store.get(rid)
    if record is None or record.table not in register.schema.tables:
        return
    store = register.store
    for violation in validate_record(register.schema, record.table, rid, record.data, store):
        out.say(f"  against the schema now: {violation}")


def _evidence(out: _Screen, indent: str, item: dict[str, Any], check: dict[str, Any]) -> None:
    out.say(f"{indent}source: {item.get('url')}")
    out.say(f'{indent}quote: "{item.get("quote")}"')
    result = check.get("result", "not checked")
    detail = f" ({check['reason']})" if check.get("reason") and result != "verified" else ""
    if result == "verified" and check.get("exact") is False:
        detail = " (loose match: only with case and punctuation ignored)"
    out.say(f"{indent}quote check: {result}{detail}")


def _decide(
    out: _Screen,
    register: Register,
    proposal: Proposal,
    reviewer: str,
    spot_check: bool,
    seed: int,
    tally: dict[str, list[int]],
) -> str:
    """Ask about one proposal and act on the answer: accepted, edited, rejected, skipped or quit."""
    choices = (
        "[a]ccept, [r]eject, [e]dit, [s]kip, [q]uit"
        if proposal.kind == "set"
        else "[a]ccept, [r]eject, [s]kip, [q]uit"
    )
    sample = seed if spot_check else None
    while True:
        answer = out.ask(choices).strip().lower()[:1]
        try:
            if answer == "a":
                accept(register, proposal.id, reviewer=reviewer, spot_check=spot_check, seed=sample)
                tally["accepted"].append(proposal.id)
                return "accepted"
            if answer == "e" and proposal.kind == "set":
                assert proposal.field is not None
                text = out.ask("New value")
                value = parse_value(register, proposal.table, proposal.field, text)
                note = out.ask("Note (optional)")
                accept(
                    register,
                    proposal.id,
                    reviewer=reviewer,
                    value=value,
                    note=note,
                    spot_check=spot_check,
                    seed=sample,
                )
                tally["accepted"].append(proposal.id)
                return "edited"
            if answer == "r":
                note = out.ask("Why? (optional, shown to the proposer)")
                reject(
                    register,
                    proposal.id,
                    reviewer=reviewer,
                    note=note,
                    spot_check=spot_check,
                    seed=sample,
                )
                tally["rejected"].append(proposal.id)
                return "rejected"
            if answer == "s":
                tally["skipped"].append(proposal.id)
                return "skipped"
            if answer == "q":
                return "quit"
        except Refused as refused:
            out.say(f"  not done: {refused}")
            if refused.code in ("proposal.stale", "proposal.not_pending"):
                tally["skipped"].append(proposal.id)
                return "skipped"


def _typed(register: Register, proposal_id: int, text: str) -> object:
    proposal = register.store.get_proposal(proposal_id)
    if proposal is None or proposal.field is None:
        return text  # accept reports the missing or wrong-kind proposal
    return parse_value(register, proposal.table, proposal.field, text)
