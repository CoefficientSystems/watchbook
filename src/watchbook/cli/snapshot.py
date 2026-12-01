"""``watchbook snapshot`` and ``watchbook restore``: the register as YAML, and back."""

from collections import Counter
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
    fail_on_problems,
    reports_errors,
)
from watchbook.core import errors
from watchbook.io.snapshot import (
    DEFAULT_FOLDER,
    SnapshotError,
    SnapshotInvalid,
    restore,
    write_snapshot,
)
from watchbook.schema import load_project
from watchbook.store import open_store


@reports_errors()
def snapshot(
    folder: Annotated[
        Path | None,
        typer.Argument(
            metavar="[DIR]",
            help=f"Where to write it. Default: {DEFAULT_FOLDER}/ in the project folder.",
            show_default=False,
        ),
    ] = None,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Write the register's full state as YAML: records, history, proposals and evidence.

    The same state always gives the same files, so a snapshot committed to git
    shows each change as a small diff. Data the schema doesn't name is kept,
    with a warning.
    """
    loaded = load_project(project)
    with _snapshot_failures(as_json), closing(open_store(loaded)) as store:
        written = write_snapshot(loaded, store, folder)
    if as_json:
        emit_json(
            {
                "folder": str(written.folder),
                "records": written.records,
                "warnings": written.warnings,
            }
        )
        return
    for warning in written.warnings:
        typer.echo(f"warning: {warning}", err=True)
    total = sum(written.records.values())
    tables = count(len(written.records), "table")
    typer.echo(f"Wrote {count(total, 'record')} in {tables} to {written.folder}")


@reports_errors()
def restore_command(
    folder: Annotated[Path, typer.Argument(metavar="DIR", help="The snapshot folder.")],
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Rebuild the register's store from a snapshot, history and evidence included.

    The store is created if it is missing; an existing one must be empty. The
    whole snapshot is checked first, and nothing is written if any of it is wrong.
    Records that break the schema as it stands now are restored as they were and
    reported, as watchbook lint reports them.
    """
    loaded = load_project(project)
    with _snapshot_failures(as_json):
        restored = restore(loaded, folder)
    state = restored.state
    records = dict(Counter(record.table for record in state.records))
    counts = {
        "events": len(state.events),
        "proposals": len(state.proposals),
        "reviews": len(state.reviews),
        "sources": len(state.sources),
        "claims": len(state.claims),
    }
    if as_json:
        emit_json(
            {"folder": str(folder.absolute()), "store": loaded.store_url, "records": records}
            | counts
            | {"lint": [asdict(violation) for violation in restored.lint]}
        )
        return
    for violation in restored.lint:
        echo_violation(violation)
    typer.echo(
        f"Restored {count(len(state.records), 'record')} and {count(counts['events'], 'event')} "
        f"from {folder} into {loaded.store_url}"
    )
    failing = errors(restored.lint)
    if failing:
        typer.echo(
            f"{count(len(failing), 'problem')} with the schema as it stands now, listed above; "
            "the records are restored as they were. Fix them as you would after watchbook lint."
        )


@contextmanager
def _snapshot_failures(as_json: bool) -> Iterator[None]:
    """Report a snapshot failure and exit. Store and project errors go to reports_errors.

    A snapshot error carries its own code, so it can't be one entry in a table
    of codes by error class; a broken snapshot lists its problems with exit 4.
    """
    try:
        yield
    except SnapshotInvalid as error:
        fail_on_problems(as_json, error.problems, Exit.DATA_INVALID)
    except SnapshotError as error:
        fail(as_json, Exit.ERROR, [{"code": error.code, "message": str(error)}])
