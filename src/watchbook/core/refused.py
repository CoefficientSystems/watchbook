"""Refused: the one error the core raises when it won't do what it was asked.

It carries one or more errors, each with a code from the closed list in
watchbook.schema.codes, so the CLI and MCP can report them as docs/cli.md says
without knowing which part of the core refused.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from watchbook.core.validate import Violation
from watchbook.schema.codes import ErrorCode
from watchbook.store.interface import (
    RegisterNotEmpty,
    StoreBusy,
    StoreError,
    StoreFormatError,
    StoreNotFound,
    VersionConflict,
)

# The store's errors and their codes, for the CLI and MCP alike (docs/cli.md).
# The first match wins, so a subclass comes before its base: store.error is last.
STORE_ERROR_CODES: dict[type[StoreError], ErrorCode] = {
    StoreNotFound: "store.not_found",
    StoreBusy: "store.busy",
    StoreFormatError: "store.format",
    RegisterNotEmpty: "store.not_empty",
    VersionConflict: "store.conflict",
    StoreError: "store.error",
}


def store_error_code(error: StoreError) -> ErrorCode:
    """The code a store error is reported with."""
    return next(code for kind, code in STORE_ERROR_CODES.items() if isinstance(error, kind))


@dataclass(frozen=True)
class Problem:
    """One reason for a refusal. ``rid``, ``field`` and ``line`` locate it when they apply.

    ``line`` is the line of a JSONL batch, counting from 1.
    """

    code: ErrorCode
    message: str
    rid: str | None = None
    field: str | None = None
    line: int | None = None

    def as_json(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


class Refused(Exception):
    """The core refused to propose, decide or apply something, for the reasons in ``problems``."""

    def __init__(self, problems: Iterable[Problem]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(problem.message for problem in self.problems))

    @property
    def code(self) -> ErrorCode:
        """The first problem's code, which is the one that decides the exit code."""
        return self.problems[0].code

    @classmethod
    def one(
        cls, code: ErrorCode, message: str, rid: str | None = None, field: str | None = None
    ) -> "Refused":
        return cls([Problem(code, message, rid, field)])

    @classmethod
    def from_violations(cls, violations: Iterable[Violation]) -> "Refused":
        return cls(Problem(v.code, str(v), v.rid, v.field) for v in violations)

    def at_line(self, line: int) -> "Refused":
        """The same refusal, with every problem located at ``line`` of a JSONL batch."""
        return Refused(
            Problem(p.code, f"line {line}: {p.message}", p.rid, p.field, line)
            for p in self.problems
        )
