"""Lint the register: check every live record against the schema as it stands now.

Writes are validated as they happen (ADR 2), but the schema can change after a
record was written, and the seed import keeps records that fail validation
(flagging them rather than refusing them). This finds every record that breaks
the current schema, with the same checks ``validate_record`` runs before a
write. Retired records are left out: nothing writes them again.

Each table is validated as one batch, against the register read into memory
once. A register within the store's capacity (about 20,000 records,
docs/store.md) takes a few tens of megabytes.
"""

from typing import Protocol

from watchbook.core.validate import Violation, validate_records
from watchbook.schema import Schema
from watchbook.store import Record


class TableReader(Protocol):
    """The one read lint makes of each table. A Store is one."""

    def list_records(self, table: str, *, include_retired: bool = False) -> list[Record]: ...


def lint_register(
    schema: Schema, records: TableReader, table: str | None = None
) -> tuple[dict[str, int], list[Violation]]:
    """How many live records each table holds, and every violation among them.

    Checks only ``table`` if one is given. Raises KeyError for a table that
    isn't in the schema.
    """
    if table is None:
        tables = list(schema.tables)
    elif table in schema.tables:
        tables = [table]
    else:
        raise KeyError(table)
    register = _Register(schema, records)
    counts: dict[str, int] = {}
    found: list[Violation] = []
    for name in tables:
        live = register.list_records(name)
        counts[name] = len(live)
        found += validate_records(schema, name, [(r.rid, r.data) for r in live], register)
    return counts, found


class _Register:
    """Every record, from one read of each table."""

    def __init__(self, schema: Schema, records: TableReader) -> None:
        self._by_id: dict[str, Record] = {}
        self._live: dict[str, list[Record]] = {}
        for table in schema.tables:
            live = self._live[table] = []
            for record in records.list_records(table, include_retired=True):
                self._by_id[record.rid] = record
                if record.retired_at is None:
                    live.append(record)

    def get(self, rid: str) -> Record | None:
        return self._by_id.get(rid)

    def list_records(self, table: str) -> list[Record]:
        return self._live[table]
