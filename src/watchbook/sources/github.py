"""The GitHub adapter: searches GitHub's repositories (docs/sources.md).

The query is GitHub's repository search syntax, as in ``topic:llm stars:>50``,
and ``since`` adds a ``created:>=`` qualifier, so a search finds repositories
created since then. It pages through the results, 100 at a time, up to
``limit``; GitHub gives at most 1,000 for one search. A token is optional: it
raises GitHub's search limit from 10 requests a minute to 30. It is sent in the
Authorization header, never in the URL, and never appears in a found item or an
error message.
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

API = "https://api.github.com/search/repositories"
PER_PAGE = 100  # GitHub's most per page
SNIPPET = 500


class GitHub(SourceAdapter):
    """Searches GitHub, with ``token`` if given. ``limit`` caps the results of one search;
    a rate limit shorter than ``max_wait`` seconds is waited out (sources/http.py)."""

    id = "github"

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
        return f"GitHub(limit={self.limit})"  # never the token

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        terms = f"{query} created:>={since.astimezone(UTC):%Y-%m-%d}" if since else query
        per_page = min(self.limit, PER_PAGE)
        headers = {
            "accept": "application/vnd.github+json",
            "x-github-api-version": "2022-11-28",
        }
        if self._token:
            headers["authorization"] = f"Bearer {self._token}"
        hint = "" if self._token else "; a GitHub token raises the limit"
        repositories: list[Mapping[str, Any]] = []
        with open_client(self.transport, headers) as client:
            page = 1
            while len(repositories) < self.limit:
                params = {"q": terms, "per_page": str(per_page), "page": str(page)}
                response = get(
                    client, API, source="GitHub", params=params, max_wait=self.max_wait, hint=hint
                )
                items = self._items(response)
                repositories += items
                if len(items) < per_page:
                    break
                page += 1
        for repository in repositories[: self.limit]:
            yield _found(query, repository)

    def _items(self, response: httpx.Response) -> list[Mapping[str, Any]]:
        if response.status_code == 401:
            raise SearchFailed("GitHub refused the token (401)")
        if response.status_code == 422:  # a query GitHub can't parse, or paging past 1,000
            raise SearchFailed(f"GitHub refused the query: {_message(response)}")
        if response.status_code != 200:
            raise SearchFailed(f"GitHub answered {response.status_code}")
        try:
            answer = response.json()
            items = answer["items"]
        except (ValueError, KeyError, TypeError):
            raise SearchFailed("GitHub's answer isn't a list of repositories") from None
        if not isinstance(items, list):
            raise SearchFailed("GitHub's answer isn't a list of repositories")
        if answer.get("incomplete_results") is True:
            raise SearchFailed("GitHub's search timed out and gave only some results; search again")
        return items  # pyright: ignore[reportUnknownVariableType]


def _message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message", ""))
    except ValueError:
        return ""


def _found(query: str, repository: Mapping[str, Any]) -> Found:
    licence: Mapping[str, Any] = repository.get("license") or {}
    spdx = licence.get("spdx_id")
    # GitHub says NOASSERTION for a licence file it can't identify; its name says "Other".
    named = spdx if spdx and spdx != "NOASSERTION" else licence.get("name")
    description = " ".join(str(repository.get("description") or "").split())
    return Found(
        query=query,
        title=str(repository["full_name"]),
        url=str(repository["html_url"]),
        external_ids={"github": str(repository["full_name"])},
        date=str(repository.get("created_at") or "")[:10] or None,
        snippet=description[:SNIPPET] or None,
        licence=named or None,
        payload=dict(repository),
    )
