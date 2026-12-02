"""Checking a search's field filters, for ``watchbook search`` and the MCP server alike.

A filter that no stored value could match (an unknown or derived field, a
value of the wrong type) is refused rather than answered with an empty list,
which a caller can't tell from "nothing matches". A value of the right type
that breaks the field's other rules (outside the vocab, not a YYYY-MM-DD day,
over max_len) is searched for: seed import, restore and schema changes leave
such values in the register, and lint asks people to find and fix them.
"""

from collections.abc import Mapping

from watchbook.core.refused import Problem, Refused
from watchbook.core.validate import check_value
from watchbook.schema import Schema
from watchbook.schema.codes import ErrorCode
from watchbook.store.interface import JSON, Record, Store


def check_where(schema: Schema, table: str, where: Mapping[str, JSON]) -> None:
    """Refuse filters on ``table`` naming no field or a derived one, or of the wrong type.

    Each filter is a field and one value, as the store's ``list_records`` takes
    it: a list field matches when it holds the value, so the value is one item;
    None matches an empty field. Raises Refused listing every bad filter.
    """
    fields = schema.tables[table].fields
    problems: list[Problem] = []
    for name, value in where.items():
        field = fields.get(name)
        if field is None:
            problems.append(
                Problem("record.unknown_field", f"{table} has no field {name!r}", field=name)
            )
            continue
        if field.derived:
            message = f"{name} is derived: it is computed on read, so no stored record holds it"
            problems.append(Problem("record.derived", message, field=name))
            continue
        if value is None:
            continue
        found: list[tuple[ErrorCode, str]]
        if field.type not in ("multienum", "multilink"):
            found = check_value(schema, field, value)
        elif isinstance(value, str):
            found = check_value(schema, field, [value])
        else:
            found = [("record.wrong_type", f"{value!r} should be one item of the list, as text")]
        problems += [
            Problem(code, f"where {name}: {message}", field=name)
            for code, message in found
            if code == "record.wrong_type"
        ]
    if problems:
        raise Refused(problems)


def find_records(
    store: Store,
    table: str,
    where: Mapping[str, JSON],
    text: str | None = None,
    *,
    include_retired: bool = False,
) -> list[Record]:
    """Records in ``table`` matching every filter and, if given, containing ``text``.

    The filters go to ``list_records`` and the text to ``search``, and a record
    must be in both, so what a filter matches is decided once, by the store.
    """
    found = store.list_records(table, where=where, include_retired=include_retired)
    if text is None:
        return found
    with_text = store.search(text, table=table, include_retired=include_retired)
    rids = {record.rid for record in with_text}
    return [record for record in found if record.rid in rids]
