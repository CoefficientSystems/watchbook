"""Recording a source's answers once, and replaying them in tests, for any adapter.

Tests never touch the network. ``record`` runs one search through an adapter
over the network and saves each answer's body; ``replaying`` serves those
bodies back, in order, to the same adapter in a test. Recording through the
adapter itself means the fixtures answer the adapter's own requests. Record
without credentials, so no key or token can reach a fixture.
"""

from collections.abc import Callable
from pathlib import Path

import httpx

from watchbook.sources.adapters import SourceAdapter

type Adapter = Callable[[httpx.BaseTransport], SourceAdapter]
"""An adapter made with the transport it asks through."""


class Saving(httpx.BaseTransport):
    """The network, keeping each answer's body."""

    def __init__(self) -> None:
        self.network = httpx.HTTPTransport()
        self.bodies: list[bytes] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self.network.handle_request(request)
        self.bodies.append(response.read())
        return response

    def close(self) -> None:
        self.network.close()


def pages(first: Path) -> list[Path]:
    """The files a recorded search was saved to: ``first``, then ``-2``, ``-3`` and so on."""
    found = [first]
    while (more := first.with_stem(f"{first.stem}-{len(found) + 1}")).exists():
        found.append(more)
    return found


def record(adapter: Adapter, query: str, first: Path) -> list[Path]:
    """Search for ``query`` over the network and save each answer, the first to ``first``
    and any further pages beside it (``-2``, ``-3``). Raises what the search raises,
    SearchFailed included, having saved nothing."""
    saving = Saving()
    try:
        list(adapter(saving).search(query, None))
    finally:
        saving.close()
    first.parent.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    for number, body in enumerate(saving.bodies, start=1):
        path = first if number == 1 else first.with_stem(f"{first.stem}-{number}")
        path.write_bytes(body)
        saved.append(path)
    return saved


def replaying(*paths: Path) -> httpx.MockTransport:
    """A transport answering each request with the next of ``paths``, as recorded.

    A request past the last file fails the test, as the adapter asked for more
    than was recorded.
    """
    bodies = [path.read_bytes() for path in paths]
    served: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        served.append(request)
        if len(served) > len(bodies):
            raise AssertionError(f"asked for answer {len(served)}, but {len(bodies)} were recorded")
        return httpx.Response(200, content=bodies[len(served) - 1])

    return httpx.MockTransport(serve)
