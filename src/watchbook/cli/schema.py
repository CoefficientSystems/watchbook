"""``watchbook schema``: check the project's schema and show a table."""

from pathlib import Path
from typing import Annotated, Any

import typer

from watchbook.cli.output import (
    JsonOption,
    ProjectOption,
    UnknownTable,
    count,
    emit_json,
    reports_errors,
)
from watchbook.schema import load_project

# The rules module is only named in the config for now: nothing imports it, so
# a missing or broken module isn't caught. Say so rather than pass silently.
RULES_NOT_LOADED = (
    "rules: the module isn't loaded until derived rules are supported, so derived "
    "fields aren't computed and export leaves them out"
)

app = typer.Typer(
    help="Check the schema and show its tables.", no_args_is_help=True, rich_markup_mode=None
)


@app.command()
@reports_errors()
def check(project: ProjectOption = Path("."), as_json: JsonOption = False) -> None:
    """Check watchbook.yaml and every schema file, reporting each problem's file and line.

    Problems are reported a layer at a time (config, schema files, rules across
    tables), so fixing one layer may reveal problems in the next. A config that
    names a rules module gets a warning: it isn't loaded until derived rules
    are supported.

    With --json, data holds: project; schema_files, the files read; tables, the
    number of fields in each table; and warnings.
    """
    loaded = load_project(project)
    tables = {name: len(table.fields) for name, table in loaded.schema.tables.items()}
    warnings = [RULES_NOT_LOADED] if loaded.config.rules is not None else []
    if as_json:
        files = [str(path) for path in loaded.schema_files]
        emit_json(
            {
                "project": loaded.config.name,
                "schema_files": files,
                "tables": tables,
                "warnings": warnings,
            }
        )
        return
    files = len(loaded.schema_files)
    typer.echo(
        f"{loaded.config.name}: schema OK, {count(len(tables), 'table')} "
        f"in {count(files, 'schema file')}"
    )
    for warning in warnings:
        typer.echo(f"warning: {warning}", err=True)


@app.command()
@reports_errors()
def show(
    table: Annotated[
        str, typer.Argument(metavar="TABLE", help="The table's name, for example frameworks.")
    ],
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Show a table's ID pattern and fields."""
    loaded = load_project(project)
    spec = loaded.schema.tables.get(table)
    if spec is None:
        raise UnknownTable(table, loaded.schema.tables)
    if as_json:
        emit_json({"table": table, **spec.model_dump(mode="json", exclude_none=True)})
        return
    typer.echo(f"{table} ({spec.label}): IDs {spec.id_pattern}, named by {spec.name_field}")
    typer.echo(spec.description)
    for name, field in spec.fields.items():
        typer.echo(f"  {name}: {_describe(field.model_dump(exclude_none=True))}")
        typer.echo(f"      {field.description}")


def _describe(field: dict[str, Any]) -> str:
    parts = [field.pop("type")]
    if "to" in field:
        parts[0] += f" -> {field.pop('to')}"
    field.pop("description", None)
    for key, value in field.items():
        if value is True:
            parts.append(key)
        elif value not in (False, []):
            parts.append(f"{key}={', '.join(value) if isinstance(value, list) else value}")
    return ", ".join(parts)
