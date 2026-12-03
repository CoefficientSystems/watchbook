"""The closed set of error codes, as documented in docs/cli.md.

Agents branch on these codes, so they are part of the CLI contract: add a code
here and in docs/cli.md together (a test checks the two match), and never
rename one. Pydantic's own error types are mapped onto this set by the loader,
so a pydantic upgrade can't change what agents see.
"""

from typing import Literal, get_args

ErrorCode = Literal[
    "project.not_found",
    "project.exists",
    "project.io",
    "project.no_reviewer",
    "schema.unknown_table",
    "schema.unreadable",
    "schema.yaml",
    "schema.duplicate_key",
    "schema.no_files",
    "schema.missing",
    "schema.unknown_key",
    "schema.not_a_mapping",
    "schema.not_a_list",
    "schema.wrong_type",
    "schema.not_allowed",
    "schema.empty",
    "schema.out_of_range",
    "schema.invalid",
    "schema.duplicate_table",
    "schema.name",
    "schema.id_pattern",
    "schema.name_field",
    "schema.label",
    "schema.headers",
    "schema.vocab",
    "schema.to",
    "schema.max_len",
    "schema.unique",
    "schema.derived",
    "schema.pattern",
    "record.id",
    "record.unknown_field",
    "record.derived",
    "record.required",
    "record.wrong_type",
    "record.line_break",
    "record.max_len",
    "record.date",
    "record.url",
    "record.vocab",
    "record.link",
    "record.unique",
    "record.lint",
    "record.not_found",
    "record.retired",
    "record.linked",
    "store.not_found",
    "store.busy",
    "store.format",
    "store.error",
    "store.not_empty",
    "store.conflict",
    "proposal.invalid",
    "proposal.not_found",
    "proposal.not_pending",
    "proposal.stale",
    "evidence.missing",
    "evidence.quote_short",
    "evidence.recorded",
    "review.no_terminal",
    "review.undo",
    "snapshot.not_a_snapshot",
    "snapshot.format",
    "snapshot.invalid",
    "snapshot.integrity",
    "snapshot.io",
    "import.unreadable",
    "import.sheet",
    "import.header",
    "import.id",
    "import.cell",
    "import.link",
    "import.empty",
    "export.io",
    "export.unknown",
    "export.duplicate",
    "export.plugin",
    "export.failed",
    "export.cell",
]

CODES: frozenset[str] = frozenset(get_args(ErrorCode))

REFUSED_INPUT: frozenset[ErrorCode] = frozenset(
    {
        "proposal.invalid",
        "evidence.missing",
        "evidence.quote_short",
        "record.id",
        "record.unknown_field",
        "record.derived",
        "record.required",
        "record.wrong_type",
        "record.line_break",
        "record.max_len",
        "record.date",
        "record.url",
        "record.vocab",
        "record.link",
        "record.unique",
        "record.lint",
    }
)
"""The codes that mean the core refused because its input was wrong (exit 4, docs/cli.md).

Any other refusal, such as a missing record or a stale proposal, exits 1. A
new code is added here, or not, deliberately; a test lists both sides.
"""
