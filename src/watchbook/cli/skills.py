"""``watchbook skills install``: copy the bundled agent skills into a project."""

from pathlib import Path
from typing import Annotated

import typer

from watchbook.cli.output import JsonOption, ProjectOption, emit_json, reports_errors
from watchbook.init import install_skills

app = typer.Typer(help="The agent skills bundled with Watchbook.", rich_markup_mode=None)


@app.command("install")
@reports_errors(also={OSError: "project.io"})
def install(
    force: Annotated[
        bool,
        typer.Option("--force", help="Replace skills that differ from this version's."),
    ] = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Copy the bundled skills into .claude/skills/, one folder each.

    Adds any that are missing. A skill that differs from this version's, after
    an upgrade or because someone edited it, is kept unless --force. With
    --json, data holds written and kept, the SKILL.md files in each case.
    """
    folder = project.resolve()
    written, kept = install_skills(folder, force)
    if as_json:
        emit_json({"written": [str(p) for p in written], "kept": [str(p) for p in kept]})
        return
    for path in written:
        typer.echo(f"wrote {path.relative_to(folder)}")
    for path in kept:
        typer.echo(f"kept {path.relative_to(folder)}: it differs from this version's")
    if kept:
        typer.echo("--force replaces the kept skills.")
    elif not written:
        typer.echo("The skills are up to date.")
