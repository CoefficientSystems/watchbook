"""The Kaggle adapter: searches Kaggle's datasets (docs/sources.md).

The query is Kaggle's dataset search. Results come newest published first, 20 a
page, up to ``limit``. Kaggle gives only when a dataset was last updated, so
paging stops at the first one updated before ``since``: a search finds every
dataset published since then, and some older ones updated since. Credentials
are optional: a Kaggle user name and API key, both or neither, sent as HTTP
basic authentication, never in the URL, and never in a found item or an error
message.
"""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from watchbook.sources.adapters import (
    Found,
    SearchFailed,
    SourceAdapter,
    checked_limit,
    checked_since,
    mapped,
    paged,
    required,
)
from watchbook.sources.http import Answer, get, open_client, secret

API = "https://www.kaggle.com/api/v1/datasets/list"
SITE = "https://www.kaggle.com/datasets"
PER_PAGE = 20  # Kaggle's page, which it doesn't let a caller change
SNIPPET = 500


class Kaggle(SourceAdapter):
    """Searches Kaggle, with ``username`` and ``key`` if given. ``limit`` caps the results
    of one search; a rate limit shorter than ``max_wait`` seconds is waited out
    (sources/http.py)."""

    id = "kaggle"

    def __init__(
        self,
        username: str | None = None,
        key: str | None = None,
        *,
        limit: int = 100,
        max_wait: float = 60,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._username = secret(username, what="Kaggle user name")
        self._key = secret(key, what="Kaggle API key")
        if (self._username is None) != (self._key is None):
            raise ValueError("Kaggle credentials are a user name and an API key: give both")
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def __repr__(self) -> str:
        return f"Kaggle(limit={self.limit})"  # never the key

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        earliest = f"{since.astimezone(UTC):%Y-%m-%d}" if since is not None else ""
        auth = (
            httpx.BasicAuth(self._username.reveal(), self._key.reveal())
            if self._username and self._key
            else None
        )
        with open_client(self.transport, auth=auth) as client:

            def page(number: int) -> list[Any]:
                answer = get(
                    client,
                    API,
                    source="Kaggle",
                    params={"search": query, "sortBy": "published", "page": str(number)},
                    max_wait=self.max_wait,
                    credential="the credentials" if auth else "the request without credentials",
                    query_errors=(400,),
                )
                return _datasets(answer)

            datasets = paged(
                page,
                limit=self.limit,
                per_page=PER_PAGE,
                past=lambda dataset: _updated(dataset) < earliest,  # newest first
            )
        yield from mapped("Kaggle", datasets, lambda dataset: _found(query, dataset))


def _datasets(answer: Answer) -> list[Any]:
    try:
        datasets = answer.json()
    except ValueError:
        raise SearchFailed("Kaggle's answer isn't a list of datasets") from None
    if not isinstance(datasets, list):
        raise SearchFailed("Kaggle's answer isn't a list of datasets")
    return datasets  # pyright: ignore[reportUnknownVariableType]


def _updated(dataset: Any) -> str:
    """When the dataset was last updated, as YYYY-MM-DD; for something that isn't a
    dataset, or one with no date, a day after any other, so paging keeps it for
    ``mapped`` to refuse rather than taking it as older than ``since``."""
    if not isinstance(dataset, Mapping):
        return "9999-12-31"
    updated = dataset.get("lastUpdated")  # pyright: ignore[reportUnknownMemberType]
    return str(updated)[:10] if updated else "9999-12-31"  # pyright: ignore[reportUnknownArgumentType]


def _found(query: str, dataset: Mapping[str, Any]) -> Found:
    ref = str(required(dataset, "ref"))
    # Kaggle names a licence, or says Unknown when the owner gave none.
    licence = str(dataset.get("licenseName") or "")
    subtitle = " ".join(str(dataset.get("subtitle") or "").split())
    return Found(
        query=query,
        title=" ".join(str(dataset.get("title") or ref).split()),
        url=str(dataset.get("url") or f"{SITE}/{ref}"),
        external_ids={"kaggle": ref},
        date=str(required(dataset, "lastUpdated"))[:10],
        snippet=subtitle[:SNIPPET] or None,
        licence=None if licence in ("", "Unknown") else licence,
        payload=dict(dataset),
    )
