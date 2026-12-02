"""The MCP server for the project in the current folder, for ``fastmcp dev inspector``.

The repository's ``fastmcp.json`` points here and runs it in ``examples/frameworks``,
so ``fastmcp dev inspector`` from the repository root needs no arguments. As with
``watchbook mcp``, ``WATCHBOOK_RECORDED_PAGES`` replaces the network for the quote check.
"""

import os
from pathlib import Path

from watchbook.cli.records import RECORDED_PAGES
from watchbook.evidence.recorded import recorded_transport
from watchbook.mcp.server import build_server
from watchbook.schema import load_project

recorded = os.environ.get(RECORDED_PAGES)
transport = recorded_transport(Path(recorded)) if recorded else None
mcp = build_server(load_project(Path(".")), transport=transport)
