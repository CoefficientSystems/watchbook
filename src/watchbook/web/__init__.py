"""Review UI: a FastAPI app with Jinja templates and htmx, serving the MCP server at /mcp."""

from watchbook.web.app import create_app

__all__ = ["create_app"]
