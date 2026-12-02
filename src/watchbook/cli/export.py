"""``watchbook export``: the register as the XLSX workbook people share."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer

from watchbook.cli.output import (
    Exit,
    JsonOption,
    ProjectOption,
    count,
    echo_violation,
    emit_json,
    fail,
    reports_errors,
)
from watchbook.io.snapshot import SnapshotError, Written, snapshot_after_export
from watchbook.io.xlsx_export import Exported, ExportFailed, ExportInvalid, write_workbook
from watchbook.schema import load_project
from watchbook.store import open_store


@reports_errors()
def export_command(
    file: Annotated[Path, typer.Argument(metavar="OUT.xlsx", help="The workbook to write.")],
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Write the register's live records to an XLSX workbook, replacing any file there.

    The workbook has a cover sheet (About), one sheet per table and a hidden
    sheet of dropdown values (Lists); docs/formats.md describes it. Derived
    columns are left out until derived rules are supported. Then the snapshot is written, if
    export.snapshot_after_export is on.

    With --json, data holds: file, the workbook written; records, the live
    records written per table; warnings, what was left out or won't import
    back as stored; and snapshot, the folder the snapshot was written to, or
    null when export.snapshot_after_export is off.
    """
    loaded = load_project(project)
    with _export_failures(as_json, file), closing(open_store(loaded)) as store:
        # Two reads, not one transaction, which would hold the write lock while
        # files are written: a change in between leaves the snapshot newer than
        # the workbook, never older.
        exported = write_workbook(loaded, store, file)
        snapshot = snapshot_after_export(loaded, store)
    _report(exported, snapshot, as_json)


@contextmanager
def _export_failures(as_json: bool, file: Path) -> Iterator[None]:
    """Report an export or snapshot failure and exit. Store and project errors go to reports_errors.

    Each of these carries its own code, so it can't be one entry in a table of
    codes by error class.
    """
    try:
        yield
    except ExportInvalid as error:
        if as_json:
            emit_json(errors=[asdict(violation) for violation in error.violations])
        else:
            for violation in error.violations:
                echo_violation(violation)
        raise typer.Exit(Exit.DATA_INVALID) from None
    except ExportFailed as error:
        fail(as_json, Exit.ERROR, [{"code": error.code, "message": str(error)}])
    except SnapshotError as error:
        message = f"wrote {file}, but not the snapshot after it: {error}"
        fail(as_json, Exit.ERROR, [{"code": error.code, "message": message}])


def _report(exported: Exported, snapshot: Written | None, as_json: bool) -> None:
    if as_json:
        emit_json(
            {
                "file": str(exported.file),
                "records": exported.records,
                "warnings": exported.warnings,
                "snapshot": str(snapshot.folder) if snapshot else None,
            }
        )
        return
    for warning in exported.warnings:
        typer.echo(f"warning: {warning}", err=True)
    total = count(sum(exported.records.values()), "record")
    typer.echo(f"Exported {total} to {exported.file}")
    if snapshot is not None:
        typer.echo(f"Wrote the snapshot to {snapshot.folder}")
