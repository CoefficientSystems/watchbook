"""``watchbook serve``: run the review UI and the MCP server in one local process."""

import copy
import errno
import ipaddress
import os
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from watchbook.cli.output import JsonOption, ProjectOption, reports_errors
from watchbook.cli.records import RECORDED_PAGES
from watchbook.evidence.recorded import recorded_transport
from watchbook.schema import load_project
from watchbook.store import open_store

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

# The packages `serve` imports: the `web` extra and the `mcp` extra it includes.
WEB_PACKAGES = ("fastapi", "jinja2", "uvicorn", "starlette", "fastmcp", "mcp")

Resolver = Callable[[str], list[str]]


class NotInstalled(Exception):
    """The review UI isn't installed: it is the ``web`` extra."""


class NotLoopback(Exception):
    """The host isn't a loopback address, and --allow-remote wasn't given."""


class PortInUse(Exception):
    """Another process is listening on the port."""


class CannotListen(Exception):
    """The server can't listen on the host and port, for a reason other than a port in use."""


def resolve(host: str) -> list[str]:
    """Every address ``host`` resolves to, through the local resolver."""
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def is_loopback(host: str, resolver: Resolver = resolve) -> bool:
    """Whether ``host`` is a loopback address, or the name ``localhost`` resolving only to them.

    Any other name is not loopback, whatever it resolves to: only ``localhost``
    is looked up, and every address it gives must be loopback, as the fetcher
    checks every address of a host (ADR 12).
    """
    if host.lower() == "localhost":
        try:
            addresses = resolver(host)
        except OSError:
            return False
        return bool(addresses) and all(_loopback_address(address) for address in addresses)
    return _loopback_address(host)


def _loopback_address(text: str) -> bool:
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])  # drop an IPv6 zone
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def bind(host: str, port: int) -> socket.socket:
    """A socket listening on ``host`` and ``port``, so a failure is reported before start.

    ``socket.create_server`` sets SO_REUSEADDR, so a restart right after the last
    one doesn't wait for old connections to time out. On macOS it also lets this
    bind a loopback address while another process listens on the same port on
    every address (0.0.0.0), which then goes undetected; docs/cli.md says so.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        family, _, _, _, address = infos[0]
        return socket.create_server(address, family=family)
    except OSError as error:  # socket.gaierror, from resolving the host, is one too
        if error.errno == errno.EADDRINUSE:
            message = f"port {port} on {host} is in use: choose another with --port"
            raise PortInUse(message) from None
        reason = error.strerror or str(error)
        raise CannotListen(f"can't listen on {host} port {port}: {reason}") from None


def run(app: Any, sock: socket.socket) -> None:
    """Serve ``app`` on ``sock`` until interrupted, logging every request to stderr."""
    import uvicorn
    from uvicorn.config import LOGGING_CONFIG

    # uvicorn logs requests to stdout; docs/cli.md keeps stdout for the --json envelope.
    log_config = copy.deepcopy(LOGGING_CONFIG)
    for handler in log_config["handlers"].values():
        handler["stream"] = "ext://sys.stderr"
    config = uvicorn.Config(app, log_level="info", log_config=log_config)
    uvicorn.Server(config).run(sockets=[sock])


def warning(url: str) -> str:
    """What --allow-remote prints on every start, as docs/cli.md quotes it."""
    return (
        f"warning: serving on {url} with no sign-in.\n"
        "Anyone who can reach this address can read the register,\n"
        "propose changes, accept or reject proposals in the review UI,\n"
        "and, through /mcp, make Watchbook fetch web pages it cites.\n"
        "Use --allow-remote only on a network you trust."
    )


@reports_errors(
    also={
        NotInstalled: "serve.not_installed",
        NotLoopback: "serve.not_loopback",
        PortInUse: "serve.port_in_use",
        CannotListen: "serve.cannot_listen",
    }
)
def serve(
    project: ProjectOption = Path("."),
    host: Annotated[
        str,
        typer.Option("--host", help="The address to listen on. Loopback unless --allow-remote."),
    ] = DEFAULT_HOST,
    port: Annotated[int, typer.Option("--port", min=0, max=65535, help="The port.")] = DEFAULT_PORT,
    allow_remote: Annotated[
        bool,
        typer.Option(
            "--allow-remote",
            help=(
                "Allow a non-loopback --host. There is no sign-in:"
                " anyone who can reach it can use it."
            ),
        ),
    ] = False,
    as_json: JsonOption = False,
) -> None:
    """Run the review UI and the MCP server (at /mcp) in one local process.

    It listens on 127.0.0.1 by default and refuses any address that isn't
    loopback unless --allow-remote is given, since there is no sign-in yet. With
    --json, an error before the server starts, such as a missing project or a
    port in use, is printed as the envelope. The schema is read once, at start:
    restart after changing it.
    """
    # The web stack is an extra, and slow to import, so only this command needs it.
    try:
        from watchbook.web import create_app
    except ModuleNotFoundError as error:
        if error.name is None or error.name.partition(".")[0] not in WEB_PACKAGES:
            raise
        message = "the review UI isn't installed: pip install --pre 'watchbook[web]'"
        raise NotInstalled(message) from None
    loaded = load_project(project)
    open_store(loaded).close()  # report a missing or unreadable store now, not on each request
    loopback = is_loopback(host)
    if not loopback and not allow_remote:
        message = (
            f"{host} isn't a loopback address: pass --allow-remote to serve it, with no sign-in"
        )
        raise NotLoopback(message)
    recorded = os.environ.get(RECORDED_PAGES)
    transport = recorded_transport(Path(recorded)) if recorded else None
    app = create_app(loaded, transport=transport, host=host, allow_remote=not loopback)
    sock = bind(host, port)
    bound_host, bound_port = sock.getsockname()[:2]
    url = f"http://{'[' + bound_host + ']' if ':' in bound_host else bound_host}:{bound_port}/"
    if not loopback:
        typer.echo(warning(url), err=True)
    typer.echo(
        f"Serving {loaded.config.name} at {url} (MCP at {url}mcp). Press Ctrl+C to stop.", err=True
    )
    run(app, sock)
