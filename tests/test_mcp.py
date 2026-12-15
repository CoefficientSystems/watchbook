"""The MCP server: read, propose and triage tools, and none that decides."""

import asyncio
import json
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

pytest.importorskip("fastmcp", reason="the MCP server is the mcp extra")

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from watchbook.cli import app
from watchbook.core import Draft, propose
from watchbook.core.register import Register
from watchbook.mcp import TOOLS, build_server
from watchbook.sources import Found, SourceAdapter, fill_inbox, find_adapter
from watchbook.sources import adapters as adapters_module
from watchbook.store import Proposal

MANIFEST = Path(__file__).parents[1] / "examples" / "frameworks" / "fixtures" / "manifest.json"
README = "https://raw.githubusercontent.com/django/django/6.0/README.rst"
SUMMARY = (
    "Django is a high-level Python web framework that encourages rapid development and "
    "clean, pragmatic design."
)


def with_client[T](register: Register, use: Callable[[Client[Any]], Awaitable[T]]) -> T:
    """Run ``use`` with an in-process client of the register's MCP server."""
    server = build_server(register.project, transport=register.transport)

    async def run() -> T:
        async with Client(server) as client:
            return await use(client)

    return asyncio.run(run())


def call(register: Register, tool: str, **arguments: Any) -> Any:
    async def use(client: Client[Any]) -> Any:
        return (await client.call_tool(tool, arguments)).structured_content

    return with_client(register, use)


def refused(register: Register, tool: str, **arguments: Any) -> list[str]:
    """The error codes a tool call is refused with."""
    with pytest.raises(ToolError) as error:
        call(register, tool, **arguments)
    return [e["code"] for e in json.loads(str(error.value))["errors"]]


def pending(register: Register) -> list[Proposal]:
    return register.store.list_proposals(status="pending")


# The tools


def test_the_server_offers_read_propose_and_triage_tools_and_nothing_else(
    register: Register,
) -> None:
    async def use(client: Client[Any]) -> list[str]:
        return [tool.name for tool in await client.list_tools()]

    names = with_client(register, use)

    assert sorted(names) == sorted(TOOLS)
    assert all(
        name.startswith(("list_", "describe_", "search_", "get_", "propose_", "dismiss_"))
        for name in TOOLS
    )


def test_read_tools_say_they_only_read_and_the_others_that_they_destroy_nothing(
    register: Register,
) -> None:
    async def use(client: Client[Any]) -> dict[str, Any]:
        return {tool.name: tool.annotations for tool in await client.list_tools()}

    annotations = with_client(register, use)

    for name, given in annotations.items():
        assert given is not None
        assert given.read_only_hint is not name.startswith(("propose_", "dismiss_"))
        assert given.destructive_hint in (None, False)


def test_no_tool_can_reach_the_code_that_decides() -> None:
    code = (
        "import sys, watchbook.mcp; "
        "print([m for m in ('watchbook.core.decide', 'watchbook.core.apply') if m in sys.modules])"
    )
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert found.stdout.strip() == "[]"


def test_tool_descriptions_carry_the_schema(register: Register) -> None:
    async def use(client: Client[Any]) -> dict[str, str]:
        return {tool.name: tool.description or "" for tool in await client.list_tools()}

    descriptions = with_client(register, use)

    assert "frameworks (IDs like F{n:03})" in descriptions["search_records"]
    change = descriptions["propose_change"]
    assert '- status: enum, one of "active", "maintenance", "archived", required.' in change
    assert "- summary: longtext, at most 300 characters, required, checkable." in change
    assert "licence_class" not in change  # derived, so never proposed


# Reading


def test_list_and_describe_tables(register: Register) -> None:
    tables = call(register, "list_tables")["tables"]
    assert [t["table"] for t in tables] == ["licences", "frameworks", "releases"]

    described = call(register, "describe_table", table="frameworks")
    assert described["id_pattern"] == "F{n:03}"
    assert described["fields"]["status"]["vocab"] == ["active", "maintenance", "archived"]


def test_search_filters_by_field_and_text_and_limits(register: Register) -> None:
    by_field = call(register, "search_records", table="frameworks", where={"status": "active"})
    assert by_field["records"]
    assert all(r["data"]["status"] == "active" for r in by_field["records"])

    by_text = call(register, "search_records", table="frameworks", text="django")
    assert [r["id"] for r in by_text["records"]] == ["F001"]

    limited = call(register, "search_records", table="frameworks", limit=1)
    assert len(limited["records"]) == 1
    assert limited["more"] is True

    with pytest.raises(ToolError, match="limit"):
        call(register, "search_records", table="frameworks", limit=-1)


def test_search_refuses_an_unknown_table_or_field(register: Register) -> None:
    assert refused(register, "search_records", table="nope") == ["schema.unknown_table"]
    assert refused(register, "search_records", table="frameworks", where={"colour": "red"}) == [
        "record.unknown_field"
    ]


def test_search_matches_one_item_of_a_list_field_and_null_for_an_empty_field(
    register: Register,
) -> None:
    tagged = call(register, "search_records", table="frameworks", where={"tags": "api"})
    unbuilt = {"tags": "api", "built_on": None}
    api_unbuilt = call(register, "search_records", table="frameworks", where=unbuilt)

    assert [r["id"] for r in tagged["records"]] == ["F003", "F005", "F006"]
    assert [r["id"] for r in api_unbuilt["records"]] == ["F005", "F006"]


def test_search_refuses_a_value_no_record_could_hold(register: Register) -> None:
    assert refused(register, "search_records", table="frameworks", where={"tags": ["api"]}) == [
        "record.wrong_type"
    ]
    assert refused(register, "search_records", table="frameworks", where={"name": 3}) == [
        "record.wrong_type"
    ]
    assert refused(register, "search_records", table="licences", where={"permissive": "true"}) == [
        "record.wrong_type"
    ]
    assert refused(
        register, "search_records", table="frameworks", where={"licence_class": "permissive"}
    ) == ["record.derived"]


def test_search_finds_a_seeded_value_that_breaks_the_schema(register: Register) -> None:
    # The seed import keeps a value outside the vocab, and lint asks people to find it.
    store = register.store
    seed = [
        (r.table, r.rid, {**r.data, "status": "Active"} if r.rid == "F001" else r.data)
        for table in ("licences", "frameworks", "releases")
        for r in store.list_records(table)
    ]
    store.replace_seed(seed, actor="preethi")

    found = call(register, "search_records", table="frameworks", where={"status": "Active"})

    assert [r["id"] for r in found["records"]] == ["F001"]


def test_null_matches_an_empty_list_with_or_without_text(register: Register) -> None:
    # A restore can store an empty list; the store, not the caller, decides what empty is.
    store = register.store
    seed = [
        (r.table, r.rid, {**r.data, "built_on": []} if r.rid == "F005" else r.data)
        for table in ("licences", "frameworks", "releases")
        for r in store.list_records(table)
    ]
    store.replace_seed(seed, actor="preethi")
    where = {"tags": "api", "built_on": None}

    plain = call(register, "search_records", table="frameworks", where=where)
    with_text = call(register, "search_records", table="frameworks", where=where, text="")

    assert [r["id"] for r in plain["records"]] == ["F005", "F006"]
    assert with_text["records"] == plain["records"]


def test_get_record_gives_values_claims_links_and_field_rules(register: Register) -> None:
    got = call(register, "get_record", rid="L001")

    assert got["record"]["id"] == "L001"
    assert got["claims"] == []
    assert got["linked_by"]
    assert got["fields"]["spdx_id"]["checkable"] is True
    assert refused(register, "get_record", rid="X999") == ["record.not_found"]


# Proposing


def test_a_proposal_made_over_mcp_is_pending_with_its_quote_checked(register: Register) -> None:
    made = call(
        register,
        "propose_change",
        rid="F001",
        field="summary",
        value="Django: a high-level Python web framework.",
        evidence={"url": README, "quote": SUMMARY},
        reason="The README's first line.",
    )["proposals"][0]

    assert made["status"] == "pending"
    assert made["origin"] == "mcp"
    assert made["reason"] == "The README's first line."
    assert made["quote_check"]["result"] == "verified"
    assert [p.id for p in pending(register)] == [made["id"]]
    assert [p["id"] for p in call(register, "get_proposals")["proposals"]] == [made["id"]]
    assert [p["id"] for p in call(register, "get_record", rid="F001")["pending"]] == [made["id"]]
    assert call(register, "get_record", rid="F001")["pending"][0]["bulk"]["offered"] is True


def test_a_proposal_records_the_client_it_came_from(register: Register) -> None:
    made = call(register, "propose_retire", rid="R0003", reason="Withdrawn from PyPI.")

    meta = made["proposals"][0]["proposer_meta"]
    assert meta["client"] == "fastmcp"  # the in-process test client's name for itself
    assert meta["client_version"]


def test_get_proposals_filters_by_run(register: Register) -> None:
    propose(register, Draft(kind="set", rid="F003", field="status", value="archived"))
    in_run = propose(
        register, Draft(kind="set", rid="F001", field="status", value="archived", run="nightly")
    )

    assert [p["id"] for p in call(register, "get_proposals", run="nightly")["proposals"]] == [
        in_run.id
    ]
    assert len(call(register, "get_proposals", status="all")["proposals"]) == 2
    assert refused(register, "get_proposals", status="maybe") == ["proposal.invalid"]


def test_propose_a_record_and_a_retirement(register: Register) -> None:
    record = call(
        register,
        "propose_record",
        table="releases",
        fields={"framework": "F001", "version": "9.9", "date": "2030-01-01"},
        evidence={"date": {"url": README, "quote": "Django 9.9 was released on 2030-01-01."}},
        reason="A test release.",
    )["proposals"][0]
    [retire] = call(register, "propose_retire", rid="R0003", reason="Withdrawn from PyPI.")[
        "proposals"
    ]

    assert record["kind"] == "create"
    assert record["rid"].startswith("R")
    assert record["quote_check"]["result"] == "not_found"  # kept, for the reviewer to judge
    assert retire["kind"] == "retire"
    assert {p.origin for p in pending(register)} == {"mcp"}


def test_the_propose_tools_take_the_arguments_agreed_and_no_others(register: Register) -> None:
    async def use(client: Client[Any]) -> dict[str, list[str]]:
        return {
            tool.name: list(tool.input_schema["properties"])
            for tool in await client.list_tools()
            if tool.name.startswith(("propose_", "dismiss_"))
        }

    assert with_client(register, use) == {
        "propose_change": ["rid", "field", "value", "evidence", "reason"],
        "propose_record": ["table", "fields", "evidence", "rid", "reason"],
        "propose_retire": ["rid", "reason", "evidence"],
        "propose_from_candidate": [
            "candidate_id",
            "table",
            "fields",
            "quotes",
            "evidence_url",
            "rid",
            "reason",
        ],
        "dismiss_candidate": ["candidate_id", "reason"],
    }


def test_a_field_value_has_a_schema_yet_a_wrong_one_is_refused_with_its_code(
    register: Register,
) -> None:
    async def use(client: Client[Any]) -> dict[str, Any]:
        return {tool.name: tool.input_schema["properties"] for tool in await client.list_tools()}

    properties = with_client(register, use)
    value = properties["propose_change"]["value"]

    # Some MCP clients refuse an empty schema, so each value says what it can be.
    assert [option["type"] for option in value["anyOf"]] == ["string", "boolean", "array", "null"]
    assert properties["propose_record"]["fields"]["additionalProperties"] == value
    assert refused(register, "propose_change", rid="F001", field="summary", value=3) == [
        "record.wrong_type"
    ]


def test_a_refused_proposal_reports_its_codes_and_stores_nothing(register: Register) -> None:
    codes = refused(register, "propose_change", rid="F001", field="summary", value="New words.")

    assert codes == ["evidence.missing"]
    assert pending(register) == []


# The inbox

ISC = "https://spdx.org/licenses/ISC.html"
LICENCE = {"name": "ISC License", "spdx_id": "ISC", "permissive": True}
QUOTES = {"name": "Full name ISC License", "spdx_id": "Short identifier ISC"}


def found(register: Register, title: str = "ISC License", source: str = "fake") -> int:
    candidate = register.store.add_candidate(
        source=source, query="permissive licences", title=title, external_ids={"url": ISC}
    )
    return candidate.id


@pytest.fixture
def isc(register: Register) -> None:
    """The ISC licence's page, which the example's recorded pages lack."""

    def serve(request: httpx.Request) -> httpx.Response:
        body = "<p>Full name ISC License. Short identifier ISC.</p>"
        return httpx.Response(200, headers={"content-type": "text/html"}, text=body)

    register.transport = httpx.MockTransport(serve)


def test_list_candidates_filters_and_limits(register: Register) -> None:
    first, other = found(register, "One"), found(register, "Two", "other")
    third = found(register, "Three")
    register.store.set_candidate_status(third, "dismissed", actor="r", reason="Old.")

    new = call(register, "list_candidates")
    every = call(register, "list_candidates", status="all", limit=2)
    by_source = call(register, "list_candidates", source="other")

    assert [c["id"] for c in new["candidates"]] == [first, other]
    assert new["more"] is False
    assert [c["id"] for c in every["candidates"]] == [first, other]
    assert every["more"] is True
    assert [c["id"] for c in by_source["candidates"]] == [other]
    assert refused(register, "list_candidates", status="maybe") == ["candidate.invalid"]


def test_propose_from_candidate_cites_its_link_and_names_the_client(
    register: Register, isc: None
) -> None:
    candidate = found(register)

    made = call(
        register,
        "propose_from_candidate",
        candidate_id=candidate,
        table="licences",
        fields=LICENCE,
        quotes=QUOTES,
        reason="A permissive licence the register lacks.",
    )

    [proposal] = made["proposals"]
    assert (proposal["kind"], proposal["origin"], proposal["status"]) == (
        "create",
        "mcp",
        "pending",
    )
    assert proposal["quote_check"]["result"] == "verified"
    assert proposal["evidence"]["name"]["url"] == ISC
    assert proposal["proposer_meta"]["candidate"] == candidate
    assert proposal["proposer_meta"]["client"] == "fastmcp"
    assert made["candidate"]["status"] == "proposed"
    assert made["candidate"]["proposal_id"] == proposal["id"]
    assert made["candidate"]["triaged_by"] == "mcp:fastmcp"


def test_propose_from_candidate_can_cite_the_publishers_page(register: Register, isc: None) -> None:
    aggregated = register.store.add_candidate(
        source="news",
        query="q",
        title="Via an aggregator",
        external_ids={"url": "https://agg.example/1"},
    ).id

    made = call(
        register,
        "propose_from_candidate",
        candidate_id=aggregated,
        table="licences",
        fields=LICENCE,
        quotes=QUOTES,
        evidence_url=ISC,
    )

    assert {e["url"] for e in made["proposals"][0]["evidence"].values()} == {ISC}


def test_dismiss_candidate_says_why_and_triages_once(register: Register) -> None:
    candidate = found(register)

    dismissed = call(register, "dismiss_candidate", candidate_id=candidate, reason="Old news.")

    assert dismissed["candidate"]["status"] == "dismissed"
    assert dismissed["candidate"]["reason"] == "Old news."
    assert refused(register, "dismiss_candidate", candidate_id=candidate, reason="Again.") == [
        "candidate.triaged"
    ]
    assert refused(
        register, "propose_from_candidate", candidate_id=candidate, table="licences", fields={}
    ) == ["candidate.triaged"]
    assert refused(register, "dismiss_candidate", candidate_id=99, reason="Missing.") == [
        "candidate.not_found"
    ]
    assert refused(register, "dismiss_candidate", candidate_id=found(register), reason=" ") == [
        "candidate.invalid"
    ]
    assert pending(register) == []


ZLIB = "https://spdx.org/licenses/Zlib.html"
PAGES = {
    ISC: "<p>Full name ISC License. Short identifier ISC.</p>",
    ZLIB: "<p>Full name zlib License. Short identifier Zlib.</p>",
}


class Licences(SourceAdapter):
    """A fake adapter: finds two licences the register lacks, and a page that isn't one."""

    id = "licences"

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        yield Found(query=query, title="ISC License", url=ISC, external_ids={"spdx": "ISC"})
        yield Found(query=query, title="zlib License", url=ZLIB, external_ids={"spdx": "Zlib"})
        yield Found(query=query, title="Choosing a licence", url="https://licences.example/blog")


def test_an_agent_triages_what_a_fake_adapter_found(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fake adapter fills the inbox, and an agent working through MCP turns two candidates
    into proposals and dismisses the third. A person still reviews both proposals."""

    class Point:
        name, value = "licences", "tests:Licences"

        def load(self) -> type[SourceAdapter]:
            return Licences

    monkeypatch.setattr(adapters_module, "entry_points", lambda *, group, name=None: [Point()])

    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/html"}, text=PAGES[str(request.url)]
        )

    register.transport = httpx.MockTransport(serve)
    adapter = find_adapter("licences")()
    found = fill_inbox(register.store, adapter, "permissive licences", None)
    records_before = register.store.dump().records

    async def triage(client: Client[Any]) -> list[Any]:
        async def tool(name: str, arguments: dict[str, Any]) -> Any:
            return (await client.call_tool(name, arguments)).structured_content

        inbox = await tool("list_candidates", {})
        isc, zlib, blog = (c["id"] for c in inbox["candidates"])
        results = []
        for candidate, name, spdx in ((isc, "ISC License", "ISC"), (zlib, "zlib License", "Zlib")):
            arguments = {
                "candidate_id": candidate,
                "table": "licences",
                "fields": {"name": name, "spdx_id": spdx, "permissive": True},
                "quotes": {"name": f"Full name {name}", "spdx_id": f"Short identifier {spdx}"},
            }
            results.append(await tool("propose_from_candidate", arguments))
        dismissal = {"candidate_id": blog, "reason": "A blog post, not a licence."}
        results.append(await tool("dismiss_candidate", dismissal))
        results.append(await tool("list_candidates", {}))
        return results

    first, second, dismissed, left = with_client(register, triage)

    assert [c.title for c in found] == ["ISC License", "zlib License", "Choosing a licence"]
    made = [first["proposals"][0], second["proposals"][0]]
    assert [p["kind"] for p in made] == ["create", "create"]
    assert [p["fields"]["spdx_id"] for p in made] == ["ISC", "Zlib"]
    assert [p["quote_check"]["result"] for p in made] == ["verified", "verified"]
    assert [p["proposer_meta"]["candidate"] for p in made] == [c.id for c in found[:2]]
    assert dismissed["candidate"]["reason"] == "A blog post, not a licence."
    assert left == {"candidates": [], "more": False}
    triaged = register.store.list_candidates()
    assert [(c.status, c.proposal_id) for c in triaged] == [
        ("proposed", made[0]["id"]),
        ("proposed", made[1]["id"]),
        ("dismissed", None),
    ]
    assert {c.triaged_by for c in triaged} == {"mcp:fastmcp"}
    # Both wait for a person: nothing an agent did changed a record.
    assert [p.id for p in pending(register)] == [p["id"] for p in made]
    assert register.store.dump().records == records_before


# Running it


def test_the_server_mounts_in_an_asgi_app_with_its_lifespan(register: Register) -> None:
    mcp_app = build_server(register.project).http_app(path="/")
    app = Starlette(routes=[Mount("/mcp", app=mcp_app)], lifespan=mcp_app.lifespan)
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }

    with TestClient(app, base_url="http://localhost") as client:
        response = client.post(
            "/mcp/",
            json=hello,
            headers={"accept": "application/json, text/event-stream"},
        )

    assert response.status_code == 200, response.text
    assert "watchbook" in response.text


def test_fastmcp_dev_runs_the_server_for_the_project_in_the_current_folder(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = json.loads((Path(__file__).parents[1] / "fastmcp.json").read_text())
    assert config["source"] == {"path": "src/watchbook/mcp/dev.py", "entrypoint": "mcp"}
    assert config["deployment"]["cwd"] == "examples/frameworks"

    monkeypatch.chdir(register.project.root)
    monkeypatch.delitem(sys.modules, "watchbook.mcp.dev", raising=False)
    from watchbook.mcp.dev import mcp

    async def run() -> list[str]:
        async with Client(mcp) as client:
            found = await client.call_tool("search_records", {"table": "licences"})
            assert found.structured_content is not None
            return [r["id"] for r in found.structured_content["records"]]

    assert asyncio.run(run()) == ["L001", "L002", "L003", "L004"]


def test_watchbook_mcp_serves_over_stdio(register: Register) -> None:
    watchbook = Path(sys.executable).parent / "watchbook"
    transport = StdioTransport(
        str(watchbook),
        ["mcp", "--project", str(register.project.root)],
        env={"WATCHBOOK_RECORDED_PAGES": str(MANIFEST)},
    )

    async def run() -> list[str]:
        async with Client(transport) as client:
            found = await client.call_tool("search_records", {"table": "licences"})
            assert found.structured_content is not None
            return [r["id"] for r in found.structured_content["records"]]

    assert asyncio.run(run()) == ["L001", "L002", "L003", "L004"]


def test_watchbook_mcp_without_the_extra_says_how_to_install_it(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "fastmcp", None)  # importing it now fails
    monkeypatch.delitem(sys.modules, "watchbook.mcp")
    monkeypatch.delitem(sys.modules, "watchbook.mcp.server")

    result = CliRunner().invoke(app, ["mcp", "-p", str(register.project.root), "--json"])

    assert result.exit_code == 1
    [error] = json.loads(result.stdout)["errors"]
    assert error["code"] == "mcp.not_installed"
    assert "watchbook[mcp]" in error["message"]
