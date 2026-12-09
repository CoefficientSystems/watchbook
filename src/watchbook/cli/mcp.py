"""``watchbook mcp``: run the MCP server over stdio for a chat agent."""

from pathlib import Path

from watchbook.cli.output import JsonOption, ProjectOption, reports_errors
from watchbook.evidence.recorded import recorded_from_environment
from watchbook.schema import load_project
from watchbook.store import open_store


class NotInstalled(Exception):
    """FastMCP isn't installed: the MCP server is the ``mcp`` extra."""


@reports_errors(also={NotInstalled: "mcp.not_installed"})
def mcp(project: ProjectOption = Path("."), as_json: JsonOption = False) -> None:
    """Run the MCP server over stdio: tools to read the register and propose changes.

    Agents can't accept: a person reviews every proposal. An agent's MCP config
    starts it (watchbook init writes one in .mcp.json). Stdout carries the
    protocol, so nothing else is printed there; with --json, an error before the
    server starts, such as a missing project or store, is printed as the
    envelope. The schema is read once, at start: restart after changing it.
    """
    # FastMCP is an extra, and slow to import, so only this command needs it.
    try:
        from watchbook.mcp import build_server
    except ModuleNotFoundError as error:
        if error.name is None or error.name.partition(".")[0] not in ("fastmcp", "mcp"):
            raise
        message = "the MCP server isn't installed: pip install --pre 'watchbook[mcp]'"
        raise NotInstalled(message) from None
    loaded = load_project(project)
    open_store(loaded).close()  # report a missing or unreadable store now, not on each call
    build_server(loaded, transport=recorded_from_environment()).run("stdio", show_banner=False)
