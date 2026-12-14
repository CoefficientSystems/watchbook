"""The OpenAlex adapter: searches OpenAlex's works for papers (docs/sources.md).

An API key is optional: OpenAlex answers without one, on a small daily budget,
and a free key raises it tenfold. A key is the user's own: it is sent in the
Authorization header, never in the URL, so it stays out of logs, and it never
appears in a found item or an error message. The query is OpenAlex's full-text search. A
search pages through the results by page number, up to ``limit``.
"""

import re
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

API = "https://api.openalex.org/works"
PER_PAGE = 100  # OpenAlex's most per page
SNIPPET = 500
_ARXIV = re.compile(r"arxiv\.org/abs/(?P<id>.+?)(?:v\d+)?$")


class OpenAlex(SourceAdapter):
    """Searches OpenAlex, with ``api_key`` if given. ``limit`` caps the results of one search;
    a rate limit shorter than ``max_wait`` seconds is waited out (sources/http.py)."""

    id = "openalex"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        limit: int = 100,
        max_wait: float = 60,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def __repr__(self) -> str:
        return f"OpenAlex(limit={self.limit})"  # never the key

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        params = {"search": query, "per_page": str(min(self.limit, PER_PAGE))}
        if since is not None:
            params["filter"] = f"from_publication_date:{since.astimezone(UTC):%Y-%m-%d}"
        # The key goes in a header, never the URL, so no message or log shows it.
        headers = {"authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        works: list[Mapping[str, Any]] = []
        with open_client(self.transport, headers) as client:
            page = 1
            while len(works) < self.limit:
                found = self._page(client, {**params, "page": str(page)})
                works += found
                if len(found) < int(params["per_page"]):
                    break
                page += 1
        for work in works[: self.limit]:
            if not isinstance(work, Mapping):
                raise SearchFailed("OpenAlex's answer holds something that isn't a work")
            if not work.get("title"):  # a work without one can't be shown for triage
                continue
            try:
                found = _found(query, work)
            except (KeyError, TypeError, ValueError) as error:
                # A work missing its ID, or with a date that isn't a day: nonsense from OpenAlex.
                which = work.get("id") or "with no ID"
                raise SearchFailed(
                    f"OpenAlex gave a work Watchbook can't read ({which}): {error}"
                ) from None
            yield found

    def _page(self, client: httpx.Client, params: Mapping[str, str]) -> list[Mapping[str, Any]]:
        hint = (
            "" if self._api_key else "; a free API key from openalex.org raises the limit tenfold"
        )
        response = get(
            client, API, source="OpenAlex", params=params, max_wait=self.max_wait, hint=hint
        )
        if response.status_code in (401, 403):
            refused = "the API key" if self._api_key else "the request without an API key"
            raise SearchFailed(f"OpenAlex refused {refused} ({response.status_code})")
        if response.status_code != 200:
            raise SearchFailed(f"OpenAlex answered {response.status_code}")
        try:
            results = response.json()["results"]
        except (ValueError, KeyError, TypeError):
            raise SearchFailed("OpenAlex's answer isn't a list of works") from None
        if not isinstance(results, list):
            raise SearchFailed("OpenAlex's answer isn't a list of works")
        return results  # pyright: ignore[reportUnknownVariableType]


def _found(query: str, work: Mapping[str, Any]) -> Found:
    ids: Mapping[str, Any] = work.get("ids") or {}
    external: dict[str, str] = {"openalex": str(work["id"]).rsplit("/", 1)[-1]}
    if doi := work.get("doi"):
        external["doi"] = str(doi).removeprefix("https://doi.org/").lower()
    arxiv = _ARXIV.search(str(ids.get("arxiv") or ""))
    if arxiv:
        external["arxiv"] = arxiv["id"]
    landing = (work.get("primary_location") or {}).get("landing_page_url")
    # The page a reviewer can read: arXiv's abstract page, the publisher's, the DOI.
    url = (
        f"https://arxiv.org/abs/{external['arxiv']}"
        if "arxiv" in external
        else landing or work.get("doi") or str(work["id"])
    )
    abstract = _abstract(work.get("abstract_inverted_index"))
    # OpenAlex's own licence names (cc-by, cc-by-nc), on the version it links or the open one.
    licence = (work.get("primary_location") or {}).get("license") or (
        work.get("best_oa_location") or {}
    ).get("license")
    return Found(
        query=query,
        title=" ".join(str(work["title"]).split()),
        url=url,
        external_ids=external,
        date=work.get("publication_date"),
        snippet=abstract[:SNIPPET] or None,
        licence=licence,
        payload=dict(work),
    )


def _abstract(inverted: Mapping[str, list[int]] | None) -> str:
    """The abstract, from the word-to-positions index OpenAlex gives instead of text."""
    if not inverted:
        return ""
    at = {position: word for word, positions in inverted.items() for position in positions}
    return " ".join(at[n] for n in sorted(at))
