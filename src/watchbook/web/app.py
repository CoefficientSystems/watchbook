"""The review UI's app: its pages, its guards, and the MCP server mounted at /mcp.

``watchbook serve`` runs it; ``create_app`` builds it for a project, so tests and
other ASGI servers can use it too. Each request opens the store and closes it
again, as each MCP tool call does, so the app holds no connection between
requests and needs no lifespan of its own beyond the MCP server's.

There is no sign-in (ADR 1). What stands in for it is in ADR 16: the server
listens on loopback unless told otherwise, refuses a Host header that isn't a
loopback name (DNS rebinding), and refuses a state-changing request sent from
another site (a page in the reviewer's browser posting a form here).
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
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

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
"""Host headers a loopback server answers, as Starlette parses them (IPv6 in brackets)."""

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def create_app(
    project: Project,
    *,
    transport: httpx.BaseTransport | None = None,
    host: str = "127.0.0.1",
    allow_remote: bool = False,
) -> FastAPI:
    """The review UI for ``project``, with the MCP server at /mcp.

    ``host`` is the address the server listens on; a loopback server also answers
    it as a Host header. ``allow_remote`` turns the Host check off, since a server
    reached over the network can't know the names it is reached by.
    ``transport`` replaces the network for the quote check, as in ``build_server``.
    """
    mcp_app = build_server(project, transport=transport).http_app(path="/")
    app = FastAPI(
        title="Watchbook",
        lifespan=mcp_app.lifespan,  # or the MCP sessions never start
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["shown"] = shown
    templates.env.globals["project_name"] = project.config.name

    def opened() -> Iterator[Register]:
        store = open_store(project)
        try:
            yield Register(project, store, transport=transport)
        finally:
            store.close()

    @app.get("/", response_class=HTMLResponse)
    def pending(request: Request, register: Annotated[Register, Depends(opened)]) -> HTMLResponse:
        proposals = register.store.list_proposals(status="pending")
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "proposals": proposals[:PENDING_SHOWN],
                "more": max(0, len(proposals) - PENDING_SHOWN),
                "total": len(proposals),
            },
        )

    def error_page(request: Request, status: int, title: str, detail: str) -> HTMLResponse:
        context = {"status": status, "title": title, "detail": detail}
        return templates.TemplateResponse(request, "error.html", context, status_code=status)

    @app.exception_handler(HTTPException)
    def http_error(request: Request, error: HTTPException) -> HTMLResponse:
        title = "Page not found" if error.status_code == 404 else "Request refused"
        return error_page(request, error.status_code, title, str(error.detail))

    @app.exception_handler(StoreError)
    def store_error(request: Request, error: StoreError) -> HTMLResponse:
        status = 503 if isinstance(error, StoreBusy) else 500
        detail = f"{store_error_code(error)}: {error}"
        return error_page(request, status, "The register can't be read", detail)

    @app.exception_handler(Exception)
    def server_error(request: Request, _error: Exception) -> HTMLResponse:
        detail = "Something went wrong. The terminal running watchbook serve has the details."
        return error_page(request, 500, "Server error", detail)

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.mount(MCP_PATH, mcp_app)

    # Middleware runs outermost last: the Host check first, then the cross-site check.
    app.add_middleware(_McpWithoutSlash)
    app.add_middleware(_SameSiteOnly)
    if not allow_remote:
        app.add_middleware(
            TrustedHostMiddleware, allowed_hosts=[*LOOPBACK_HOSTS, host_header(host)]
        )
    return app


def host_header(host: str) -> str:
    """``host`` as it appears in a Host header: an IPv6 address in brackets."""
    return f"[{host}]" if ":" in host else host


def shown(value: Any) -> str:
    """A field value for a page: text as it is, a list joined, anything else as JSON."""
    if value is None:
        return "(empty)"
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ", ".join(value)
    return json.dumps(value, ensure_ascii=False)


class _SameSiteOnly:
    """Refuse a state-changing request that a page on another site sent (ADR 16).

    A browser says where a request came from in ``Origin``, or failing that in
    ``Sec-Fetch-Site``. A request with neither, such as one from curl, didn't come
    from a page, so this lets it through: it guards against forged requests, and
    is not a sign-in. /mcp has FastMCP's own Host and Origin check, and leaves
    browser-based MCP clients to it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in SAFE_METHODS
            and not _under_mcp(scope["path"])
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


def _under_mcp(path: str) -> bool:
    return path == MCP_PATH or path.startswith(MCP_PATH + "/")


class _McpWithoutSlash:
    """Serve /mcp as /mcp/: MCP clients are given /mcp, and a mount would redirect it.

    A redirect answers a POST with 307, which not every MCP client follows.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == MCP_PATH:
            scope = {**scope, "path": MCP_PATH + "/", "raw_path": (MCP_PATH + "/").encode()}
        await self.app(scope, receive, send)
