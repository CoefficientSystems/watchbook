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
        typer.Option(
            "--force",
            help="Replace skills that differ from this version's, overwriting any edits.",
        ),
    ] = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Copy the bundled skills into .claude/skills/, one folder each.

    Adds any that are missing. A skill that differs from this version's, after
    an upgrade or because someone edited it, is kept unless --force, which
    overwrites it, edits and all. A skill with a symbolic link on
    its path is never written. With --json, data holds written, replaced,
    kept and linked, the SKILL.md files in each case.
    """
    folder = project.resolve()
    copied = install_skills(folder, force)
    if as_json:
        emit_json({name: [str(p) for p in paths] for name, paths in copied._asdict().items()})
        return
    for path in copied.written:
        typer.echo(f"wrote {path.relative_to(folder)}")
    for path in copied.replaced:
        typer.echo(f"replaced {path.relative_to(folder)}")
    for path in copied.kept:
        typer.echo(f"kept {path.relative_to(folder)}: it differs from this version's")
    for path in copied.linked:
        typer.echo(f"kept {path.relative_to(folder)}: a symbolic link is on its path")
    if copied.kept:
        typer.echo("--force replaces the skills kept because they differ.")
    elif not any(copied):
        typer.echo("The skills are up to date.")
