"""The Hugging Face adapters: search the Hub's datasets, and its models (docs/sources.md).

Two adapters, as a dataset and a model can share a name: ``huggingface-datasets``
and ``huggingface-models``. The query is the Hub's search, which matches words
in a repository's name, not its description. Results come newest first, by when
the repository was created, and paging stops at ``limit`` or at the first one
created before ``since``. A token is optional; it is sent in the Authorization
header, never in the URL, and never appears in a found item or an error message.
"""

import re
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx

from watchbook.sources.adapters import (
    Found,
    SearchFailed,
    SourceAdapter,
    Unreadable,
    checked_limit,
    checked_since,
    mapped,
    paged,
    required,
)
from watchbook.sources.http import Answer, get, open_client, secret

HUB = "https://huggingface.co"
PER_PAGE = 100
SNIPPET = 500
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class _HubSearch(SourceAdapter):
    """A search of one kind of Hub repository, with ``token`` if given. ``limit`` caps
    the results of one search; a rate limit shorter than ``max_wait`` seconds is
    waited out (sources/http.py)."""

    kind: ClassVar[str]  # the Hub's path for this kind: datasets or models

    def __init__(
        self,
        token: str | None = None,
        *,
        limit: int = 100,
        max_wait: float = 60,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token = secret(token, what="Hugging Face token")
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def __repr__(self) -> str:
        return f"{type(self).__name__}(limit={self.limit})"  # never the token

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        headers = {"authorization": f"Bearer {self._token.reveal()}"} if self._token else {}
        per_page = min(self.limit, PER_PAGE)
        # The first page's address and query; each page's answer links the next.
        ask: list[tuple[str, Mapping[str, str] | None]] = [
            (
                f"{HUB}/api/{self.kind}",
                {
                    "search": query,
                    "sort": "createdAt",
                    "direction": "-1",
                    "limit": str(per_page),
                    "full": "true",
                },
            )
        ]
        earliest = f"{since.astimezone(UTC):%Y-%m-%d}" if since is not None else ""
        with open_client(self.transport, headers) as client:

            def page(number: int) -> list[Any]:
                if not ask:
                    return []  # the last page had no next link
                url, params = ask.pop()
                answer = get(
                    client,
                    url,
                    source="Hugging Face",
                    params=params,
                    max_wait=self.max_wait,
                    credential="the token" if self._token else "the request without a token",
                )
                link = _NEXT.search(answer.headers.get("link", ""))
                # Only the Hub's own pages: the token goes with every request.
                if link is not None and link[1].startswith(f"{HUB}/"):
                    ask.append((link[1], None))  # the next page's address holds its cursor
                return self._repositories(answer)

            repositories = paged(
                page,
                limit=self.limit,
                per_page=1,  # a page can be short; only a missing next link ends the search
                past=lambda repository: _created(repository) < earliest,  # newest first
            )
        yield from mapped(
            "Hugging Face", repositories, lambda repository: self._found(query, repository)
        )

    def _repositories(self, answer: Answer) -> list[Any]:
        try:
            repositories = answer.json()
        except ValueError:
            raise SearchFailed(f"Hugging Face's answer isn't a list of {self.kind}") from None
        if not isinstance(repositories, list):
            raise SearchFailed(f"Hugging Face's answer isn't a list of {self.kind}")
        return repositories  # pyright: ignore[reportUnknownVariableType]

    def _found(self, query: str, repository: Mapping[str, Any]) -> Found:
        name = str(required(repository, "id"))
        path = name if self.kind == "models" else f"{self.kind}/{name}"
        description = " ".join(str(repository.get("description") or "").split())
        return Found(
            query=query,
            title=name,
            url=f"{HUB}/{path}",
            external_ids={"huggingface": path},
            date=str(required(repository, "createdAt"))[:10],
            snippet=description[:SNIPPET] or None,
            licence=_licence(repository),
            payload=dict(repository),
        )


def _created(repository: Any) -> str:
    """When the repository was created, as YYYY-MM-DD; for something that isn't a
    repository, or one with no date, a day after any other, so paging keeps it for
    ``mapped`` to refuse rather than taking it as older than ``since``."""
    if not isinstance(repository, Mapping):
        return "9999-12-31"
    created = repository.get("createdAt")  # pyright: ignore[reportUnknownMemberType]
    return str(created)[:10] if created else "9999-12-31"  # pyright: ignore[reportUnknownArgumentType]


def _licence(repository: Mapping[str, Any]) -> str | None:
    """The licence the repository's tags give, as the Hub names it (``license:mit``)."""
    tags = repository.get("tags") or []
    if not isinstance(tags, list):
        raise Unreadable("its 'tags' isn't a list")
    named = [str(t).removeprefix("license:") for t in tags if str(t).startswith("license:")]
    return named[0] if named else None


class HuggingFaceDatasets(_HubSearch):
    """Searches the Hugging Face Hub's datasets."""

    id = "huggingface-datasets"
    kind = "datasets"


class HuggingFaceModels(_HubSearch):
    """Searches the Hugging Face Hub's models."""

    id = "huggingface-models"
    kind = "models"
