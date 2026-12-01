"""Record validation: checks a record's values against the schema before a write.

ADR 2 says the loaded schema validates every write, so ``apply_change`` and the
seed import call ``validate_record`` and refuse (or, for import, flag) a record
with any error. Values are checked in the shape the store keeps them (see
watchbook.store.interface): dates as ``YYYY-MM-DD`` strings, lists for multienum
and multilink, and no derived fields.

None, an empty string and an empty list all mean "no value": a missing value
is never type-checked or compared, and only ``required`` objects to it.

Lint matches are warnings, not errors: they are shown to the reviewer and never
block a write (docs/formats.md).
"""

import datetime
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from watchbook.schema import FieldSpec, Schema
from watchbook.schema.codes import ErrorCode
from watchbook.schema.models import did_you_mean
from watchbook.store import Record

Severity = Literal["error", "warning"]

DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class Violation:
    """One way a record breaks the schema. ``field`` is None for the record as a whole.

    ``value`` is the one value at fault when a field holds several: for a link
    problem, the ID it names, so a caller can tell which value of a multilink
    is meant. It is None otherwise.
    """

    code: ErrorCode
    message: str
    rid: str
    field: str | None = None
    severity: Severity = "error"
    value: str | None = None

    def __str__(self) -> str:
        where = f"{self.rid}.{self.field}" if self.field else self.rid
        return f"{where}: {self.message}"


class RecordReader(Protocol):
    """The reads validation needs to resolve links and check unique values. A Store is one."""

    def get(self, rid: str) -> Record | None:
        """The record with this ID, retired or not, or None."""
        ...

    def list_records(self, table: str) -> list[Record]:
        """The table's live records."""
        ...


def has_value(value: object) -> bool:
    """None, an empty string and an empty list all count as no value."""
    return value is not None and value != "" and value != []


def errors(violations: list[Violation]) -> list[Violation]:
    """The violations that refuse a write, leaving out lint warnings."""
    return [violation for violation in violations if violation.severity == "error"]


def validate_record(
    schema: Schema,
    table: str,
    rid: str,
    data: Mapping[str, Any],
    records: RecordReader,
) -> list[Violation]:
    """Every way ``data``, the full data of record ``rid`` in ``table``, breaks the schema.

    ``records`` resolves links and finds other records' unique values; the
    record itself is ignored there, so its stored copy can be passed while it is
    updated. Retired records don't count: a link to one doesn't resolve, and
    their values don't clash with unique ones. Call this inside the transaction
    that writes the record, so nothing can change in between. Raises KeyError
    for a table that isn't in the schema.
    """
    return validate_records(schema, table, [(rid, data)], records)


def validate_records(
    schema: Schema,
    table: str,
    batch: Iterable[tuple[str, Mapping[str, Any]]],
    records: RecordReader,
) -> list[Violation]:
    """Every way each ``(rid, data)`` in ``batch``, all records of ``table``, breaks the schema.

    The checks are validate_record's, with the work they share done once per
    batch: one read of ``table`` for unique values, one lookup per link target,
    and the lint patterns compiled once. The batch's records count as live
    records of ``table`` in place of any stored copies: they may link to each
    other and clash with each other, as a seed import's records do.
    """
    spec = schema.tables[table]
    batch = list(batch)
    in_batch = {rid for rid, _ in batch}
    holders = _unique_holders(table, spec.fields, batch, in_batch, records)
    banned = [(re.compile(rule.pattern), rule.message) for rule in schema.lint.banned]
    targets: dict[str, Record | None] = {}
    found: list[Violation] = []
    for rid, data in batch:
        if schema.table_for_id(rid) != table:
            message = f"ID {rid!r} doesn't fit table {table!r}'s ID pattern {spec.id_pattern!r}"
            found.append(Violation("record.id", message, rid))
        for name in data:
            if name not in spec.fields:
                message = f"{table} has no field {name!r}" + did_you_mean(name, spec.fields)
                found.append(Violation("record.unknown_field", message, rid, name))
        for name, field in spec.fields.items():
            value: Any = data.get(name)
            if not has_value(value):
                if field.required:
                    found.append(Violation("record.required", f"{name} is required", rid, name))
                continue
            if field.derived:
                message = f"{name} is derived: it is computed on read and never stored"
                found.append(Violation("record.derived", message, rid, name))
                continue
            if field.type in ("link", "multilink"):
                bad = _check_link_values(schema, field, value, in_batch, records, targets)
                found += [
                    Violation(code, message, rid, name, value=target)
                    for code, message, target in bad
                ]
                if bad:
                    continue
                problems: list[tuple[ErrorCode, str]] = []
            else:
                problems = check_value(schema, field, value)
            if not problems and field.unique:
                clashes = [other for other in holders[name, value] if other != rid]
                if clashes:
                    message = f"{value!r} is already the {name} of {', '.join(clashes)}"
                    problems = [("record.unique", message)]
            found += [Violation(code, message, rid, name) for code, message in problems]
            # Lint every text value, even one with other problems, so fixing those
            # doesn't reveal a warning that was there all along.
            if field.type in ("text", "longtext") and isinstance(value, str):
                found += [
                    Violation("record.lint", message, rid, name, "warning")
                    for pattern, message in banned
                    if pattern.search(value)
                ]
    return found


def check_value(schema: Schema, field: FieldSpec, value: Any) -> list[tuple[ErrorCode, str]]:
    """What is wrong with one present value of ``field`` on its own, as (code, message) pairs.

    Covers the field's type, ``vocab``, ``max_len`` and, for links, that each ID
    fits the target table's ID pattern. Whether a link resolves, whether a value
    is unique, and lint need the rest of the register: see validate_record.
    """
    match field.type:
        case "text" | "longtext":
            if not isinstance(value, str):
                return [_wrong_type(value, "text")]
            problems: list[tuple[ErrorCode, str]] = []
            # splitlines breaks wherever a line ends, \r, \u2028 and the rest included.
            if field.type == "text" and value.splitlines() != [value]:
                problems.append(("record.line_break", "text is one line; use longtext for more"))
            if field.max_len is not None and len(value) > field.max_len:
                message = f"is {len(value)} characters, more than max_len {field.max_len}"
                problems.append(("record.max_len", message))
            return problems
        case "bool":
            return [] if isinstance(value, bool) else [_wrong_type(value, "true or false")]
        case "date":
            if not isinstance(value, str):
                return [_wrong_type(value, "a date as text, YYYY-MM-DD")]
            return [] if _is_day(value) else [("record.date", f"{value!r} isn't a YYYY-MM-DD day")]
        case "url":
            if not isinstance(value, str):
                return [_wrong_type(value, "a URL")]
            return [] if _is_https(value) else [("record.url", f"{value!r} isn't an https:// URL")]
        case "enum":
            if not isinstance(value, str):
                return [_wrong_type(value, "one of the vocab")]
            return _check_vocab(field, [value])
        case "multienum":
            if not _is_text_list(value):
                return [_wrong_type(value, "a list of vocab values")]
            return _check_vocab(field, value)
        case "link":
            if not isinstance(value, str):
                return [_wrong_type(value, "a record ID")]
            return _check_link_ids(schema, field, [value])
        case "multilink":
            if not _is_text_list(value):
                return [_wrong_type(value, "a list of record IDs")]
            return _check_link_ids(schema, field, value)


def _wrong_type(value: object, expected: str) -> tuple[ErrorCode, str]:
    return "record.wrong_type", f"{value!r} should be {expected}"


def _is_text_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_day(value: str) -> bool:
    # fromisoformat alone also accepts 20261125 and other ISO forms.
    if not DAY.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_https(value: str) -> bool:
    if any(character.isspace() for character in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:  # a malformed IPv6 host, for example
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def _check_vocab(field: FieldSpec, values: list[str]) -> list[tuple[ErrorCode, str]]:
    vocab = field.vocab or []
    return [
        ("record.vocab", f"{value!r} isn't in the vocab" + did_you_mean(value, vocab))
        for value in values
        if value not in vocab
    ]


def _check_link_ids(
    schema: Schema, field: FieldSpec, rids: list[str]
) -> list[tuple[ErrorCode, str]]:
    return [
        ("record.link", f"{rid!r} isn't an ID in table {field.to!r}")
        for rid in rids
        if schema.table_for_id(rid) != field.to
    ]


def _check_link_values(
    schema: Schema,
    field: FieldSpec,
    value: Any,
    in_batch: set[str],
    records: RecordReader,
    targets: dict[str, Record | None],
) -> list[tuple[ErrorCode, str, str | None]]:
    """What is wrong with each value of a link field, as (code, message, the value).

    Each value is checked on its own, its form and then that it names a live
    record, so one bad value never hides another. ``targets`` remembers lookups
    across the batch. A record in the batch, the record itself included, is live
    though it may not be stored yet.
    """
    expected = "a record ID" if field.type == "link" else "a list of record IDs"
    if not (isinstance(value, str) if field.type == "link" else _is_text_list(value)):
        code, message = _wrong_type(value, expected)
        return [(code, message, None)]
    found: list[tuple[ErrorCode, str, str | None]] = []
    for target in [value] if isinstance(value, str) else value:
        if schema.table_for_id(target) != field.to:
            found.append(("record.link", f"{target!r} isn't an ID in table {field.to!r}", target))
            continue
        if target in in_batch:
            continue
        if target not in targets:
            targets[target] = records.get(target)
        record = targets[target]
        if record is None:
            found.append(("record.link", f"{target} doesn't exist", target))
        elif record.retired_at is not None:
            found.append(("record.link", f"{target} is retired", target))
    return found


def _unique_holders(
    table: str,
    fields: Mapping[str, FieldSpec],
    batch: list[tuple[str, Mapping[str, Any]]],
    in_batch: set[str],
    records: RecordReader,
) -> dict[tuple[str, Any], list[str]]:
    """The IDs holding each value of each unique field: the stored records, then the batch.

    Only text is compared: a value of the wrong type is reported as wrong_type
    and clashes with nothing.
    """
    unique = [name for name, field in fields.items() if field.unique]
    holders: dict[tuple[str, Any], list[str]] = defaultdict(list)
    if not unique:
        return holders
    stored = [(r.rid, r.data) for r in records.list_records(table) if r.rid not in in_batch]
    for rid, data in [*stored, *batch]:
        for name in unique:
            value = data.get(name)
            if isinstance(value, str):
                holders[name, value].append(rid)
    return holders
