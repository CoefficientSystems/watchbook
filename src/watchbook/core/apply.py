"""apply_change: the only code path that writes a record (ADR 5).

It validates the change against the schema, writes it through the store, which
logs the events itself (ADR 8), and records a claim for each value that came
with evidence, all in one transaction. It runs no rules: derived values are
computed on read. The one other write is the seed import, which the store logs
as a single seed event.

A test (tests/core/test_write_path.py) checks that nothing else in the engine
calls the store's record writes.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from watchbook.core.links import refuse_if_linked
from watchbook.core.refused import Refused
from watchbook.core.register import Register
from watchbook.core.validate import errors, validate_record
from watchbook.core.values import without_empty
from watchbook.store import Record
from watchbook.store.interface import JSON, Confidence


@dataclass(frozen=True)
class ClaimEvidence:
    """The evidence behind one value, to keep as a claim once the value is written.

    ``field`` is None for evidence about the record as a whole (a retire).
    """

    field: str | None
    value: JSON
    url: str
    quote: str
    title: str | None = None
    quote_check: JSON = None
    confidence: Confidence | None = None


def apply_change(
    register: Register,
    *,
    kind: Literal["set", "create", "retire", "unretire"],
    table: str,
    rid: str,
    values: Mapping[str, JSON] | None = None,
    actor: str,
    proposal_id: int | None = None,
    claims: Sequence[ClaimEvidence] = (),
) -> Record:
    """Validate and write one change, and keep its claims, all or nothing. Raises Refused.

    ``set`` writes ``values`` over the record's current data (a value of None,
    "" or [] clears the field); ``create`` makes a record of ``values``;
    ``retire`` retires the record, refusing while live records link to it, and
    does nothing to one already retired; ``unretire`` brings a retired record
    back, and does nothing to a live one. Only the fields changed are validated
    on a set, so a problem the record already had elsewhere never blocks it.
    For the same reason an un-retire is refused only for what bringing the
    record back breaks: a unique value a live record has taken since (ADR 15).
    Its other problems against the schema as it is now are the caller's to
    report, as ``watchbook lint`` reports them.
    """
    store = register.store
    values = dict(values or {})
    with store.transaction():
        if kind == "create":
            data = without_empty(values)
            _validate(register, table, rid, data, None)
            written = store.create_record(table, rid, data, actor=actor, proposal_id=proposal_id)
        else:
            record = store.get(rid)
            if record is None:
                raise Refused.one("record.not_found", f"there is no record {rid}", rid)
            if kind == "retire":
                if record.retired_at is not None:
                    return record
                refuse_if_linked(register, rid)
                written = store.retire_record(
                    rid, expected_version=record.version, actor=actor, proposal_id=proposal_id
                )
            elif kind == "unretire":
                if record.retired_at is None:
                    return record
                found = validate_record(register.schema, record.table, rid, record.data, store)
                taken = [v for v in errors(found) if v.code == "record.unique"]
                if taken:
                    raise Refused.from_violations(taken)
                written = store.unretire_record(
                    rid, expected_version=record.version, actor=actor, proposal_id=proposal_id
                )
            else:
                if record.retired_at is not None:
                    raise Refused.one("record.retired", f"{rid} is retired", rid)
                data = without_empty({**record.data, **values})
                _validate(register, record.table, rid, data, set(values))
                written = store.update_record(
                    rid,
                    data,
                    expected_version=record.version,
                    actor=actor,
                    proposal_id=proposal_id,
                )
        for claim in claims:
            source = store.source_for(claim.url, title=claim.title)
            store.add_claim(
                table=written.table,
                rid=rid,
                field=claim.field,
                value=claim.value,
                source_id=source.id,
                quote=claim.quote,
                quote_check=claim.quote_check,
                confidence=claim.confidence,
                proposal_id=proposal_id,
            )
        return written


def _validate(
    register: Register,
    table: str,
    rid: str,
    data: Mapping[str, JSON],
    changed: set[str] | None,
) -> None:
    found = errors(validate_record(register.schema, table, rid, data, register.store))
    if changed is not None:
        found = [v for v in found if v.field in changed]
    if found:
        raise Refused.from_violations(found)
