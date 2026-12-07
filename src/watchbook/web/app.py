"""The review UI's app: its pages, its guards, and the MCP server mounted at /mcp.

``watchbook serve`` runs it; ``create_app`` builds it for a project, so tests and
other ASGI servers can use it too. Each request opens the store and closes it
again, as each MCP tool call does, so the app holds no connection between
requests and needs no lifespan of its own beyond the MCP server's.

Pages are routes on an ``APIRouter``. A page reads the register through
``Depends(opened)`` and renders with ``TEMPLATES``, both of which work from any
module, since the app keeps its project and transport on ``app.state``.

There is no sign-in (ADR 1). What stands in for it is in ADR 16: the server
listens on loopback unless told otherwise, refuses a Host header that a page could
have pointed here by DNS rebinding, and refuses a state-changing request sent from
another site (a page in the reviewer's browser posting a form here).
"""

import ipaddress
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from watchbook.core import Register, store_error_code
from watchbook.mcp import build_server
from watchbook.schema import Project
from watchbook.store import StoreBusy, StoreError, open_store

HERE = Path(__file__).parent
MCP_PATH = "/mcp"

PENDING_SHOWN = 100
"""How many pending proposals the start page lists.

A ceiling until the review queue adds paging: the store returns every match, so
the page shows the first ones by ID and says how many more there are.
"""

LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
"""The hosts every server answers in a Host header: names a page can't point anywhere else."""

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_loopback(host: str) -> bool:
    """Whether ``host`` is a loopback address (127.0.0.0/8 or ::1) or the name ``localhost``.

    ``localhost`` isn't looked up: ``serve`` listens on 127.0.0.1 for it. An IPv4
    address written in IPv6 form (``::ffff:127.0.0.1``) isn't loopback here: it
    can't be listened on, and Python versions disagree about it.
    """
    if host.lower() == "localhost":
        return True
    address = _ip(host)
    if address is None:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return address.is_loopback


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text.split("%", 1)[0])  # drop an IPv6 zone
    except ValueError:
        return None


def shown(value: Any) -> str:
    """A field value for a page: text as it is, a list joined, anything else as JSON."""
    if value is None:
        return "(empty)"
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ", ".join(value)
    return json.dumps(value, ensure_ascii=False)


def _project_name(request: Request) -> dict[str, Any]:
    return {"project_name": request.app.state.project.config.name}


TEMPLATES = Jinja2Templates(directory=HERE / "templates", context_processors=[_project_name])
"""The pages' templates, for every app: what differs per project comes from ``app.state``."""
TEMPLATES.env.filters["shown"] = shown


def opened(request: Request) -> Iterator[Register]:
    """The register for one request: a page asks for it with ``Depends(opened)``.

    The store is opened for the request and closed after the response.
    """
    project: Project = request.app.state.project
    store = open_store(project)
    try:
        yield Register(project, store, transport=request.app.state.transport)
    finally:
        store.close()


OpenRegister = Annotated[Register, Depends(opened)]

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def pending(request: Request, register: OpenRegister) -> HTMLResponse:
    """The start page: pending proposals, read-only."""
    proposals = register.store.list_proposals(status="pending")
    context = {
        "proposals": proposals[:PENDING_SHOWN],
        "more": max(0, len(proposals) - PENDING_SHOWN),
        "total": len(proposals),
    }
    return TEMPLATES.TemplateResponse(request, "index.html", context)


def create_app(
    project: Project,
    *,
    transport: httpx.BaseTransport | None = None,
    host: str = "127.0.0.1",
) -> FastAPI:
    """The review UI for ``project``, with the MCP server at /mcp.

    ``host`` is the address the server listens on. On a loopback address it
    answers the loopback names and that address as a Host header; on any other it
    also answers any IP address, but never another name (ADR 16). Whether to
    serve beyond loopback at all is the caller's decision: ``serve`` asks for
    --allow-remote. ``transport`` replaces the network for the quote check, as in
    ``build_server``.
    """
    mcp_app = build_server(project, transport=transport).http_app(path=MCP_PATH)
    app = FastAPI(
        title="Watchbook",
        lifespan=mcp_app.lifespan,  # or the MCP sessions never start
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.project = project
    app.state.transport = transport
    app.include_router(router)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(StoreError, _store_error)
    app.add_exception_handler(Exception, _server_error)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    # The whole MCP app, its own middleware included, answers exactly /mcp. A mount
    # would answer /mcp with a redirect, which not every MCP client follows.
    app.router.routes.append(Route(MCP_PATH, endpoint=mcp_app))

    # The last middleware added runs first: the Host check, then the cross-site check.
    # Both answer in plain text, not with error.html: they run outside the app's
    # exception handlers, before any page is reached.
    app.add_middleware(_SameSiteOnly)
    app.add_middleware(_KnownHostsOnly, served=host, remote=not is_loopback(host))
    return app


def error_page(
    request: Request,
    status: int,
    title: str,
    detail: str,
    headers: Mapping[str, str] | None = None,
) -> HTMLResponse:
    """An error as a page, in the site's layout, keeping any headers the error carries."""
    context = {"status": status, "title": title, "detail": detail}
    return TEMPLATES.TemplateResponse(
        request, "error.html", context, status_code=status, headers=headers
    )


# Starlette passes a handler any Exception, so each narrows to the kind it was added for.


def _http_error(request: Request, error: Exception) -> HTMLResponse:
    assert isinstance(error, HTTPException)
    title = "Page not found" if error.status_code == 404 else "Request refused"
    return error_page(request, error.status_code, title, str(error.detail), error.headers)


def _store_error(request: Request, error: Exception) -> HTMLResponse:
    assert isinstance(error, StoreError)
    status = 503 if isinstance(error, StoreBusy) else 500
    return error_page(
        request, status, "The register can't be read", f"{store_error_code(error)}: {error}"
    )


def _server_error(request: Request, _error: Exception) -> HTMLResponse:
    detail = "Something went wrong. The terminal running watchbook serve has the details."
    return error_page(request, 500, "Server error", detail)


class _KnownHostsOnly:
    """Refuse a request whose Host header a page could have pointed here (ADR 16).

    A page on another site can make its own name resolve to this server (DNS
    rebinding), and the browser then sends that name as the Host. So a name is
    answered only if it is a loopback name or the address served; serving beyond
    loopback, any IP address is answered too, since rebinding needs a name.
    """

    def __init__(self, app: ASGIApp, *, served: str, remote: bool) -> None:
        self.app = app
        self.known = LOOPBACK_NAMES | {served.lower()}
        self.remote = remote

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = _host_name(Headers(scope=scope).get("host", ""))
            if host not in self.known and not (self.remote and _ip(host) is not None):
                where = "its IP address" if self.remote else "localhost or 127.0.0.1"
                response = PlainTextResponse(
                    f"unknown host {host!r}: reach this server at {where}", status_code=400
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _host_name(header: str) -> str:
    """The host in a Host header, lower case, without its port or an IPv6 address's brackets."""
    header = header.strip().lower()
    if header.startswith("["):
        end = header.find("]")
        return header[1:end] if end != -1 else ""
    return header.rsplit(":", 1)[0] if header.count(":") == 1 else header


class _SameSiteOnly:
    """Refuse a state-changing request that a page on another site sent (ADR 16).

    A browser says where a request came from in ``Origin``, or failing that in
    ``Sec-Fetch-Site``. A request with neither, such as one from curl, didn't come
    from a page, so this lets it through: it guards against forged requests, and
    is not a sign-in. It covers /mcp too: FastMCP's own Host and Origin check is
    off by default, and its loopback mode would let a page on another local port
    through. Comparing ``Origin`` with ``Host`` is sound because the Host check
    runs first: a page can't choose a Host this server answers. It sees only HTTP
    requests: a websocket route would need its own check.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in SAFE_METHODS
            and _cross_site(Headers(scope=scope))
        ):
            response = PlainTextResponse("cross-site request refused", status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _cross_site(headers: Headers) -> bool:
    origin = headers.get("origin")
    if origin is not None:
        return urlsplit(origin).netloc.lower() != headers.get("host", "").lower()
    return headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")
