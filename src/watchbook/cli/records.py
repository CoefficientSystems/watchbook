"""Reading the register: ``search``, ``get``, ``proposals`` and ``history``.

These only read, so agents and people use them alike. Each command is a thin
wrapper over watchbook.core and the store; the JSON shapes are in
watchbook.core.shapes and docs/cli.md.
"""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, get_args

import typer

from watchbook.cli.output import (
    JsonOption,
    ProjectOption,
    UnknownTable,
    count,
    emit_json,
    reports_errors,
)
from watchbook.core import (
    Refused,
    Register,
    history,
    linking_to,
    parse_value,
    spot_check_report,
)
from watchbook.core.shapes import claim_json, link_json, proposal_json, record_json, when
from watchbook.core.values import same_value
from watchbook.evidence.recorded import recorded_transport
from watchbook.schema import load_project
from watchbook.store import Proposal, open_store
from watchbook.store.interface import ProposalStatus
from watchbook.store.sql import DEFAULT_BUSY_TIMEOUT

RECORDED_PAGES = "WATCHBOOK_RECORDED_PAGES"
"""Names a recorded pages manifest for the quote check to read instead of the network."""

STATUSES: tuple[ProposalStatus, ...] = get_args(ProposalStatus)  # pending first


@contextmanager
def open_register(
    project: Path, *, busy_timeout: float = DEFAULT_BUSY_TIMEOUT
) -> Iterator[Register]:
    """The project in ``project`` and its existing store, closed afterwards.

    When ``WATCHBOOK_RECORDED_PAGES`` names a recorded pages manifest, the
    quote check reads those pages instead of the network (tests and offline
    demos; docs/cli.md).
    """
    loaded = load_project(project)
    recorded = os.environ.get(RECORDED_PAGES)
    transport = recorded_transport(Path(recorded)) if recorded else None
    store = open_store(loaded, busy_timeout=busy_timeout)
    try:
        yield Register(loaded, store, transport=transport)
    finally:
        store.close()


@reports_errors()
def search(
    table: Annotated[str, typer.Argument(help="The table to search, for example frameworks.")],
    where: Annotated[
        list[str] | None,
        typer.Option(
            "--where",
            "-w",
            metavar="FIELD=VALUE",
            help="Only records whose FIELD holds VALUE (a list field holds it among others). "
            "Repeat for more.",
        ),
    ] = None,
    text: Annotated[
        str | None,
        typer.Option("--text", "-t", help="Only records with this text in a value or ID."),
    ] = None,
    retired: Annotated[bool, typer.Option("--retired", help="Include retired records.")] = False,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """List the records in a table, filtered by field values or text.

    With --json, data holds records: each with its id, table, data, version,
    retired and updated_at.
    """
    with open_register(project) as register:
        if table not in register.schema.tables:
            raise UnknownTable(table, register.schema.tables)
        filters = _filters(register, table, where or [])
        store = register.store
        if text is not None:
            found = store.search(text, table=table, include_retired=retired)
            found = [r for r in found if all(_holds(r.data.get(f), v) for f, v in filters.items())]
        else:
            found = store.list_records(table, where=filters, include_retired=retired)
        name_field = register.schema.tables[table].name_field
    if as_json:
        emit_json({"records": [record_json(r) for r in found]})
        return
    for record in found:
        retired_mark = "  (retired)" if record.retired_at else ""
        typer.echo(f"{record.rid}  {record.data.get(name_field, '')}{retired_mark}")
    typer.echo(count(len(found), "record"))


def _filters(register: Register, table: str, where: list[str]) -> dict[str, Any]:
    fields = register.schema.tables[table].fields
    filters: dict[str, Any] = {}
    for item in where:
        name, equals, value = item.partition("=")
        name = name.strip()
        if not equals:
            raise typer.BadParameter(f"{item!r} isn't FIELD=VALUE", param_hint="--where")
        if name not in fields:
            raise Refused.one("record.unknown_field", f"{table} has no field {name!r}", field=name)
        spec = fields[name]
        if spec.type == "bool":
            parsed = parse_value(register, table, name, value)
            if not isinstance(parsed, bool):
                message = f"{name} is true or false, not {value!r}"
                raise Refused.one("record.wrong_type", message, field=name)
            filters[name] = parsed
        elif value == "":
            filters[name] = None
        else:
            filters[name] = value
    return filters


def _holds(stored: object, wanted: object) -> bool:
    if wanted is None:
        return stored in (None, "", [])
    return stored == wanted or (isinstance(stored, list) and wanted in stored)


@reports_errors()
def get(
    rid: Annotated[str, typer.Argument(metavar="ID", help="The record's ID, for example F001.")],
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Show one record: its values, its claims, what links to it and its pending proposals.

    With --json, data holds record (as search gives it), claims (each with
    its field, value, quote, source, quote_check, proposal and recorded_at),
    linked_by (each rid and field) and pending (proposals, as proposals gives
    them).
    """
    with open_register(project) as register:
        store = register.store
        record = store.get(rid)
        if record is None:
            raise Refused.one("record.not_found", f"there is no record {rid}", rid)
        claims = store.list_claims(rid=rid)
        links = linking_to(register.schema, store, rid)
        pending = store.list_proposals(status="pending", rid=rid)
        spec = register.schema.tables[record.table]
    if as_json:
        emit_json(
            {
                "record": record_json(record),
                "claims": [claim_json(c) for c in claims],
                "linked_by": [link_json(link) for link in links],
                "pending": [proposal_json(p) for p in pending],
            }
        )
        return
    retired = f"  (retired {when(record.retired_at)})" if record.retired_at else ""
    typer.echo(f"{record.rid}  {record.table}, version {record.version}{retired}")
    # A claim counts only for the value the field holds now, not one it replaced.
    claimed = {
        c.field
        for c in claims
        if c.field is not None and same_value(c.value, record.data.get(c.field))
    }
    for name in spec.fields:
        if name in record.data:
            mark = "" if name in claimed or not spec.fields[name].checkable else "  (no claim yet)"
            typer.echo(f"  {name}: {_shown(record.data[name])}{mark}")
    for claim in claims:
        if claim.field is None:  # evidence for retiring the record
            typer.echo(f"Retired with evidence: {_shown(claim.quote)}")
    if links:
        typer.echo("Linked from: " + ", ".join(str(link) for link in links))
    if pending:
        typer.echo(f"Pending: {', '.join(f'#{p.id}' for p in pending)}")


@reports_errors()
def proposals(
    status: Annotated[
        str,
        typer.Option(
            "--status", "-s", help=f"pending (the default), {', '.join(STATUSES[1:])} or all."
        ),
    ] = "pending",
    run: Annotated[str | None, typer.Option("--run", help="Only proposals from this run.")] = None,
    table: Annotated[str | None, typer.Option("--table", help="Only this table.")] = None,
    rid: Annotated[
        str | None, typer.Option("--rid", metavar="ID", help="Only this record.")
    ] = None,
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """List proposals, pending ones by default, with their quote-check results.

    With --json, data holds proposals: each with its id, kind, status, table,
    rid, field, current_value, value, fields, evidence, quote_check,
    confidence (capped at low when a quote didn't verify), confidence_given,
    reason, origin, run, note, proposer_meta, record_version and created_at.
    """
    if status != "all" and status not in STATUSES:
        raise typer.BadParameter(
            f"{status!r} isn't one of {', '.join(STATUSES)} or all", param_hint="--status"
        )
    with open_register(project) as register:
        if table is not None and table not in register.schema.tables:
            raise UnknownTable(table, register.schema.tables)
        found = register.store.list_proposals(
            status=None if status == "all" else status,  # pyright: ignore[reportArgumentType]
            table=table,
            rid=rid,
        )
    if run is not None:
        found = [p for p in found if p.run == run]
    if as_json:
        emit_json({"proposals": [proposal_json(p) for p in found]})
        return
    for proposal in found:
        typer.echo(summary_line(proposal))
    typer.echo(count(len(found), "proposal"))


def summary_line(proposal: Proposal) -> str:
    """One line for a person: ``#3 set F001.status: 'active' -> 'archived' [verified] pending``."""
    check = (proposal.quote_check or {}).get("result", "")
    shown = f" [{check}]" if check and check != "not_required" else ""
    match proposal.kind:
        case "set" if same_value(proposal.current_value, proposal.value):
            change = f"confirm {proposal.rid}.{proposal.field}: {_shown(proposal.value)}"
        case "set":
            change = (
                f"set {proposal.rid}.{proposal.field}: "
                f"{_shown(proposal.current_value)} -> {_shown(proposal.value)}"
            )
        case "create":
            change = f"create {proposal.rid} in {proposal.table}"
        case "retire":
            change = f"retire {proposal.rid}"
    undoes = proposal.proposer_meta.get("undoes") if proposal.origin == "undo" else None
    label = f" (undo of #{undoes})" if undoes is not None else ""
    return f"#{proposal.id} {change}{label}{shown} {proposal.status}"


def _shown(value: object) -> str:
    if value is None:
        return "(empty)"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "(empty)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # quotes inside are escaped
    return str(value)


@reports_errors()
def history_command(
    rid: Annotated[str, typer.Argument(metavar="ID", help="The record's ID, for example F001.")],
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Show a record's history: every change, who made it, and the evidence behind it.

    A seeded record nobody has changed shows the seed event. With --json,
    data.timeline lists each entry, oldest first, with its kind: an event
    (id, at, actor, op, field, before, after, version, proposal, origin and
    claims) or a claim, evidence accepted for a value the record already held
    (at, actor, field, proposal, origin and claim).
    """
    with open_register(project) as register:
        if register.store.get(rid) is None:
            raise Refused.one("record.not_found", f"there is no record {rid}", rid)
        entries = history(register, rid)
    if as_json:
        emit_json({"timeline": [entry.as_json() for entry in entries]})
        return
    for entry in entries:
        at = when(entry.at)
        event = entry.event
        if entry.op == "seed":
            typer.echo(f"{at}  seeded by {entry.actor}")
            continue
        via = f" (proposal #{entry.proposal_id}, {entry.origin})" if entry.proposal_id else ""
        if entry.op == "claim":
            change = f"evidence for {entry.field} accepted, value unchanged"
        elif event is not None and entry.op == "set":
            change = f"set {entry.field}: {_shown(event.before)} -> {_shown(event.after)}"
        else:
            change = entry.op
        typer.echo(f"{at}  {change} by {entry.actor}{via}")
        for claim in entry.claims:
            typer.echo(f"    quote: {_shown(claim.quote)}")


@reports_errors()
def spot_checks(
    project: ProjectOption = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Report how often people agreed with bulk accept on the proposals held back to spot-check.

    A spot-checked proposal accepted as it was counts as agreement; an edit or
    a rejection is a disagreement, since bulk accept would have taken it as it
    was. With --json, data holds checked, agreed, edited, rejected, agreement
    (a fraction, or null before any spot-check) and disagreements (proposal IDs).
    """
    with open_register(project) as register:
        report = spot_check_report(register)
    if as_json:
        emit_json(
            {
                "checked": report.checked,
                "agreed": report.agreed,
                "edited": report.edited,
                "rejected": report.rejected,
                "agreement": report.agreement,
                "disagreements": report.disagreements,
            }
        )
        return
    if report.agreement is None:
        typer.echo("No spot-checks yet.")
        return
    typer.echo(
        f"{count(report.checked, 'spot-check')}: {report.agreed} accepted as proposed, "
        f"{report.edited} edited, {report.rejected} rejected ({report.agreement:.0%} agreement)."
    )
    if report.disagreements:
        typer.echo("Disagreements: " + ", ".join(f"#{i}" for i in report.disagreements))
