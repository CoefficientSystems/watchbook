"""``watchbook init``: start a new project, the way ``uv init`` starts a pyproject.toml."""

from pathlib import Path
from typing import Annotated

import typer

from watchbook.cli.output import JsonOption, emit_json, reports_errors
from watchbook.init import ProjectExistsError, init_project


@reports_errors(also={ProjectExistsError: "project.exists", OSError: "project.io"})
def init(
    folder: Annotated[
        Path,
        typer.Argument(
            metavar="[DIR]", help="The project folder, made if missing. Default: this folder."
        ),
    ] = Path("."),
    name: Annotated[
        str | None,
        typer.Option("--name", help="The register's name. Default: the folder's name."),
    ] = None,
    from_xlsx: Annotated[
        Path | None,
        typer.Option(
            "--from-xlsx",
            metavar="FILE",
            help="Draft the schema from this workbook's sheets and headers.",
        ),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """Write watchbook.yaml, a placeholder schema, .mcp.json and the skills; create the store.

    With --from-xlsx, the schema is a draft read from the workbook: a table per
    sheet and a field per header, with types guessed from the cells.

    The skills go in .claude/skills/, one folder each. Refuses a folder that
    already has a watchbook.yaml, and never overwrites a file. If a step fails,
    everything init made is removed again.
    """
    folder = folder.resolve()
    name = folder.name if name is None else name
    if not name.strip():
        raise typer.BadParameter("the project needs a name", param_hint="'--name'")
    project, made = init_project(folder, name, from_xlsx)
    if as_json:
        emit_json({"project": name, "folder": str(folder), "created": [str(p) for p in made]})
        return
    typer.echo(f"Initialised {name} in {folder}")
    for path in made:
        typer.echo(f"  created {path.relative_to(project.root)}")
