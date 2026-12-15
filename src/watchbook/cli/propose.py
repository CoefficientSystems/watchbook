"""Proposing: ``propose set|create|retire``, ``propose --jsonl``, ``evidence recheck``, ``undo``.

Proposing is open to agents and people alike: it only adds proposals, which a
person then reviews (ADR 5). Every command is a thin wrapper over
watchbook.core.proposals.
"""

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

import typer

from watchbook.cli.output import JsonOption, ProjectOption, count, emit_json, person, reports_errors
from watchbook.cli.records import open_register, summary_line
from watchbook.core import (
    Draft,
    Evidence,
    Problem,
    Refused,
    draft_from_json,
    parse_value,
    propose,
    propose_many,
    propose_undo,
    recheck,
)
from watchbook.core.proposals import CONFIDENCES
from watchbook.core.shapes import dry_run_proposal_json, proposal_json
from watchbook.store import Proposal
from watchbook.store.interface import Confidence, Origin

SURFACE: Origin = "cli"
"""The origin of every proposal made here: the engine sets it, not the proposer (ADR 10)."""

app = typer.Typer(
    rich_markup_mode=None,
    invoke_without_command=True,
    no_args_is_help=False,
)

UrlOption = Annotated[
    str | None, typer.Option("--url", help="The page the evidence is on (http:// or https://).")
]
QuoteOption = Annotated[
    str | None,
    typer.Option("--quote", help="Words copied exactly from the page, at least 16 characters."),
]
TitleOption = Annotated[str | None, typer.Option("--title", help="The page's title, if known.")]
ConfidenceOption = Annotated[
    str | None,
    typer.Option(
        "--confidence", metavar="LEVEL", help="high, medium or low; shown to the reviewer."
    ),
]
ReasonOption = Annotated[str, typer.Option("--reason", help="Why the change is right, briefly.")]
RunOption = Annotated[
    str | None, typer.Option("--run", help="A name grouping proposals made together.")
]
NoteOption = Annotated[str, typer.Option("--note", help="A note for the reviewer.")]
DryRunOption = Annotated[
    bool,
    typer.Option(
        "--dry-run", help="Check everything, the quote too, and report, but store nothing."
    ),
]


@app.callback()
def propose_group(
    ctx: typer.Context,
    jsonl: Annotated[
        Path | None,
        typer.Option(
            "--jsonl",
            metavar="FILE",
            help="Propose every line of a JSON Lines file, or of stdin with -. All or none.",
        ),
    ] = None,
    dry_run: DryRunOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Propose a change for a person to review: set a field, create a record or retire one.

    A checkable field needs evidence: the URL of a page and a quote copied word
    for word from it. Watchbook fetches the page and checks the quote is there
    (verified, not_found or fetch_failed); the result is kept with the
    proposal either way.

    With --jsonl, each line is one proposal as a JSON object (docs/cli.md has
    the shape). Every line is checked first; if any is wrong, none is stored
    and each problem is reported with its line.

    With --dry-run, every check runs, the quote check too, and nothing is
    stored: the report shows each proposal as it would be stored, without an
    ID (id is null with --json, and data has dry_run true).
    """
    if ctx.invoked_subcommand is not None:
        if jsonl is not None:
            raise typer.BadParameter("use --jsonl on its own, without a subcommand")
        if as_json or dry_run or project != Path("."):
            # The subcommand has its own --json, --dry-run and --project; these would be ignored.
            raise typer.BadParameter(
                "put --json, --dry-run and --project after the subcommand, as in "
                f"`watchbook propose {ctx.invoked_subcommand} ... --json`"
            )
        return
    if jsonl is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()
    _propose_jsonl(jsonl, project=project, as_json=as_json, dry_run=dry_run)


@reports_errors()
def _propose_jsonl(jsonl: Path, *, project: Path, as_json: bool, dry_run: bool) -> None:
    text = sys.stdin.read() if str(jsonl) == "-" else _read(jsonl)
    drafts: list[Draft] = []
    problems: list[Problem] = []
    # Split on line feeds only: JSON allows U+2028, U+2029 and U+0085 inside a string.
    for line, raw in enumerate(text.split("\n"), start=1):
        raw = raw.removesuffix("\r")
        if not raw.strip():
            continue
        try:
            drafts.append(draft_from_json(json.loads(raw)))
        except json.JSONDecodeError as error:
            message = f"line {line}: not valid JSON ({error.msg})"
            problems.append(Problem("proposal.invalid", message, line=line))
        except Refused as refused:
            problems += refused.at_line(line).problems
    if problems:
        raise Refused(problems)
    if not drafts:
        raise Refused.one("proposal.invalid", "the input holds no proposals")
    with open_register(project) as register:
        made = propose_many(register, drafts, origin=SURFACE, dry_run=dry_run)
    report(made, as_json, dry_run)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise Refused.one("proposal.invalid", f"can't read {path}: {error}") from None


@app.command("set", short_help="Propose setting one field of a record.")
@reports_errors()
def propose_set(
    rid: Annotated[str, typer.Argument(metavar="ID", help="The record, for example F001.")],
    field: Annotated[str, typer.Argument(help="The field to set, for example status.")],
    value: Annotated[
        str,
        typer.Argument(
            help="The new value. true or false for a bool; comma-separated for a list; "
            "an empty string clears the field."
        ),
    ],
    url: UrlOption = None,
    quote: QuoteOption = None,
    title: TitleOption = None,
    confidence: ConfidenceOption = None,
    reason: ReasonOption = "",
    run: RunOption = None,
    note: NoteOption = "",
    dry_run: DryRunOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Propose setting one field of a record.

    With --json, data holds proposals: the one proposal made, as
    `watchbook proposals` gives it but without bulk.
    """
    with open_register(project) as register:
        record = register.store.get(rid)
        table = record.table if record else None
        parsed = parse_value(register, table, field, value) if table else value
        draft = Draft(
            kind="set",
            rid=rid,
            field=field,
            value=parsed,
            evidence=_evidence(url, quote, title),
            confidence=parse_confidence(confidence),
            reason=reason,
            run=run,
            note=note,
        )
        made = propose(register, draft, origin=SURFACE, dry_run=dry_run)
    report([made], as_json, dry_run)


@app.command("create", short_help="Propose a new record.")
@reports_errors()
def propose_create(
    table: Annotated[str, typer.Argument(help="The table, for example licences.")],
    values: Annotated[
        list[str] | None,
        typer.Option(
            "--set",
            metavar="FIELD=VALUE",
            help="A field of the new record. Repeat for each field.",
        ),
    ] = None,
    evidence: Annotated[
        list[str] | None,
        typer.Option(
            "--evidence",
            metavar="FIELD=URL QUOTE",
            help="Evidence for one field: --evidence 'name=https://... The quote'. "
            "The URL ends at the first space. Repeat for each checkable field.",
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
    """Propose a new record. Watchbook gives it the next free ID unless --id names one.

    With --json, data holds proposals: the one proposal made, whose rid is the
    new record's ID.
    """
    with open_register(project) as register:
        known = table in register.schema.tables
        fields: dict[str, Any] = {}
        for item in values or []:
            name, equals, text = item.partition("=")
            if not equals:
                raise Refused.one("proposal.invalid", f"--set {item!r} isn't FIELD=VALUE")
            name = name.strip()
            fields[name] = parse_value(register, table, name, text) if known else text
        by_field: dict[str, Evidence] = {}
        for item in evidence or []:
            name, equals, rest = item.partition("=")
            url, _, quote = rest.strip().partition(" ")
            if not equals or not url:
                message = f"--evidence {item!r} isn't FIELD=URL QUOTE"
                raise Refused.one("proposal.invalid", message)
            by_field[name.strip()] = Evidence(url, quote.strip())
        draft = Draft(
            kind="create",
            table=table,
            rid=rid,
            fields=fields,
            evidence_by_field=by_field or None,
            confidence=parse_confidence(confidence),
            reason=reason,
            run=run,
            note=note,
        )
        made = propose(register, draft, origin=SURFACE, dry_run=dry_run)
    report([made], as_json, dry_run)


@app.command("retire", short_help="Propose retiring a record.")
@reports_errors()
def propose_retire(
    rid: Annotated[
        str, typer.Argument(metavar="ID", help="The record to retire, for example F007.")
    ],
    url: UrlOption = None,
    quote: QuoteOption = None,
    title: TitleOption = None,
    confidence: ConfidenceOption = None,
    reason: ReasonOption = "",
    run: RunOption = None,
    note: NoteOption = "",
    dry_run: DryRunOption = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Propose retiring a record: it is kept, but left out of lists, search and the export.

    Refused while live records link to it (record.linked). With --json, data
    holds proposals: the one proposal made.
    """
    with open_register(project) as register:
        draft = Draft(
            kind="retire",
            rid=rid,
            evidence=_evidence(url, quote, title),
            confidence=parse_confidence(confidence),
            reason=reason,
            run=run,
            note=note,
        )
        made = propose(register, draft, origin=SURFACE, dry_run=dry_run)
    report([made], as_json, dry_run)


def _evidence(url: str | None, quote: str | None, title: str | None) -> Evidence | None:
    if url is None and quote is None:
        return None
    return Evidence(url or "", quote or "", title)


def parse_confidence(value: str | None) -> Confidence | None:
    if value is not None and value not in CONFIDENCES:
        message = f"--confidence {value!r} isn't high, medium or low"
        raise Refused.one("proposal.invalid", message)
    return value  # pyright: ignore[reportReturnType]


def report(
    made: list[Proposal],
    as_json: bool,
    dry_run: bool = False,
    also: Mapping[str, Any] | None = None,
) -> None:
    """Report proposals made, or that a dry run would make. ``also`` adds keys to --json's data."""
    if as_json:
        if dry_run:
            shown = [dry_run_proposal_json(p) for p in made]
            emit_json({"dry_run": True, "proposals": shown, **(also or {})})
        else:
            emit_json({"proposals": [proposal_json(p) for p in made], **(also or {})})
        return
    for proposal in made:
        line = summary_line(proposal)
        # A dry run keeps nothing, so its proposal has no ID to show.
        typer.echo(f"(dry run) {line.partition(' ')[2]}" if dry_run else line)
        check = proposal.quote_check or {}
        if check.get("result") in ("verified", "not_required", None):
            continue
        if proposal.kind == "create":
            # A create's reasons are per field; the overall result has none of its own.
            for name, result in (check.get("fields") or {}).items():
                if result["result"] != "verified":
                    typer.echo(f"    {name}: {result['result']}: {result.get('reason', '')}")
        else:
            typer.echo(f"    quote check: {check['result']}: {check.get('reason', '')}")
    if dry_run:
        typer.echo(f"Dry run: would propose {count(len(made), 'change')}; nothing stored.")
    else:
        typer.echo(f"Proposed {count(len(made), 'change')} for review.")


evidence_app = typer.Typer(
    help="The evidence behind proposals: the quote check.", rich_markup_mode=None
)


@evidence_app.command("recheck")
@reports_errors()
def evidence_recheck(
    ids: Annotated[
        list[int] | None,
        typer.Argument(
            metavar="[ID]...", help="Proposals to recheck; every pending one by default."
        ),
    ] = None,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Fetch the pages again and rerun the quote check for pending proposals.

    With --json, data holds rechecked: each with its proposal, before and
    after (the quote-check results).
    """
    with open_register(project) as register:
        done = recheck(register, ids)
    if as_json:
        emit_json(
            {
                "rechecked": [
                    {
                        "proposal": r.proposal.id,
                        "before": r.before,
                        "after": r.after,
                        "timed_out": r.timed_out,
                    }
                    for r in done
                ]
            }
        )
        return
    for result in done:
        change = (
            result.after if result.before == result.after else f"{result.before} -> {result.after}"
        )
        if result.timed_out and result.before == result.after:
            change += " (not fetched in time; kept)"
        elif result.timed_out:
            change += " (a page not fetched in time kept its earlier result)"
        typer.echo(f"#{result.proposal.id} {change}")
    typer.echo(f"Rechecked {count(len(done), 'proposal')}.")


@reports_errors()
def undo(
    proposal_id: Annotated[
        int, typer.Argument(metavar="ID", help="The accepted proposal to undo.")
    ],
    reason: ReasonOption = "",
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Propose undoing an accepted change. The undo is a proposal, reviewed like any other.

    Only an accepted set can be undone, and only while its field still holds
    the accepted value. With --json, data holds proposals: the undo proposal.
    """
    with open_register(project) as register:
        made = propose_undo(
            register, proposal_id, by=person(register.project, "undoing"), reason=reason
        )
    report([made], as_json)
