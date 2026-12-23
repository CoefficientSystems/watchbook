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
    mapped,
    nested,
    paged,
    required,
)
from watchbook.sources.http import Answer, get, open_client, secret

API = "https://api.github.com/search/repositories"
PER_PAGE = 100  # GitHub's most per page
MOST = 1_000  # GitHub's most for one search; paging past it is refused with a 422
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
        self._token = secret(token, what="GitHub token")
        self.limit = checked_limit(limit)
        if self.limit > MOST:
            raise ValueError(f"limit must be at most {MOST:,}, as GitHub gives, not {limit}")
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
            headers["authorization"] = f"Bearer {self._token.reveal()}"
        with open_client(self.transport, headers) as client:

            def page(number: int) -> list[Any]:
                answer = get(
                    client,
                    API,
                    source="GitHub",
                    params={"q": terms, "per_page": str(per_page), "page": str(number)},
                    max_wait=self.max_wait,
                    hint="" if self._token else "; a GitHub token raises the limit",
                    credential="the token" if self._token else "the request without a token",
                    query_errors=(422,),  # a query GitHub can't parse
                )
                return _repositories(answer)

            repositories = paged(page, limit=self.limit, per_page=per_page)
        yield from mapped("GitHub", repositories, lambda repository: _found(query, repository))


def _repositories(answer: Answer) -> list[Any]:
    try:
        found = answer.json()
        items = found["items"]
    except (ValueError, KeyError, TypeError):
        raise SearchFailed("GitHub's answer isn't a list of repositories") from None
    if not isinstance(items, list):
        raise SearchFailed("GitHub's answer isn't a list of repositories")
    if found.get("incomplete_results") is True:
        raise SearchFailed("GitHub's search timed out and gave only some results; search again")
    return items  # pyright: ignore[reportUnknownVariableType]


def _found(query: str, repository: Mapping[str, Any]) -> Found:
    licence = nested(repository, "license")
    spdx = licence.get("spdx_id")
    # GitHub says NOASSERTION for a licence file it can't identify; its name says "Other".
    named = spdx if spdx and spdx != "NOASSERTION" else licence.get("name")
    description = " ".join(str(repository.get("description") or "").split())
    return Found(
        query=query,
        title=str(required(repository, "full_name")),
        url=str(required(repository, "html_url")),
        external_ids={"github": str(repository["full_name"])},
        date=str(repository.get("created_at") or "")[:10] or None,
        snippet=description[:SNIPPET] or None,
        licence=named or None,
        payload=dict(repository),
    )
