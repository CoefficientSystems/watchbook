"""The OpenAlex adapter: searches OpenAlex's works for papers (docs/sources.md).

An API key is optional: OpenAlex answers without one, on a small daily budget,
and a free key raises it tenfold. A key is the user's own: it is sent in the
Authorization header, never in the URL, so it stays out of logs, and it never
appears in a found item or an error message. The query is OpenAlex's full-text search. A
search pages through the results by page number, up to ``limit``.
"""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any, cast

import httpx

from watchbook.sources import ids
from watchbook.sources.adapters import (
    Found,
    SearchFailed,
    SourceAdapter,
    Unreadable,
    checked_limit,
    checked_since,
    mapped,
    nested,
    paged,
    required,
)
from watchbook.sources.http import Answer, get, open_client, secret

API = "https://api.openalex.org/works"
PER_PAGE = 100  # OpenAlex's most per page
SNIPPET = 500
# Only the fields a found item is made from, so the payload holds a few KB a work, not 25.
FIELDS = (
    "id,doi,title,publication_date,ids,primary_location,best_oa_location,abstract_inverted_index"
)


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
        self._api_key = secret(api_key, what="OpenAlex API key")
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def __repr__(self) -> str:
        return f"OpenAlex(limit={self.limit})"  # never the key

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        per_page = min(self.limit, PER_PAGE)
        params = {"search": query, "per_page": str(per_page), "select": FIELDS}
        if since is not None:
            params["filter"] = f"from_publication_date:{since.astimezone(UTC):%Y-%m-%d}"
        # The key goes in a header, never the URL, so no message or log shows it.
        key = self._api_key
        headers = {"authorization": f"Bearer {key.reveal()}"} if key else {}
        hint = "" if key else "; a free API key from openalex.org raises the limit tenfold"
        with open_client(self.transport, headers) as client:

            def page(number: int) -> list[Any]:
                answer = get(
                    client,
                    API,
                    source="OpenAlex",
                    params={**params, "page": str(number)},
                    max_wait=self.max_wait,
                    hint=hint,
                    credential="the API key" if key else "the request without an API key",
                )
                return _works(answer)

            works = paged(page, limit=self.limit, per_page=per_page)
        yield from mapped("OpenAlex", works, lambda work: _found(query, work))


def _works(answer: Answer) -> list[Any]:
    try:
        results = answer.json()["results"]
    except (ValueError, KeyError, TypeError):
        raise SearchFailed("OpenAlex's answer isn't a list of works") from None
    if not isinstance(results, list):
        raise SearchFailed("OpenAlex's answer isn't a list of works")
    return results  # pyright: ignore[reportUnknownVariableType]


def _found(query: str, work: Mapping[str, Any]) -> Found | None:
    if not work.get("title"):
        return None  # nothing to triage
    ids_given = nested(work, "ids")
    external: dict[str, str] = {"openalex": str(required(work, "id")).rsplit("/", 1)[-1]}
    if doi := work.get("doi"):
        external["doi"] = ids.doi(str(doi))
    if arxiv := ids_given.get("arxiv"):
        external["arxiv"] = ids.arxiv(str(arxiv))
    landing = nested(work, "primary_location").get("landing_page_url")
    # The page a reviewer can read: arXiv's abstract page, the publisher's, the DOI.
    url = (
        f"https://arxiv.org/abs/{external['arxiv']}"
        if "arxiv" in external
        else landing or work.get("doi") or str(work["id"])
    )
    abstract = _abstract(work.get("abstract_inverted_index"))
    # OpenAlex's own licence names (cc-by, cc-by-nc), on the version it links or the open one.
    licence = nested(work, "primary_location").get("license") or nested(
        work, "best_oa_location"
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


def _abstract(inverted: Any) -> str:
    """The abstract, from the word-to-positions index OpenAlex gives instead of text."""
    if not inverted:
        return ""
    if not isinstance(inverted, Mapping) or not all(
        isinstance(positions, list) and all(isinstance(n, int) for n in positions)  # pyright: ignore[reportUnknownVariableType]
        for positions in inverted.values()  # pyright: ignore[reportUnknownVariableType]
    ):
        raise Unreadable("its abstract isn't an index of words to positions")
    index = cast(Mapping[str, list[int]], inverted)
    at = {position: str(word) for word, positions in index.items() for position in positions}
    return " ".join(at[n] for n in sorted(at))
