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
    checked_limit,
    checked_since,
)
from watchbook.sources.http import get, open_client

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
        self._token = (token or "").strip() or None
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def __repr__(self) -> str:
        return f"{type(self).__name__}(limit={self.limit})"  # never the token

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        headers = {"authorization": f"Bearer {self._token}"} if self._token else {}
        params: Mapping[str, str] | None = {
            "search": query,
            "sort": "createdAt",
            "direction": "-1",
            "limit": str(min(self.limit, PER_PAGE)),
            "full": "true",
        }
        url = f"{HUB}/api/{self.kind}"
        found: list[Found] = []
        earliest = f"{since.astimezone(UTC):%Y-%m-%d}" if since is not None else ""
        with open_client(self.transport, headers) as client:
            while len(found) < self.limit:
                response = get(
                    client, url, source="Hugging Face", params=params, max_wait=self.max_wait
                )
                for repository in self._repositories(response):
                    item = self._found(query, repository)
                    if (item.date or "") < earliest:
                        return iter(found[: self.limit])  # newest first: the rest are older
                    found.append(item)
                link = _NEXT.search(response.headers.get("link", ""))
                # Only the Hub's own pages: the token goes with every request.
                if link is None or not link[1].startswith(f"{HUB}/"):
                    break
                url, params = link[1], None  # the next page's address holds its cursor
        return iter(found[: self.limit])

    def _repositories(self, response: httpx.Response) -> list[Mapping[str, Any]]:
        if response.status_code == 401:
            raise SearchFailed("Hugging Face refused the token (401)")
        if response.status_code != 200:
            raise SearchFailed(f"Hugging Face answered {response.status_code}")
        try:
            repositories = response.json()
        except ValueError:
            raise SearchFailed(f"Hugging Face's answer isn't a list of {self.kind}") from None
        if not isinstance(repositories, list):
            raise SearchFailed(f"Hugging Face's answer isn't a list of {self.kind}")
        return repositories  # pyright: ignore[reportUnknownVariableType]

    def _found(self, query: str, repository: Mapping[str, Any]) -> Found:
        name = str(repository["id"])
        path = name if self.kind == "models" else f"{self.kind}/{name}"
        description = " ".join(str(repository.get("description") or "").split())
        return Found(
            query=query,
            title=name,
            url=f"{HUB}/{path}",
            external_ids={"huggingface": path},
            date=str(repository.get("createdAt") or "")[:10] or None,
            snippet=description[:SNIPPET] or None,
            licence=_licence(repository),
            payload=dict(repository),
        )


def _licence(repository: Mapping[str, Any]) -> str | None:
    """The licence the repository's tags give, as the Hub names it (``license:mit``)."""
    tags = repository.get("tags") or []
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
