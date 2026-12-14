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

from watchbook.sources.adapters import (
    Found,
    SearchFailed,
    SourceAdapter,
    checked_limit,
    checked_since,
)
from watchbook.sources.feeds import entries, read, text
from watchbook.sources.http import get, open_client

API = "https://export.arxiv.org/api/query"
# An ID after /abs/, old style (hep-th/9901001) or new (1706.03762), and its version.
_ID = re.compile(r"/abs/(?P<id>.+?)(?:v\d+)?$")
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
        terms = f"({query}) AND submittedDate:[{_stamp(since)} TO 999912312359]" if since else query
        params = {
            "search_query": terms,
            "max_results": str(self.limit),
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        }
        with open_client(self.transport) as client:
            response = get(client, API, source="arXiv", params=params, max_wait=self.max_wait)
        if response.status_code != 200:
            raise SearchFailed(f"arXiv answered {response.status_code}")
        # arXiv always answers with a valid feed, so one read loosely is refused.
        for entry in entries(read(response.content, source="arXiv", strict=True)):
            yield _found(query, entry)


def _stamp(since: datetime) -> str:
    """``since`` as arXiv's date filter wants it: YYYYMMDDHHMM, in UTC."""
    return since.astimezone(UTC).strftime("%Y%m%d%H%M")


def _found(query: str, entry: Mapping[str, Any]) -> Found:
    def field(name: str) -> str:
        return text(entry.get(name))

    link = field("id")
    match = _ID.search(link)
    if match is None or "/api/errors" in link:
        # arXiv reports a malformed query as a feed with one entry describing it.
        raise SearchFailed(f"arXiv refused the query: {field('summary')}")
    arxiv_id = match["id"]
    # A paper can list several DOIs, separated by spaces (arXiv's metadata guide):
    # the first is the one Found gives, and the payload keeps them all.
    listed = field("arxiv_doi")
    journal_doi = listed.split()[0].lower() if listed else ""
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
