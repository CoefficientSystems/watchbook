"""The inbox: ``inbox`` lists candidates; ``inbox propose`` and ``inbox dismiss`` triage one.

Triage is open to agents and people alike: proposing from a candidate only adds
a proposal, which a person then reviews (ADR 5). Every command is a thin wrapper
over watchbook.core.inbox.
"""

import json
from pathlib import Path
from typing import Annotated, Any, get_args

import typer

from watchbook.cli.output import JsonOption, ProjectOption, count, emit_json, person, reports_errors
from watchbook.cli.propose import (
    SURFACE,
    ConfidenceOption,
    DryRunOption,
    NoteOption,
    ReasonOption,
    RunOption,
    parse_confidence,
    report,
)
from watchbook.cli.records import open_register
from watchbook.core import Refused, dismiss_candidate, propose_from_candidate
from watchbook.core.shapes import candidate_json
from watchbook.store import Candidate
from watchbook.store.interface import CandidateStatus

STATUSES: tuple[CandidateStatus, ...] = get_args(CandidateStatus)

app = typer.Typer(rich_markup_mode=None, invoke_without_command=True, no_args_is_help=False)


@app.callback()
@reports_errors()
def inbox(
    ctx: typer.Context,
    status: Annotated[
        str,
        typer.Option(
            "--status", "-s", help=f"new (the default), {', '.join(STATUSES[1:])} or all."
        ),
    ] = "new",
    source: Annotated[
        str | None, typer.Option("--source", help="Only candidates this adapter found.")
    ] = None,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """List the inbox: what source adapters found, waiting to be triaged.

    Triage each new candidate with `inbox propose`, which makes a create
    proposal from it, or `inbox dismiss`. With --json, data holds candidates:
    each with its id, status, source, query, title, external_ids (url, doi and
    so on), date, snippet, payload (the source's raw result), proposal_id,
    reason, found_at, triaged_by and triaged_at.
    """
    if ctx.invoked_subcommand is not None:
        if status != "new" or source is not None:
            raise typer.BadParameter(
                f"--status and --source filter the list; `inbox {ctx.invoked_subcommand}` "
                "takes one candidate's ID"
            )
        if as_json or project != Path("."):
            # The subcommand has its own --json and --project; these would be ignored.
            raise typer.BadParameter(
                "put --json and --project after the subcommand, as in "
                f"`watchbook inbox {ctx.invoked_subcommand} ... --json`"
            )
        return
    if status != "all" and status not in STATUSES:
        raise typer.BadParameter(
            f"{status!r} isn't one of {', '.join(STATUSES)} or all", param_hint="--status"
        )
    with open_register(project) as register:
        found = register.store.list_candidates(
            status=None if status == "all" else status,  # pyright: ignore[reportArgumentType]
            source=source,
        )
    if as_json:
        emit_json({"candidates": [candidate_json(c) for c in found]})
        return
    for candidate in found:
        typer.echo(_line(candidate))
    typer.echo(count(len(found), "candidate"))


def _line(candidate: Candidate) -> str:
    """``#3 new fake: Django 6.0 released https://example.org/django-6``."""
    url = candidate.external_ids.get("url")
    shown = f" {url}" if url else ""
    return f"#{candidate.id} {candidate.status} {candidate.source}: {candidate.title}{shown}"


@app.command("propose", short_help="Propose a new record from a candidate.")
@reports_errors()
def inbox_propose(
    candidate_id: Annotated[int, typer.Argument(metavar="ID", help="The candidate.")],
    table: Annotated[str, typer.Option("--table", help="The table, for example frameworks.")],
    fields: Annotated[
        str,
        typer.Option(
            "--fields", metavar="JSON", help='The new record\'s fields, as {"name": "Django"}.'
        ),
    ],
    quotes: Annotated[
        list[str] | None,
        typer.Option(
            "--quote",
            metavar="FIELD=QUOTE",
            help="Words copied exactly from the page cited, the evidence for one field. "
            "Repeat for each checkable field.",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="The page the quotes are on, if not the candidate's own: the publisher's, "
            "say, for a candidate found through an aggregator.",
        ),
    ] = None,
    rid: Annotated[
        str | None, typer.Option("--id", help="The new record's ID; the next free one by default.")
    ] = None,
    confidence: ConfidenceOption = None,
    reason: ReasonOption = "",
    run: RunOption = None,
    note: NoteOption = "",
    dry_run: DryRunOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Propose a new record from a new candidate, and mark the candidate proposed.

    Each --quote cites the candidate's url, or the page --url names, and a
    checkable field needs one. With --json, data holds proposals (the one proposal made)
    and candidate (as triaged); with --dry-run, data has dry_run true, and
    nothing is stored.
    """
    values = _fields(fields)
    by_field: dict[str, str] = {}
    for item in quotes or []:
        name, equals, quote = item.partition("=")
        if not equals:
            raise Refused.one("proposal.invalid", f"--quote {item!r} isn't FIELD=QUOTE")
        by_field[name.strip()] = quote.strip()
    with open_register(project) as register:
        made = propose_from_candidate(
            register,
            candidate_id,
            table=table,
            fields=values,
            quotes=by_field,
            evidence_url=url,
            by=person(register.project, "triaging"),
            rid=rid,
            confidence=parse_confidence(confidence),
            reason=reason,
            run=run,
            note=note,
            origin=SURFACE,
            dry_run=dry_run,
        )
    report([made.proposal], as_json, dry_run, also={"candidate": candidate_json(made.candidate)})
    if not as_json and not dry_run:
        typer.echo(f"Candidate #{candidate_id} is now proposed.")


def _fields(text: str) -> dict[str, Any]:
    try:
        values = json.loads(text)
    except json.JSONDecodeError as error:
        raise Refused.one("proposal.invalid", f"--fields isn't valid JSON ({error.msg})") from None
    if not isinstance(values, dict):
        raise Refused.one("proposal.invalid", "--fields must be a JSON object of field values")
    return values  # pyright: ignore[reportUnknownVariableType]


@app.command("dismiss", short_help="Dismiss a candidate, saying why.")
@reports_errors()
def inbox_dismiss(
    candidate_id: Annotated[int, typer.Argument(metavar="ID", help="The candidate.")],
    reason: Annotated[str, typer.Option("--reason", help="Why it isn't worth proposing.")],
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Dismiss a new candidate, saying why. It stays in the inbox, dismissed.

    With --json, data holds candidate, as triaged.
    """
    with open_register(project) as register:
        dismissed = dismiss_candidate(
            register, candidate_id, reason, by=person(register.project, "triaging")
        )
    if as_json:
        emit_json({"candidate": candidate_json(dismissed)})
        return
    typer.echo(f"Dismissed candidate #{candidate_id}: {dismissed.reason}")
