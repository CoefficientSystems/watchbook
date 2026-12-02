"""The ``--json`` envelope, exit codes and error reporting every command shares.

With ``--json`` a command prints one object, ``{"ok": ..., "data": ..., "errors": [...]}``.
On failure ``ok`` is false, ``data`` is null and each error has a ``code`` and a
``message`` plus whatever locates it. The contract is docs/cli.md.
"""

import functools
import getpass
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from enum import IntEnum
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from watchbook.core import Refused, Violation
from watchbook.evidence.recorded import RecordedPagesUnreadable
from watchbook.io.xlsx_import import ImportFailed, ImportInvalid
from watchbook.schema import Problem, Project, ProjectNotFoundError, SchemaError
from watchbook.schema.codes import REFUSED_INPUT, ErrorCode
from watchbook.schema.loader import CONFIG_FILE
from watchbook.schema.models import did_you_mean
from watchbook.store import (
    RegisterNotEmpty,
    StoreBusy,
    StoreError,
    StoreFormatError,
    StoreNotFound,
    VersionConflict,
)

JsonOption = Annotated[bool, typer.Option("--json", help="Print one JSON object.")]
ProjectOption = Annotated[
    Path,
    typer.Option("--project", "-p", help=f"The folder that holds {CONFIG_FILE}."),
]


class Exit(IntEnum):
    """Exit codes, as documented in docs/cli.md."""

    OK = 0
    ERROR = 1
    USAGE = 2  # raised by Click for a malformed command; listed so the numbers stay distinct
    VALIDATION_FAILED = 3
    DATA_INVALID = 4  # input data, such as a snapshot, is invalid


def emit_json(data: Any = None, errors: list[dict[str, Any]] | None = None) -> None:
    errors = errors or []
    payload = {"ok": not errors, "data": None if errors else data, "errors": errors}
    typer.echo(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def fail(as_json: bool, code: Exit, errors: list[dict[str, Any]]) -> NoReturn:
    if as_json:
        emit_json(errors=errors)
    else:
        for error in errors:
            typer.echo(error["message"], err=True)
    raise typer.Exit(code)


class UnknownTable(Exception):
    """A command named a table that isn't in the schema."""

    def __init__(self, table: str, tables: Iterable[str]) -> None:
        known = list(tables)
        hint = did_you_mean(table, known)
        super().__init__(f"no table {table!r}{hint}; tables are: {', '.join(known)}")


class NoReviewer(Exception):
    """Nobody to name as the person running a command: no review.reviewer and no OS user name."""


def person(project: Project, doing: str) -> str:
    """Who is running a command: ``review.reviewer``, else the OS user name.

    ``doing`` completes the error message, as in "can't tell who is importing".
    """
    if project.config.review.reviewer is not None:
        return project.config.review.reviewer
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        message = f"can't tell who is {doing}: set review.reviewer in watchbook.yaml"
        raise NoReviewer(message) from None


def refusal_exit(refused: Refused) -> Exit:
    """Exit 4 when the refusal's first code means the input was wrong, else 1."""
    return Exit.DATA_INVALID if refused.code in REFUSED_INPUT else Exit.ERROR


# The errors every command reports with exit code 1, and their codes. A command
# adds its own with reports_errors(also=...). The first match wins, so a
# subclass must come before its base: ProjectNotFoundError is an OSError, and
# every store error is a StoreError, so store.error comes after the others.
ERROR_CODES: dict[type[Exception], ErrorCode] = {
    ProjectNotFoundError: "project.not_found",
    UnknownTable: "schema.unknown_table",
    NoReviewer: "project.no_reviewer",
    RecordedPagesUnreadable: "evidence.recorded",
    StoreNotFound: "store.not_found",
    StoreBusy: "store.busy",
    StoreFormatError: "store.format",
    RegisterNotEmpty: "store.not_empty",
    VersionConflict: "store.conflict",
    StoreError: "store.error",
}


def reports_errors[**P, R](
    also: Mapping[type[Exception], ErrorCode] | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Report a command's errors as docs/cli.md says, so the command can just raise.

    A SchemaError lists its problems and exits with VALIDATION_FAILED; a
    refusal from the core lists its problems and exits with DATA_INVALID when
    the input was wrong, else ERROR; the errors in ERROR_CODES and ``also``
    print their code and exit with ERROR, as does an ImportFailed with its own code.
    """
    codes = {**ERROR_CODES, **(also or {})}

    def decorate(command: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(command)
        def run(*args: P.args, **kwargs: P.kwargs) -> R:
            as_json = bool(kwargs.get("as_json", False))
            try:
                return command(*args, **kwargs)
            except SchemaError as error:
                fail_on_problems(as_json, error.problems)
            except Refused as refused:
                problems = [problem.as_json() for problem in refused.problems]
                fail(as_json, refusal_exit(refused), problems)
            except ImportFailed as error:  # carries its own code
                fail(as_json, Exit.ERROR, [{"code": error.code, "message": str(error)}])
            except ImportInvalid as error:
                fail_on_problems(as_json, error.problems, Exit.DATA_INVALID)
            except tuple(codes) as error:
                code = next(code for kind, code in codes.items() if isinstance(error, kind))
                fail(as_json, Exit.ERROR, [{"code": code, "message": str(error)}])

        return run

    return decorate


def count(n: int, noun: str) -> str:
    """``1 table``, ``2 tables``."""
    return f"{n} {noun}{'' if n == 1 else 's'}"


def fail_on_problems(
    as_json: bool, problems: Iterable[Problem], code: Exit = Exit.VALIDATION_FAILED
) -> NoReturn:
    """Report problems found in files, each with its file and line, and exit with ``code``.

    Config and schema problems exit with VALIDATION_FAILED; a broken snapshot with
    DATA_INVALID.
    """
    if as_json:
        emit_json(errors=[asdict(problem) for problem in problems])
    else:
        for problem in problems:
            typer.echo(_for_people(problem), err=True)
    raise typer.Exit(code)


def _for_people(problem: Problem) -> str:
    """``file:line: path: message``, for people. ``--json`` keeps absolute paths."""
    return f"{located(problem.file, problem.line, problem.path)}: {problem.message}"


def located(file: Path, line: int, path: str = "") -> str:
    """``file:line: path``, with the file relative to the working folder if it's inside it."""
    shown = file.relative_to(Path.cwd()) if file.is_relative_to(Path.cwd()) else file
    return f"{shown}:{line}: {path}" if path else f"{shown}:{line}"


def echo_violation(violation: Violation, where: str | None = None) -> None:
    """Print one schema violation on stderr, marking a lint warning ``warning:``.

    ``where`` places it in a file (see ``located``); without it the violation
    names its record and field, as ``rid.field: message``.
    """
    prefix = "warning: " if violation.severity == "warning" else ""
    text = f"{where}: {prefix}{violation.message}" if where else f"{prefix}{violation}"
    typer.echo(text, err=True)
