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
)
from watchbook.sources.http import get, open_client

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
        self._username = (username or "").strip() or None
        self._key = (key or "").strip() or None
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
        found: list[Found] = []
        with open_client(self.transport) as client:
            if self._username and self._key:
                client.auth = httpx.BasicAuth(self._username, self._key)
            page = 1
            while len(found) < self.limit:
                params = {"search": query, "sortBy": "published", "page": str(page)}
                response = get(client, API, source="Kaggle", params=params, max_wait=self.max_wait)
                datasets = self._datasets(response)
                for dataset in datasets:
                    item = _found(query, dataset)
                    if (item.date or "") < earliest:
                        return iter(found[: self.limit])  # the rest were published earlier still
                    found.append(item)
                if len(datasets) < PER_PAGE:
                    break
                page += 1
        return iter(found[: self.limit])

    def _datasets(self, response: httpx.Response) -> list[Mapping[str, Any]]:
        if response.status_code in (401, 403):
            raise SearchFailed(f"Kaggle refused the credentials ({response.status_code})")
        if response.status_code == 400:
            raise SearchFailed(f"Kaggle refused the query: {_message(response)}")
        if response.status_code != 200:
            raise SearchFailed(f"Kaggle answered {response.status_code}")
        try:
            datasets = response.json()
        except ValueError:
            raise SearchFailed("Kaggle's answer isn't a list of datasets") from None
        if not isinstance(datasets, list):
            raise SearchFailed("Kaggle's answer isn't a list of datasets")
        return datasets  # pyright: ignore[reportUnknownVariableType]


def _message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message", ""))
    except ValueError:
        return ""


def _found(query: str, dataset: Mapping[str, Any]) -> Found:
    ref = str(dataset["ref"])
    # Kaggle names a licence, or says Unknown when the owner gave none.
    licence = str(dataset.get("licenseName") or "")
    subtitle = " ".join(str(dataset.get("subtitle") or "").split())
    return Found(
        query=query,
        title=" ".join(str(dataset.get("title") or ref).split()),
        url=str(dataset.get("url") or f"{SITE}/{ref}"),
        external_ids={"kaggle": ref},
        date=str(dataset.get("lastUpdated") or "")[:10] or None,
        snippet=subtitle[:SNIPPET] or None,
        licence=None if licence in ("", "Unknown") else licence,
        payload=dict(dataset),
    )
