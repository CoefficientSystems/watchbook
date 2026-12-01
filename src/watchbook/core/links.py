"""Links between records: which live records link to a given ID.

The same query answers two questions: the back-links shown when a record is
read, and whether a record can be retired (a retire is refused while live
records still link to it, with ``record.linked``).
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from watchbook.core.refused import Refused
from watchbook.schema import Schema
from watchbook.store import Store

if TYPE_CHECKING:
    from watchbook.core.register import Register


@dataclass(frozen=True)
class Link:
    """Record ``rid`` links to the target through its field ``field``."""

    rid: str
    field: str

    def __str__(self) -> str:
        return f"{self.rid}.{self.field}"


def linking_to(schema: Schema, store: Store, rid: str) -> list[Link]:
    """Every live record that links to ``rid``, with the field it links through.

    A record's links to itself don't count. Records come in table order, then
    the order they were created, and fields in schema order.
    """
    target = schema.table_for_id(rid)
    if target is None:
        return []
    found: list[Link] = []
    for table, spec in schema.tables.items():
        fields = [
            name
            for name, field in spec.fields.items()
            if field.type in ("link", "multilink") and field.to == target
        ]
        if not fields:
            continue
        for record in store.list_records(table):
            if record.rid == rid:
                continue
            for name in fields:
                value = record.data.get(name)
                if value == rid or (isinstance(value, list) and rid in value):
                    found.append(Link(record.rid, name))
    return found


def refuse_if_linked(register: "Register", rid: str) -> None:
    """Refuse with ``record.linked`` while live records link to ``rid``, listing each."""
    links = linking_to(register.schema, register.store, rid)
    if links:
        listed = ", ".join(str(link) for link in links)
        raise Refused.one(
            "record.linked", f"{rid} can't be retired while live records link to it: {listed}", rid
        )
