"""Serving recorded pages instead of the network, for tests and offline demos.

A folder of recorded pages has a ``manifest.json``: a list of entries with the
page's ``url``, its ``status``, its ``content_type`` and the ``file`` holding the
body, relative to the manifest. examples/frameworks/fixtures/record.py writes
one; an implementation can record its own pages the same way. Pass the result
as a Fetcher's or Register's transport, or name the manifest in the environment
variable ``WATCHBOOK_RECORDED_PAGES`` for the CLI.
"""

import json
import os
from pathlib import Path

import httpx

RECORDED_PAGES = "WATCHBOOK_RECORDED_PAGES"
"""Names a recorded pages manifest for the quote check to read instead of the network."""


class RecordedPagesUnreadable(Exception):
    """The recorded pages manifest can't be read: missing, not JSON, or not a list of pages."""


def recorded_transport(manifest: Path) -> httpx.MockTransport:
    """A transport serving the pages listed in ``manifest``; any other URL fails to connect.

    Raises RecordedPagesUnreadable when the manifest can't be read.
    """
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        pages = {entry["url"]: entry for entry in entries}
    except (OSError, UnicodeDecodeError, ValueError, TypeError, KeyError) as error:
        message = f"can't read the recorded pages manifest {manifest} ({error})"
        raise RecordedPagesUnreadable(message) from None
    folder = manifest.parent

    def serve(request: httpx.Request) -> httpx.Response:
        entry = pages.get(str(request.url))
        if entry is None:
            raise httpx.ConnectError(f"no recorded page for {request.url}", request=request)
        return httpx.Response(
            entry["status"],
            headers={"content-type": entry["content_type"]},
            content=(folder / entry["file"]).read_bytes(),
        )

    return httpx.MockTransport(serve)


def recorded_from_environment() -> httpx.MockTransport | None:
    """The recorded pages ``WATCHBOOK_RECORDED_PAGES`` names, or None to use the network.

    Every command that runs the quote check, and the MCP and web servers, choose
    their transport this way. Raises RecordedPagesUnreadable when the manifest
    can't be read.
    """
    manifest = os.environ.get(RECORDED_PAGES)
    return recorded_transport(Path(manifest)) if manifest else None
