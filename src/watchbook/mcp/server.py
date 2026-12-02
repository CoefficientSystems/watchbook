"""The MCP server: tools for chat agents to read the register and propose changes.

It offers read tools and propose tools, and nothing else: no tool accepts,
rejects, edits a record or deletes anything (ADR 5). Proposals made here have
the origin ``mcp``. The tools' descriptions are written from the schema, so an
agent sees each table's fields, vocabularies and which fields need evidence.

Each call opens the store and closes it again, so the server holds no
connection between calls and needs no lifespan of its own. The project is
loaded once, when the server is built.
"""

import functools
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated, Any, NotRequired, TypedDict, get_args

import httpx
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field, WithJsonSchema

from watchbook import __version__
from watchbook.core import Refused, Register, check_where, draft_from_json, linking_to, propose
from watchbook.core.shapes import claim_json, link_json, proposal_json, record_json
from watchbook.schema import Project
from watchbook.schema.codes import ErrorCode
from watchbook.schema.models import FieldSpec, Table
from watchbook.store import (
    StoreBusy,
    StoreError,
    StoreFormatError,
    StoreNotFound,
    VersionConflict,
    open_store,
)
from watchbook.store.interface import Origin, ProposalStatus

SURFACE: Origin = "mcp"
"""The origin of every proposal made here: the engine sets it, not the proposer (ADR 10)."""

TOOLS = (
    "list_tables",
    "describe_table",
    "search_records",
    "get_record",
    "get_proposals",
    "propose_change",
    "propose_record",
    "propose_retire",
)
"""Every tool the server offers. A test checks that none of them decides on a proposal."""

STATUSES: tuple[ProposalStatus, ...] = get_args(ProposalStatus)
SEARCH_LIMIT = 50

# Tool annotations as dicts, which FastMCP turns into the MCP SDK's ToolAnnotations,
# so Watchbook needn't import the SDK it doesn't declare.
READ = {"read_only_hint": True, "open_world_hint": False}
# Proposing adds a proposal and fetches the cited pages; it changes no record.
PROPOSE = {
    "read_only_hint": False,
    "destructive_hint": False,
    "idempotent_hint": False,
    "open_world_hint": True,
}

# The store errors a tool reports with their code, as the CLI does (docs/cli.md).
# A subclass comes before its base.
STORE_CODES: dict[type[StoreError], ErrorCode] = {
    StoreNotFound: "store.not_found",
    StoreBusy: "store.busy",
    StoreFormatError: "store.format",
    VersionConflict: "store.conflict",
    StoreError: "store.error",
}


# A field's value as JSON. The schema says what it can be, as some MCP clients refuse
# an empty one, but any value gets through, so the engine refuses a wrong one with its code.
FieldValue = Annotated[
    Any,
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string"},
                {"type": "boolean"},
                {"type": "array", "items": {"type": "string"}},
                {"type": "null"},
            ]
        }
    ),
]


class EvidenceInput(TypedDict):
    """A page and a quote copied word for word from it."""

    url: str
    quote: str
    title: NotRequired[str]


def build_server(project: Project, *, transport: httpx.BaseTransport | None = None) -> FastMCP:
    """The MCP server for ``project``. ``transport`` replaces the network for the quote check."""
    schema = project.schema

    @contextmanager
    def opened() -> Iterator[Register]:
        store = open_store(project)
        try:
            yield Register(project, store, transport=transport)
        finally:
            store.close()

    def table_spec(table: str) -> Table:
        if table not in schema.tables:
            known = ", ".join(schema.tables)
            raise Refused.one("schema.unknown_table", f"no table {table!r}; tables are: {known}")
        return schema.tables[table]

    server = FastMCP(
        "watchbook",
        instructions=_instructions(project),
        version=__version__,
        # Refusals carry their codes and messages; anything else is a bug, not for agents.
        mask_error_details=True,
    )
    tables = _tables_line(schema.tables)

    @server.tool(
        annotations=READ,
        description=f"List the register's tables, with what each holds.\n\n{tables}",
    )
    @_reports_errors
    def list_tables() -> dict[str, Any]:
        return {
            "tables": [
                {"table": name, "label": spec.label, "description": spec.description}
                for name, spec in schema.tables.items()
            ]
        }

    @server.tool(
        annotations=READ,
        description=(
            "Describe one table: its ID pattern, the field shown beside an ID, and each field's "
            "type, vocabulary, link target, whether it is required, and whether it is checkable "
            f"(changes only with a cited page and quote).\n\n{tables}"
        ),
    )
    @_reports_errors
    def describe_table(table: str) -> dict[str, Any]:
        spec = table_spec(table)
        return {"table": table, **spec.model_dump(mode="json", exclude_none=True)}

    @server.tool(
        annotations=READ,
        description=(
            "Search a table's live records. `where` keeps records whose field holds a value "
            "(a list field holds it among others; null matches an empty field); `text` keeps "
            "records with this text in a value or ID, ignoring case. Returns at most `limit` "
            f"records (default {SEARCH_LIMIT}) and `more`, true when others matched.\n\n{tables}"
        ),
    )
    @_reports_errors
    def search_records(
        table: str,
        where: dict[str, FieldValue] | None = None,
        text: str | None = None,
        limit: Annotated[int, Field(ge=1)] = SEARCH_LIMIT,
    ) -> dict[str, Any]:
        table_spec(table)  # refuses an unknown table
        check_where(schema, table, where or {})
        with opened() as register:
            if text is not None:
                found = register.store.search(text, table=table)
                found = [
                    r
                    for r in found
                    if all(_holds(r.data.get(f), v) for f, v in (where or {}).items())
                ]
            else:
                found = register.store.list_records(table, where=where)
        shown = found[:limit]
        return {"records": [record_json(r) for r in shown], "more": len(found) > len(shown)}

    @server.tool(
        annotations=READ,
        description=(
            "Get one record by ID: its values, the claims (cited quotes) behind them, the "
            "records that link to it, its pending proposals, and its table's field rules."
        ),
    )
    @_reports_errors
    def get_record(rid: str) -> dict[str, Any]:
        with opened() as register:
            store = register.store
            record = store.get(rid)
            if record is None:
                raise Refused.one("record.not_found", f"there is no record {rid}", rid)
            claims = store.list_claims(rid=rid)
            links = linking_to(schema, store, rid)
            pending = store.list_proposals(status="pending", rid=rid)
        fields = schema.tables[record.table].fields
        return {
            "record": record_json(record),
            "claims": [claim_json(c) for c in claims],
            "linked_by": [link_json(link) for link in links],
            "pending": [proposal_json(p) for p in pending],
            "fields": {
                name: spec.model_dump(mode="json", exclude_none=True)
                for name, spec in fields.items()
            },
        }

    @server.tool(
        annotations=READ,
        description=(
            f"List proposals with their quote-check results. `status` is {', '.join(STATUSES)} "
            "or all (default pending); `run` keeps those made in one run. A proposal's "
            "`confidence` is capped at low when a quote didn't verify."
        ),
    )
    @_reports_errors
    def get_proposals(status: str = "pending", run: str | None = None) -> dict[str, Any]:
        if status != "all" and status not in STATUSES:
            message = f"status {status!r} isn't one of {', '.join(STATUSES)} or all"
            raise Refused.one("proposal.invalid", message)
        with opened() as register:
            found = register.store.list_proposals(
                status=None if status == "all" else status,  # pyright: ignore[reportArgumentType]
                run=run,
            )
        return {"proposals": [proposal_json(p) for p in found]}

    @server.tool(
        annotations=PROPOSE,
        description=(
            "Propose setting one field of a record, for a person to review. `value` is JSON: "
            "true or false for a bool, a list for a multienum or multilink, a record ID for a "
            "link, YYYY-MM-DD for a date, null to clear. A checkable field needs `evidence`: "
            "the page's URL and a quote of at least 16 characters copied word for word from it; "
            "Watchbook fetches the page and checks the quote. `reason` tells the reviewer why, "
            "briefly.\n\n" + _fields_guide(schema.tables)
        ),
    )
    @_reports_errors
    def propose_change(
        rid: str,
        field: str,
        value: FieldValue,
        ctx: Context,
        evidence: EvidenceInput | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        draft = {"kind": "set", "rid": rid, "field": field, "value": value}
        return made(ctx, {**draft, "evidence": evidence, "reason": reason})

    @server.tool(
        annotations=PROPOSE,
        description=(
            "Propose a new record, for a person to review. `fields` holds its values, as JSON "
            "(see propose_change). `evidence` maps each checkable field to a page's URL and a "
            "quote copied word for word from it. Watchbook gives the record the next free ID "
            "unless `rid` names one.\n\n" + _fields_guide(schema.tables)
        ),
    )
    @_reports_errors
    def propose_record(
        table: str,
        fields: dict[str, FieldValue],
        ctx: Context,
        evidence: dict[str, EvidenceInput] | None = None,
        rid: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        draft = {"kind": "create", "table": table, "rid": rid, "fields": fields}
        return made(ctx, {**draft, "evidence": evidence, "reason": reason})

    @server.tool(
        annotations=PROPOSE,
        description=(
            "Propose retiring a record, for a person to review: a retired record is kept but "
            "left out of search and the export. Give the reason, and evidence (a page's URL "
            "and a quote copied from it) when a page shows it. Refused while live records "
            "link to it."
        ),
    )
    @_reports_errors
    def propose_retire(
        rid: str, reason: str, ctx: Context, evidence: EvidenceInput | None = None
    ) -> dict[str, Any]:
        return made(ctx, {"kind": "retire", "rid": rid, "reason": reason, "evidence": evidence})

    def made(ctx: Context, data: dict[str, Any]) -> dict[str, Any]:
        draft = draft_from_json({**data, "proposer_meta": _client(ctx)})
        with opened() as register:
            proposal = propose(register, draft, origin=SURFACE)
        return {"proposals": [proposal_json(proposal)]}  # as `watchbook propose` gives it

    return server


def _reports_errors[**P, R](tool: Callable[P, R]) -> Callable[P, R]:
    """Report a refusal or store error as a tool error whose text is ``{"errors": [...]}``.

    Each error has its code and message, as the CLI's ``--json`` envelope gives
    them (docs/cli.md), so an agent can branch on the code.
    """

    @functools.wraps(tool)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return tool(*args, **kwargs)
        except Refused as refused:
            errors = [problem.as_json() for problem in refused.problems]
        except StoreError as error:
            code = next(code for kind, code in STORE_CODES.items() if isinstance(error, kind))
            errors = [{"code": code, "message": str(error)}]
        # A refusal is an answer to the agent, not a fault in the server.
        raise ToolError(json.dumps({"errors": errors}, ensure_ascii=False), log_level=logging.INFO)

    return run


def _client(ctx: Context) -> dict[str, str]:
    """The MCP client's name and version, as it gave them on connecting, for proposer_meta.

    The engine records them, so an agent needn't say which client it runs in,
    and can't misreport it. Empty when the connection didn't say.
    """
    params = getattr(ctx.session, "client_params", None)
    if params is None:
        return {}
    return {"client": params.client_info.name, "client_version": params.client_info.version}


def _holds(stored: object, wanted: object) -> bool:
    if wanted is None:
        return stored in (None, "", [])
    return stored == wanted or (isinstance(stored, list) and wanted in stored)


def _instructions(project: Project) -> str:
    return (
        f"Watchbook register {project.config.name!r}: typed, linked tables kept current by "
        "agents. You can read the register and propose changes; a person reviews every "
        "proposal, and only they can accept it. Cite a page and quote it word for word for "
        "every checkable field: Watchbook fetches the page and checks the quote.\n\n"
        + _tables_line(project.schema.tables)
    )


def _tables_line(tables: dict[str, Table]) -> str:
    return "Tables:\n" + "\n".join(
        f"- {name} (IDs like {spec.id_pattern}): {spec.description}"
        for name, spec in tables.items()
    )


def _fields_guide(tables: dict[str, Table]) -> str:
    """Every field that can be proposed, table by table, with its rules."""
    lines = ["Fields:"]
    for name, spec in tables.items():
        lines.append(f"{name}:")
        lines += [
            f"- {field}: {_rules(rule)}. {rule.description}"
            for field, rule in spec.fields.items()
            if not rule.derived
        ]
    return "\n".join(lines)


def _rules(field: FieldSpec) -> str:
    parts = [field.type if field.to is None else f"{field.type} to {field.to}"]
    if field.vocab is not None:
        parts.append("one of " + ", ".join(json.dumps(v, ensure_ascii=False) for v in field.vocab))
    if field.max_len is not None:
        parts.append(f"at most {field.max_len} characters")
    parts += [flag for flag in ("required", "unique", "checkable") if getattr(field, flag)]
    return ", ".join(parts)
