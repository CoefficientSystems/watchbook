"""``watchbook lint``: report every record that breaks the schema as it stands now."""

from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer

from watchbook.cli.output import (
    Exit,
    JsonOption,
    ProjectOption,
    UnknownTable,
    count,
    echo_violation,
    emit_json,
    reports_errors,
)
from watchbook.core import errors, lint_register
from watchbook.schema import load_project
from watchbook.store import open_store


@reports_errors()
def lint(
    table: Annotated[
        str | None,
        typer.Option("--table", "-t", help="Check only this table, for example frameworks."),
    ] = None,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Check every live record against the schema and report each problem.

    Lint warnings (text that matches a lint.banned pattern) are reported but
    never fail the command; any other problem exits with 3.
    """
    loaded = load_project(project)
    if table is not None and table not in loaded.schema.tables:
        raise UnknownTable(table, loaded.schema.tables)
    with closing(open_store(loaded)) as store:
        counts, violations = lint_register(loaded.schema, store, table)

    failures = len(errors(violations))
    if as_json:
        found = [asdict(violation) for violation in violations]
        if failures:
            emit_json(errors=found)
        else:
            emit_json({"project": loaded.config.name, "records": counts, "warnings": found})
    else:
        for violation in violations:
            echo_violation(violation)
        typer.echo(
            f"{loaded.config.name}: {count(sum(counts.values()), 'record')}, "
            f"{count(failures, 'error')}, {count(len(violations) - failures, 'warning')}"
        )
    if failures:
        raise typer.Exit(Exit.VALIDATION_FAILED)
