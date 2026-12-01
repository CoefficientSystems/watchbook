"""``watchbook import``: seed an empty register from a spreadsheet (ADR 5, ADR 9)."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

import typer

from watchbook.cli.output import (
    Exit,
    JsonOption,
    ProjectOption,
    count,
    echo_violation,
    emit_json,
    fail,
    fail_on_problems,
    located,
    person,
    reports_errors,
)
from watchbook.core import errors
from watchbook.io.xlsx_import import (
    DEFAULT_HEADER_ROW,
    Flag,
    ImportFailed,
    ImportInvalid,
    WorkbookImport,
    check_records,
    read_workbook,
)
from watchbook.schema import Project, load_project
from watchbook.store import RegisterNotEmpty, StoreNotFound, open_store, retry_busy
from watchbook.store.sql import SqlStore


@reports_errors()
def import_command(
    file: Annotated[Path, typer.Argument(metavar="FILE", help="The XLSX workbook to import.")],
    sheet: Annotated[
        list[str] | None,
        typer.Option(
            "--sheet",
            metavar="TABLE=SHEET",
            help="Read TABLE from SHEET instead of the sheet named by its label. Repeatable.",
            show_default=False,
        ),
    ] = None,
    header_row: Annotated[
        int, typer.Option("--header-row", min=1, help="The row that holds the headers.")
    ] = DEFAULT_HEADER_ROW,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Check and report, but write nothing.")
    ] = False,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Replace the register's seed, while nobody has changed, proposed or cited "
            "anything since it was seeded.",
        ),
    ] = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Seed an empty register from a spreadsheet, as one logged seed event.

    Each table is read from the sheet named by its label; headers are matched
    to fields by name, ignoring case. Every problem is reported with its sheet,
    row and column, and nothing is written unless the whole workbook imports.
    Values that break the schema are imported as they are and flagged, as
    watchbook lint would flag them. Seeded values carry no claim until evidence
    for them is accepted. After the seed, a spreadsheet's changes come in as
    proposals.

    With --json, data holds: file and store; dry_run and replace, the options
    given; records, the number imported per table; sheets, the sheet each table
    was read from; missing_tables, tables with no sheet; unmapped_sheets, sheets
    no table was read from; skipped_columns, each with sheet, column, header and
    reason (unmapped: its header names no field; derived: computed on read);
    trimmed_cells, the number of cells whose spaces were removed; and lint, the
    values imported although they break the schema, each with code, message,
    rid, field, severity (warnings never count as failures), value (the ID at
    fault, for a link) and the file, line and path of its cell.
    """
    sheets = _sheet_options(sheet or [])
    loaded = load_project(project)
    with _import_failures(as_json):
        result = read_workbook(loaded, file, sheets=sheets, header_row=header_row)
    flags = _dry_run(loaded, result, replace) if dry_run else _seed(loaded, result, replace)
    _report(loaded, result, flags, dry_run=dry_run, replace=replace, as_json=as_json)


def _sheet_options(values: list[str]) -> dict[str, str]:
    sheets: dict[str, str] = {}
    for value in values:
        table, equals, sheet = value.partition("=")
        if not equals or not table.strip() or not sheet.strip():
            raise typer.BadParameter(f"{value!r} isn't TABLE=SHEET", param_hint="--sheet")
        if table.strip() in sheets:
            raise typer.BadParameter(f"{table.strip()!r} is named twice", param_hint="--sheet")
        sheets[table.strip()] = sheet.strip()
    return sheets


@contextmanager
def _import_failures(as_json: bool) -> Iterator[None]:
    """Report a workbook that can't be imported, and exit.

    Problems in the workbook are listed with exit 4; a file or sheet that can't
    be read carries its own code, with exit 1. Project and store errors go to
    reports_errors.
    """
    try:
        yield
    except ImportInvalid as error:
        fail_on_problems(as_json, error.problems, Exit.DATA_INVALID)
    except ImportFailed as error:
        fail(as_json, Exit.ERROR, [{"code": error.code, "message": str(error)}])


def _seed(project: Project, result: WorkbookImport, replace: bool) -> list[Flag]:
    """Seed the register, and validate the seeded records in the same transaction."""
    actor = person(project, "importing")
    # A seed that fails after the store is made leaves it empty, as watchbook init
    # would, and importing again fills it. Removing it instead isn't safe: another
    # import may have seeded it in the meantime.
    with closing(open_store(project, create=True)) as store:
        seed = store.replace_seed if replace else store.seed_records

        def seed_and_check() -> list[Flag]:
            with store.transaction():
                seed(result.records, actor=actor)
                return check_records(project.schema, result, store)

        try:
            return retry_busy(seed_and_check)
        except RegisterNotEmpty as error:
            if replace:
                raise
            raise RegisterNotEmpty(f"{error}{_REPLACE_HINT}") from error


_REPLACE_HINT = "; to import again before anyone builds on the seed, use --replace"


def _dry_run(project: Project, result: WorkbookImport, replace: bool) -> list[Flag]:
    """What a real import would flag, checking what it can without writing.

    It finds the actor, and reads an existing store (never creating one) to
    refuse a register that already has records, as the real import would.
    Whether a seed can be replaced is decided inside the store's write, so a
    dry run with --replace can't confirm it. Validation reads the records it
    checks through a store, so links between the workbook's tables resolve;
    an in-memory store holds just this workbook.
    """
    person(project, "importing")
    if not replace:
        try:
            with closing(open_store(project)) as store:
                # Reads every record to learn whether there is one: fine for the
                # registers docs/store.md sizes (about 20,000 records). The upgrade
                # path is a has_records() on the store: an EXISTS query, like the
                # one the store's own seed check runs.
                if store.search("", include_retired=True):
                    message = "the register already has records, so it can't be seeded"
                    raise RegisterNotEmpty(message + _REPLACE_HINT)
        except StoreNotFound:
            pass  # the real import creates it
    with closing(SqlStore("sqlite://")) as scratch, scratch.transaction():
        scratch.seed_records(result.records, actor="dry run")
        return check_records(project.schema, result, scratch)


def _report(
    project: Project,
    result: WorkbookImport,
    flags: list[Flag],
    *,
    dry_run: bool,
    replace: bool,
    as_json: bool,
) -> None:
    if as_json:
        data: dict[str, Any] = {
            "file": str(result.file),
            "store": project.store_url,
            "dry_run": dry_run,
            "replace": replace,
            "records": result.counts,
            "sheets": result.sheets,
            "missing_tables": result.missing_tables,
            "unmapped_sheets": result.unmapped_sheets,
            "skipped_columns": [asdict(column) for column in result.skipped_columns],
            "trimmed_cells": result.trimmed_cells,
            "lint": [
                asdict(flag.violation)
                | {"file": str(result.file), "line": flag.line, "path": flag.path}
                for flag in flags
            ],
        }
        emit_json(data)
        return
    counts = ", ".join(f"{table} {n}" for table, n in result.counts.items())
    total = sum(result.counts.values())
    if dry_run:
        typer.echo(f"Would import {count(total, 'record')} from {result.file.name}: {counts}")
        if replace:
            typer.echo(
                "Not checked: whether the register's seed can be replaced; the import checks it"
            )
    else:
        typer.echo(
            f"Imported {count(total, 'record')} from {result.file.name} "
            f"into {project.store_url}: {counts}"
        )
    for column in result.skipped_columns:
        why = "derived, so computed on read" if column.reason == "derived" else "no field"
        header = repr(column.header) if column.header else "no header"
        typer.echo(f"Skipped column {column.sheet}!{column.column} ({header}): {why}")
    for name in result.unmapped_sheets:
        typer.echo(f"Ignored sheet {name!r}: no table reads it")
    for table in result.missing_tables:
        typer.echo(f"No sheet for table {table}: it gets no records")
    if result.trimmed_cells:
        typer.echo(f"Trimmed spaces from the ends of {count(result.trimmed_cells, 'cell')}")
    for flag in flags:
        echo_violation(flag.violation, located(result.file, flag.line, flag.path))
    failing = errors([flag.violation for flag in flags])
    if failing:
        imported = "would be imported" if dry_run else "are imported"
        typer.echo(
            f"Flagged {count(len(failing), 'value')} that the schema doesn't accept, listed "
            f"above; flagged values {imported} as they are. Fix them as you would after "
            "watchbook lint."
        )
