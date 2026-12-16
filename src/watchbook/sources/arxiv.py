"""The arXiv adapter: searches arXiv's API for preprints (docs/sources.md).

One search is one request to arXiv's Atom API. The query is arXiv's own search
syntax, as in ``ti:"attention is all you need"`` or ``cat:cs.CL AND abs:agents``.
Each entry becomes a Found item at its ``abs`` page, with its arXiv ID and a
DOI: the first journal DOI arXiv lists, else arXiv's own, ``10.48550/arxiv.``
and the ID.
"""

import re
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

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
)
from watchbook.sources.feeds import entries, read, text
from watchbook.sources.http import get, open_client

API = "https://export.arxiv.org/api/query"
# arXiv's date filter needs an upper bound; this one means none.
NO_UPPER_BOUND = "999912312359"
# An abstract page's address, as each entry's ID gives it.
_ABS = re.compile(r"^https?://arxiv\.org/abs/.+")
SNIPPET = 500


class Arxiv(SourceAdapter):
    """Searches arXiv. ``limit`` caps the results of one search, newest first; a rate
    limit shorter than ``max_wait`` seconds is waited out (sources/http.py)."""

    id = "arxiv"

    def __init__(
        self,
        *,
        limit: int = 100,
        max_wait: float = 60,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        terms = (
            f"({query}) AND submittedDate:[{_stamp(since)} TO {NO_UPPER_BOUND}]" if since else query
        )
        params = {
            "search_query": terms,
            "max_results": str(self.limit),
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        }
        with open_client(self.transport) as client:
            answer = get(client, API, source="arXiv", params=params, max_wait=self.max_wait)
        # arXiv always answers with a valid feed, so one read loosely is refused.
        feed = entries(read(answer.content, source="arXiv", strict=True))
        yield from mapped("arXiv", feed, lambda entry: _found(query, entry))


def _stamp(since: datetime) -> str:
    """``since`` as arXiv's date filter wants it: YYYYMMDDHHMM, in UTC."""
    return since.astimezone(UTC).strftime("%Y%m%d%H%M")


def _found(query: str, entry: Mapping[str, Any]) -> Found | None:
    def field(name: str) -> str:
        return text(entry.get(name))

    link = field("id")
    if "arxiv.org/api/errors" in link:
        # arXiv reports a malformed query as a feed with one entry describing it.
        raise SearchFailed(f"arXiv refused the query: {field('summary')}")
    if not _ABS.match(link):
        raise Unreadable(f"its ID isn't an abstract page: {link!r}")
    if not field("title"):
        return None  # nothing to triage
    arxiv_id = ids.arxiv(link)
    # A paper can list several DOIs, separated by spaces (arXiv's metadata guide):
    # the first is the one Found gives, and the payload keeps them all.
    listed = field("arxiv_doi")
    journal_doi = ids.doi(listed.split()[0]) if listed else ""
    summary = field("summary")
    payload: dict[str, Any] = {
        "id": link,
        "title": field("title"),
        "summary": summary,
        "published": field("published"),
        "updated": field("updated"),
        "authors": [text(author.get("name")) for author in entry.get("authors", [])],
        "categories": [tag.get("term") for tag in entry.get("tags", [])],
        "doi": listed or None,
        "journal_ref": field("arxiv_journal_ref") or None,
        "comment": field("arxiv_comment") or None,
    }
    return Found(
        query=query,
        title=field("title"),
        url=f"https://arxiv.org/abs/{arxiv_id}",
        external_ids={
            "arxiv": arxiv_id,
            "doi": journal_doi or f"10.48550/arxiv.{arxiv_id.lower()}",
        },
        date=field("published")[:10] or None,
        snippet=summary[:SNIPPET] or None,
        payload=payload,
    )
