"""The MCP server for the project in the current folder, for ``fastmcp dev inspector``.

The repository's ``fastmcp.json`` points here and runs it in ``examples/frameworks``,
so ``fastmcp dev inspector`` from the repository root needs no arguments. As with
``watchbook mcp``, ``WATCHBOOK_RECORDED_PAGES`` replaces the network for the quote check.
"""

from pathlib import Path

from watchbook.evidence.recorded import recorded_from_environment
from watchbook.mcp.server import build_server
from watchbook.schema import load_project

mcp = build_server(load_project(Path(".")), transport=recorded_from_environment())
