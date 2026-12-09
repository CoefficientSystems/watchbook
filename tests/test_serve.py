"""``watchbook serve``: the review UI's app, its guards, /mcp, and the command."""

import hashlib
import json
import re
import shutil
import socket
import sys
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

pytest.importorskip("fastapi", reason="the review UI is the web extra")
pytest.importorskip("fastmcp", reason="the web extra includes the mcp extra")

from fastapi import FastAPI
from fastapi.testclient import TestClient

import watchbook.web.app as web_app
from watchbook.cli import app as cli
from watchbook.cli import serve as serve_command
from watchbook.cli.serve import CannotListen, PortInUse, bind, run, warning
from watchbook.core import Draft, propose
from watchbook.core.register import Register
from watchbook.mcp import TOOLS
from watchbook.store import StoreBusy
from watchbook.web import create_app
from watchbook.web.app import is_loopback

STATIC = files("watchbook.web").joinpath("static")
EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
LOCAL = "http://127.0.0.1"
MCP_ACCEPT = {"accept": "application/json, text/event-stream"}


def client(app: FastAPI, **options: Any) -> TestClient:
    return TestClient(app, base_url=LOCAL, **options)


def some_proposals(register: Register) -> None:
    propose(register, Draft(kind="set", rid="F003", field="status", value="archived"))
    propose(register, Draft(kind="set", rid="F001", field="status", value="maintenance"))


# The start page


def test_the_start_page_lists_the_example_projects_pending_proposals(register: Register) -> None:
    some_proposals(register)

    with client(create_app(register.project)) as browser:
        page = browser.get("/")

    assert page.status_code == 200
    assert "frameworks" in page.text  # the project's name
    assert "2 pending" in page.text
    for rid, value in (("F003", "archived"), ("F001", "maintenance")):
        assert re.search(
            rf"<td>{rid}</td>\s*<td>\s*<span class=\"field\">status</span>: {value}", page.text
        )
    assert "<form" not in page.text and "hx-post" not in page.text  # nothing here decides


def test_the_start_page_of_a_project_with_nothing_pending_says_so(register: Register) -> None:
    with client(create_app(register.project)) as browser:
        page = browser.get("/")

    assert page.status_code == 200
    assert "Nothing to review." in page.text


def test_the_start_page_lists_up_to_its_ceiling_and_counts_the_rest(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    some_proposals(register)
    monkeypatch.setattr(web_app, "PENDING_SHOWN", 1)

    with client(create_app(register.project)) as browser:
        page = browser.get("/")

    assert "F003" in page.text and "F001" not in page.text
    assert "And 1 more." in page.text


def test_values_are_escaped(register: Register) -> None:
    propose(register, Draft(kind="set", rid="F001", field="name", value="<script>x</script> is"))

    with client(create_app(register.project)) as browser:
        page = browser.get("/")

    assert "&lt;script&gt;x&lt;/script&gt;" in page.text
    assert "<script>x" not in page.text


# Static files


def test_htmx_is_served_from_the_app_and_matches_its_recorded_hash(register: Register) -> None:
    notes = (STATIC / "VENDORED.md").read_text()
    [recorded] = re.findall(r"\| `htmx\.min\.js` \|.*\| `([0-9a-f]{64})` \|", notes)

    with client(create_app(register.project)) as browser:
        served = browser.get("/static/htmx.min.js")

    assert served.status_code == 200
    assert hashlib.sha256(served.content).hexdigest() == recorded
    assert hashlib.sha256((STATIC / "htmx.min.js").read_bytes()).hexdigest() == recorded


def test_pages_load_nothing_from_outside_the_app(register: Register) -> None:
    with client(create_app(register.project)) as browser:
        page = browser.get("/")
        links = re.findall(r'(?:src|href)="([^"]*)"', page.text)

        assert "/static/htmx.min.js" in links
        assert all(link.startswith("/") and not link.startswith("//") for link in links)
        assert all(browser.get(link).status_code == 200 for link in links)


# MCP at /mcp


def mcp_call(browser: TestClient, path: str, body: dict[str, Any], **headers: str) -> Any:
    """Post one JSON-RPC message to the MCP server; the reply, from JSON or an event stream."""
    response = browser.post(path, json=body, headers={**MCP_ACCEPT, **headers})
    assert response.status_code in (200, 202), response.text
    if not response.text:
        return response
    if response.headers["content-type"].startswith("text/event-stream"):
        data = [line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")]
        return response, json.loads(data[-1])
    return response, response.json()


HELLO = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def test_mcp_answers_at_mcp_with_its_tools(register: Register) -> None:
    path = "/mcp"
    with client(create_app(register.project)) as browser:  # `with` runs the MCP lifespan
        response, hello = mcp_call(browser, path, HELLO)
        session = {"mcp-session-id": response.headers["mcp-session-id"]}
        mcp_call(
            browser, path, {"jsonrpc": "2.0", "method": "notifications/initialized"}, **session
        )
        _, listed = mcp_call(
            browser, path, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, **session
        )

    assert hello["result"]["serverInfo"]["name"] == "watchbook"
    assert sorted(tool["name"] for tool in listed["result"]["tools"]) == sorted(TOOLS)


def test_mcp_with_a_slash_redirects_to_mcp(register: Register) -> None:
    with client(create_app(register.project)) as browser:
        moved = browser.post("/mcp/", json=HELLO, headers=MCP_ACCEPT, follow_redirects=False)

    assert moved.status_code == 307
    assert moved.headers["location"].endswith("/mcp")


def test_mcp_answers_when_the_app_is_mounted_under_a_prefix(register: Register) -> None:
    from fastapi import FastAPI

    inner = create_app(register.project)
    outer = FastAPI(lifespan=inner.router.lifespan_context)
    outer.mount("/review", inner)
    with client(outer) as browser:
        _, hello = mcp_call(browser, "/review/mcp", HELLO)

    assert hello["result"]["serverInfo"]["name"] == "watchbook"


# Guards (ADR 16)


def test_a_host_header_that_isnt_loopback_is_refused(register: Register) -> None:
    with client(create_app(register.project)) as browser:
        assert browser.get("/", headers={"host": "evil.example"}).status_code == 400
        refused = browser.post("/mcp", json=HELLO, headers={**MCP_ACCEPT, "host": "evil.example"})
        assert refused.status_code == 400
        # On loopback, another IP address is refused too: only loopback names are answered.
        assert browser.get("/", headers={"host": "192.168.1.5:8000"}).status_code == 400
        for host in ("localhost:8000", "LOCALHOST", "127.0.0.1:8000", "[::1]:8000", "[::1]"):
            assert browser.get("/", headers={"host": host}).status_code == 200
        for malformed in ("", "[::1", "[::1:8000"):
            assert browser.get("/", headers={"host": malformed}).status_code == 400


def test_a_request_with_no_host_header_is_refused(register: Register) -> None:
    import asyncio

    # httpx always sends a Host header, so this calls the app directly.
    app = create_app(register.project)
    sent: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 50000),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))  # pyright: ignore[reportArgumentType]

    assert sent[0]["status"] == 400


def test_the_loopback_address_served_is_answered_as_a_host(register: Register) -> None:
    with client(create_app(register.project, host="127.0.0.2")) as browser:
        assert browser.get("/", headers={"host": "127.0.0.2:8000"}).status_code == 200


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"origin": "http://evil.example"}, 403),
        ({"origin": "http://127.0.0.1:9999"}, 403),  # another port is another site
        ({"origin": "null"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"origin": LOCAL}, 405),  # passes the guard; there is no route to post to yet
        ({"sec-fetch-site": "same-origin"}, 405),
        ({"sec-fetch-site": "none"}, 405),  # typed or bookmarked, not sent by a page
        ({}, 405),  # not from a browser page
    ],
)
def test_a_state_changing_request_from_another_site_is_refused(
    register: Register, headers: dict[str, str], status: int
) -> None:
    with client(create_app(register.project)) as browser:
        assert browser.post("/", headers=headers).status_code == status
        assert browser.get("/", headers=headers).status_code == 200  # reading is never refused


@pytest.mark.parametrize("method", ["DELETE", "PUT", "PATCH"])
def test_every_state_changing_method_from_another_site_is_refused(
    register: Register, method: str
) -> None:
    with client(create_app(register.project)) as browser:
        cross = browser.request(method, "/", headers={"origin": "http://evil.example"})
        same = browser.request(method, "/", headers={"origin": LOCAL})

    assert cross.status_code == 403
    assert same.status_code == 405  # passes the guard; there is no route for it yet


def test_a_name_served_beyond_loopback_is_answered_but_no_other_name(
    register: Register,
) -> None:
    with client(create_app(register.project, host="mybox.local")) as browser:
        assert browser.get("/", headers={"host": "mybox.local:8000"}).status_code == 200
        assert browser.get("/", headers={"host": "MYBOX.LOCAL"}).status_code == 200
        assert browser.get("/", headers={"host": "192.168.1.5:8000"}).status_code == 200
        assert browser.get("/", headers={"host": "evil.example:8000"}).status_code == 400


def test_served_beyond_loopback_it_answers_ip_addresses_but_no_other_names(
    register: Register,
) -> None:
    with client(create_app(register.project, host="0.0.0.0")) as browser:
        for host in ("192.168.1.5:8000", "[fe80::1]:8000", "localhost:8000", "127.0.0.1:8000"):
            assert browser.get("/", headers={"host": host}).status_code == 200
        refused = browser.get("/", headers={"host": "watchbook.lan:8000"})
        cross = {"host": "192.168.1.5:8000", "origin": "http://evil.example"}
        assert browser.post("/", headers=cross).status_code == 403

    assert refused.status_code == 400
    assert "reach this server at its IP address" in refused.text


def test_served_beyond_loopback_a_rebound_page_can_neither_read_nor_post(
    register: Register,
) -> None:
    # A page on evil.example points its name at the server: Host and Origin then agree.
    rebound = {"host": "evil.example:8000", "origin": "http://evil.example:8000"}
    with client(create_app(register.project, host="192.168.1.5")) as browser:
        read = browser.get("/", headers=rebound)
        posted = browser.post("/mcp", json=HELLO, headers={**MCP_ACCEPT, **rebound})

    assert read.status_code == 400
    assert posted.status_code == 400


@pytest.mark.parametrize("origin", ["http://evil.example", "http://localhost:3000", "null"])
def test_mcp_refuses_a_request_from_another_site(register: Register, origin: str) -> None:
    path = "/mcp"
    # FastMCP's own check is off by default, and would let a page on another local port through.
    with client(create_app(register.project)) as browser:
        refused = browser.post(path, json=HELLO, headers={**MCP_ACCEPT, "origin": origin})
        _, hello = mcp_call(browser, path, HELLO, origin=LOCAL)  # this server's own pages pass

    assert refused.status_code == 403
    assert hello["result"]["serverInfo"]["name"] == "watchbook"


def test_served_beyond_loopback_mcp_answers_but_not_to_other_sites(register: Register) -> None:
    remote = {"host": "192.168.1.5:8000"}
    with client(create_app(register.project, host="0.0.0.0")) as browser:
        _, hello = mcp_call(browser, "/mcp", HELLO, **remote)
        cross = {**MCP_ACCEPT, **remote, "origin": "http://evil.example"}
        refused = browser.post("/mcp", json=HELLO, headers=cross)

    assert hello["result"]["serverInfo"]["name"] == "watchbook"
    assert refused.status_code == 403


# Building on the app


def test_a_page_defined_outside_the_app_reads_the_register_and_renders(register: Register) -> None:
    # The way the review queue and record browser add pages: a router in their own module.
    from fastapi import APIRouter, Request

    from watchbook.web.app import TEMPLATES, OpenRegister

    pages = APIRouter()

    @pages.get("/count")
    def count(request: Request, open_register: OpenRegister) -> Any:
        detail = f"{len(open_register.store.list_proposals())} proposals"
        context = {"status": 200, "title": "Count", "detail": detail}
        return TEMPLATES.TemplateResponse(request, "error.html", context)

    some_proposals(register)
    app = create_app(register.project)
    app.include_router(pages)
    with client(app) as browser:
        page = browser.get("/count")

    assert page.status_code == 200
    assert "2 proposals" in page.text
    assert '<span class="project">frameworks</span>' in page.text  # in the site's layout


# Error pages


def test_an_error_page_keeps_the_errors_headers(register: Register) -> None:
    with client(create_app(register.project)) as browser:
        refused = browser.post("/")

    assert refused.status_code == 405
    assert "GET" in refused.headers["allow"]
    assert "Request refused" in refused.text


def test_an_unknown_page_is_a_404_page(register: Register) -> None:
    with client(create_app(register.project)) as browser:
        page = browser.get("/nope")

    assert page.status_code == 404
    assert "Page not found" in page.text and "<header" in page.text


def test_a_busy_store_is_a_503_page_with_its_code(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_: Any, **_kwargs: Any) -> Any:
        raise StoreBusy("the store is locked")

    monkeypatch.setattr(web_app, "open_store", busy)
    with client(create_app(register.project)) as browser:
        page = browser.get("/")

    assert page.status_code == 503
    assert "store.busy: the store is locked" in page.text


def test_an_unexpected_error_is_a_500_page(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(web_app, "open_store", broken)
    with client(create_app(register.project), raise_server_exceptions=False) as browser:
        page = browser.get("/")

    assert page.status_code == 500
    assert "Server error" in page.text and "boom" not in page.text


# What counts as loopback


@pytest.mark.parametrize("host", ["127.0.0.1", "127.5.6.7", "::1", "localhost", "LOCALHOST"])
def test_loopback_hosts(host: str) -> None:
    assert is_loopback(host)


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",
        "::",
        "192.168.1.2",
        "10.0.0.1",
        "::ffff:127.0.0.1",  # can't be listened on, and Python versions disagree about it
        "::ffff:10.0.0.1",
        "example.org",
        "",
    ],
)
def test_hosts_that_arent_loopback(host: str) -> None:
    assert not is_loopback(host)


def test_localhost_listens_on_127_0_0_1_without_a_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    looked_up: list[str] = []
    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host: str, *args: Any, **kwargs: Any) -> Any:
        looked_up.append(host)
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with bind("localhost", 0) as sock:
        assert sock.getsockname()[0] == "127.0.0.1"

    assert "localhost" not in looked_up


# The command


class Served:
    """Stands in for binding and running, so no test listens on a real address."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bound: tuple[str, int] | None = None
        self.app: Any = None
        monkeypatch.setattr(serve_command, "bind", self.bind)
        monkeypatch.setattr(serve_command, "run", self.run)

    def bind(self, host: str, port: int) -> Any:
        self.bound = (host, port)
        return _FakeSocket(host, port)

    def run(self, app: Any, _sock: Any) -> None:
        self.app = app


class _FakeSocket:
    def __init__(self, host: str, port: int) -> None:
        self.address = (host, port)

    def getsockname(self) -> tuple[str, int]:
        return self.address


def serve(project: Path, *args: str) -> Any:
    return CliRunner().invoke(cli, ["serve", "-p", str(project), *args])


def test_serve_listens_on_loopback_port_8000_by_default(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = Served(monkeypatch)

    result = serve(register.project.root)

    assert result.exit_code == 0, result.output
    assert served.bound == ("127.0.0.1", 8000)
    assert "Serving frameworks at http://127.0.0.1:8000/ (MCP at http://127.0.0.1:8000/mcp)" in (
        result.stderr
    )
    assert "warning" not in result.stderr
    assert result.stdout == ""
    with client(served.app) as browser:
        assert browser.get("/").status_code == 200
        assert browser.get("/", headers={"host": "evil.example"}).status_code == 400


def test_serve_refuses_a_host_that_isnt_loopback(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = Served(monkeypatch)

    result = serve(register.project.root, "--host", "0.0.0.0", "--json")

    assert result.exit_code == 1
    [error] = json.loads(result.stdout)["errors"]
    assert error["code"] == "serve.not_loopback"
    assert "--allow-remote" in error["message"]
    assert served.bound is None


def test_allow_remote_serves_with_a_warning_on_every_start(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = Served(monkeypatch)

    result = serve(register.project.root, "--host", "0.0.0.0", "--port", "9000", "--allow-remote")

    assert result.exit_code == 0, result.output
    assert served.bound == ("0.0.0.0", 9000)
    assert warning("http://0.0.0.0:9000/") in result.stderr
    assert "accept or reject proposals" in result.stderr
    with client(served.app) as browser:
        assert browser.get("/", headers={"host": "192.168.1.5:9000"}).status_code == 200
        assert browser.get("/", headers={"host": "watchbook.lan:9000"}).status_code == 400


def test_allow_remote_on_loopback_warns_of_nothing_and_keeps_the_host_check(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = Served(monkeypatch)

    result = serve(register.project.root, "--allow-remote")

    assert result.exit_code == 0, result.output
    assert "warning" not in result.stderr
    with client(served.app) as browser:
        assert browser.get("/", headers={"host": "evil.example"}).status_code == 400


def test_a_port_in_use_is_refused_before_the_server_starts(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[Any] = []
    monkeypatch.setattr(serve_command, "run", lambda app, _sock: ran.append(app))
    # A real socket, on loopback, that nothing connects to.
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        with pytest.raises(PortInUse, match=re.escape(f"port {port} on 127.0.0.1 is in use")):
            bind("127.0.0.1", port)

        result = serve(register.project.root, "--port", str(port), "--json")

    assert result.exit_code == 1
    [error] = json.loads(result.stdout)["errors"]
    assert error["code"] == "serve.port_in_use"
    assert "--port" in error["message"]
    assert ran == []


UNASSIGNED = "192.0.2.1"  # TEST-NET-1 (RFC 5737): no machine has it, so binding it fails locally


def test_any_other_reason_it_cant_listen_is_reported_with_its_code(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[Any] = []
    monkeypatch.setattr(serve_command, "run", lambda app, _sock: ran.append(app))

    with pytest.raises(CannotListen, match=re.escape(f"can't listen on {UNASSIGNED} port 8000: ")):
        bind(UNASSIGNED, 8000)
    result = serve(register.project.root, "--host", UNASSIGNED, "--allow-remote", "--json")

    assert result.exit_code == 1
    [error] = json.loads(result.stdout)["errors"]
    assert error["code"] == "serve.cannot_listen"
    assert UNASSIGNED in error["message"]
    assert ran == []


def test_a_host_that_doesnt_resolve_is_reported_with_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unresolvable(*_: Any, **_kwargs: Any) -> Any:
        raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")

    monkeypatch.setattr(socket, "getaddrinfo", unresolvable)  # so no DNS lookup is made

    with pytest.raises(
        CannotListen, match=re.escape("can't listen on nowhere.invalid port 8000: nodename")
    ):
        bind("nowhere.invalid", 8000)


def test_a_missing_project_or_store_is_reported_before_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = Served(monkeypatch)

    no_project = serve(tmp_path, "--json")
    no_store_yet = shutil.copytree(
        EXAMPLE, tmp_path / "frameworks", ignore=shutil.ignore_patterns("data")
    )
    no_store = serve(no_store_yet, "--json")

    assert [e["code"] for e in json.loads(no_project.stdout)["errors"]] == ["project.not_found"]
    assert [e["code"] for e in json.loads(no_store.stdout)["errors"]] == ["store.not_found"]
    assert served.bound is None


@pytest.mark.parametrize("package", ["fastapi", "fastmcp", "jinja2"])
def test_serve_without_the_extra_says_how_to_install_it(
    register: Register, monkeypatch: pytest.MonkeyPatch, package: str
) -> None:
    monkeypatch.setitem(sys.modules, package, None)  # importing it now fails
    # Forget what imported it, so it is imported again. Without jinja2, Starlette's
    # templating raises its own ImportError, chained from the ModuleNotFoundError.
    for module in (
        "watchbook.web",
        "watchbook.web.app",
        "watchbook.mcp",
        "watchbook.mcp.server",
        "fastapi.templating",
        "starlette.templating",
    ):
        monkeypatch.delitem(sys.modules, module, raising=False)

    result = serve(register.project.root, "--json")

    assert result.exit_code == 1
    [error] = json.loads(result.stdout)["errors"]
    assert error["code"] == "serve.not_installed"
    assert "watchbook[web]" in error["message"]
    assert f"{package} is missing" in error["message"]


def test_the_running_server_logs_to_stderr_and_stops_promptly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn

    started: list[Any] = []

    class Server:
        def __init__(self, config: Any) -> None:
            self.config = config

        def run(self, sockets: Any) -> None:
            started.append(self.config)

    monkeypatch.setattr(uvicorn, "Server", Server)

    run(FastAPI(), sock=None)  # pyright: ignore[reportArgumentType]

    [config] = started
    streams = {handler["stream"] for handler in config.log_config["handlers"].values()}
    assert streams == {"ext://sys.stderr"}
    assert config.timeout_graceful_shutdown == serve_command.SHUTDOWN_GRACE_SECONDS == 2


def test_the_real_server_serves_pages_and_mcp_over_a_socket(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one test that runs uvicorn, the lifespan and a real socket, on loopback only."""
    import _socket
    import threading
    import time

    import httpx
    import uvicorn

    real_connect = _socket.socket.connect

    def loopback_only(self: socket.socket, address: Any) -> Any:
        if address[0] != "127.0.0.1":
            raise RuntimeError(f"a test tried to reach the network: {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    some_proposals(register)
    sock = bind("127.0.0.1", 0)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(register.project), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the server didn't start"
            time.sleep(0.05)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as http:
            page = http.get("/")
            hello = http.post("/mcp", json=HELLO, headers=MCP_ACCEPT)
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()

    assert page.status_code == 200 and "2 pending" in page.text
    assert hello.status_code == 200 and '"name":"watchbook"' in hello.text
