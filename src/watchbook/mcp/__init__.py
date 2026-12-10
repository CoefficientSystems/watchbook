"""MCP server: read, propose and triage tools only, never accept.

``watchbook mcp`` runs it over stdio. To serve it over HTTP inside another ASGI
app, mount ``build_server(project).http_app(path="/")`` and give the parent
app that app's ``lifespan``, or the MCP sessions never start.
"""

from watchbook.mcp.server import TOOLS, build_server

__all__ = ["TOOLS", "build_server"]
