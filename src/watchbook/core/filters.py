"""Checking a search's field filters, for ``watchbook search`` and the MCP server alike.

A filter that no stored value could match (a word outside the vocab, a date
that isn't YYYY-MM-DD, a derived field) is refused rather than answered with
an empty list, which a caller can't tell from "nothing matches".
"""

from collections.abc import Mapping

from watchbook.core.refused import Problem, Refused
from watchbook.core.validate import check_value
from watchbook.schema import Schema
from watchbook.schema.codes import ErrorCode
from watchbook.store.interface import JSON


def check_where(schema: Schema, table: str, where: Mapping[str, JSON]) -> None:
    """Refuse filters on ``table`` that name no field or hold a value the field can't hold.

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
            Problem(code, f"where {name}: {message}", field=name) for code, message in found
        ]
    if problems:
        raise Refused(problems)
