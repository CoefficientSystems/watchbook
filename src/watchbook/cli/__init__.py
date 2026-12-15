"""Command-line interface. Every command will offer ``--json`` for agents."""

from typing import Annotated, Any

import typer
from typer.core import TyperGroup

from watchbook import __version__
from watchbook.cli import (
    export,
    importer,
    inbox,
    init,
    lint,
    mcp,
    propose,
    records,
    review,
    schema,
    serve,
    skills,
    snapshot,
)


class _InOrder(TyperGroup):
    """Lists commands in the order they are registered below, groups among them.

    Typer would list every single command before any group, which scatters
    ``propose``, ``evidence`` and ``schema`` to the end of ``watchbook --help``.
    """

    def list_commands(self, ctx: Any) -> list[str]:
        known = super().list_commands(ctx)
        return [name for name in ORDER if name in known] + [n for n in known if n not in ORDER]


# The order of `watchbook --help`: read, propose, decide, then data in and out.
ORDER = [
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

app = typer.Typer(
    cls=_InOrder,
    name="watchbook",
    help="Living research registers: agents propose, people accept.",
    invoke_without_command=True,
    add_completion=False,
    # Click's plain layout: no boxes and no <bool> after flags, so help and usage
    # errors read cleanly in a terminal, a log or an agent's transcript.
    rich_markup_mode=None,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"watchbook {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    """Living research registers: agents propose, people accept."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


# Read the register. Each short_help is the one line `watchbook --help` shows.
app.command("search", short_help="List a table's records, filtered.")(records.search)
app.command("get", short_help="Show one record, its claims and links.")(records.get)
app.command("proposals", short_help="List proposals and their quote checks.")(records.proposals)
app.command("history", short_help="Show a record's changes and evidence.")(records.history_command)
app.command("spot-checks", short_help="Report agreement on spot-checks.")(records.spot_checks)
app.command("lint", short_help="Check every record against the schema.")(lint.lint)
app.add_typer(schema.app, name="schema", short_help="Check the schema and show its tables.")
# Propose changes (agents and people).
app.add_typer(propose.app, name="propose", short_help="Propose a change for a person to review.")
app.add_typer(
    propose.evidence_app, name="evidence", short_help="Recheck the quotes behind proposals."
)
app.command("undo", short_help="Propose undoing an accepted change.")(propose.undo)
app.add_typer(inbox.app, name="inbox", short_help="Triage what source adapters found.")
# Decide (people only).
app.command("review", short_help="Review pending proposals (people only).")(review.review_command)
app.command("accept", short_help="Accept a proposal (people only).")(review.accept_command)
app.command("reject", short_help="Reject a proposal (people only).")(review.reject_command)
# Data in and out, and setting up.
app.command("import", short_help="Seed an empty register from XLSX.")(importer.import_command)
app.command("export", short_help="Write the register to an XLSX workbook.")(export.export_command)
app.command("snapshot", short_help="Write the full state as YAML.")(snapshot.snapshot)
app.command("restore", short_help="Rebuild the store from a snapshot.")(snapshot.restore_command)
app.command("serve", short_help="Run the review UI and MCP server locally.")(serve.serve)
app.command("mcp", short_help="Run the MCP server for chat agents.")(mcp.mcp)
app.command("init", short_help="Start a project: config, schema, store.")(init.init)
app.add_typer(skills.app, name="skills", short_help="Install the agent skills in a project.")
