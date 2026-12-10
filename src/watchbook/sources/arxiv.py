"""The arXiv adapter: searches arXiv's API for preprints (docs/sources.md).

One search is one request to arXiv's Atom API. The query is arXiv's own search
syntax, as in ``ti:"attention is all you need"`` or ``cat:cs.CL AND abs:agents``.
Each entry becomes a Found item at its ``abs`` page, with its arXiv ID and a
DOI: the first journal DOI arXiv lists, else arXiv's own, ``10.48550/arxiv.``
and the ID.
"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from xml.etree.ElementTree import Element, ParseError

import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring

from watchbook import __version__
from watchbook.sources.adapters import Found, SearchFailed, SourceAdapter

API = "https://export.arxiv.org/api/query"
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}
# An ID after /abs/, old style (hep-th/9901001) or new (1706.03762), and its version.
_ID = re.compile(r"/abs/(?P<id>.+?)(?:v\d+)?$")
SNIPPET = 500


class Arxiv(SourceAdapter):
    """Searches arXiv. ``limit`` caps the results of one search, newest first."""

    id = "arxiv"
    url = "https://export.arxiv.org/api"

    def __init__(self, *, limit: int = 100, transport: httpx.BaseTransport | None = None) -> None:
        self.limit = limit
        self.transport = transport

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        terms = f"({query}) AND submittedDate:[{_stamp(since)} TO 999912312359]" if since else query
        params = {
            "search_query": terms,
            "max_results": str(self.limit),
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        }
        headers = {"user-agent": f"watchbook/{__version__}"}
        try:
            with httpx.Client(transport=self.transport, timeout=60, headers=headers) as client:
                response = client.get(API, params=params)
        except httpx.HTTPError as error:
            raise SearchFailed(f"arXiv couldn't be reached: {error}") from None
        if response.status_code == 429:
            raise SearchFailed("arXiv is limiting requests (429); search again in a few minutes")
        if response.status_code != 200:
            raise SearchFailed(f"arXiv answered {response.status_code}")
        try:
            # defusedxml refuses entity tricks (expansion bombs, external entities) in the feed.
            root = fromstring(response.content)
        except (ParseError, DefusedXmlException) as error:
            raise SearchFailed(f"arXiv's answer isn't an Atom feed: {error}") from None
        for entry in root.findall("atom:entry", NS):
            yield _found(query, entry)


def _stamp(since: datetime) -> str:
    """``since`` as arXiv's date filter wants it: YYYYMMDDHHMM, in UTC."""
    return since.astimezone(UTC).strftime("%Y%m%d%H%M")


def _found(query: str, entry: Element) -> Found:
    def text(path: str) -> str:
        return " ".join((entry.findtext(path, default="", namespaces=NS)).split())

    link = text("atom:id")
    match = _ID.search(link)
    if match is None or "/api/errors" in link:
        # arXiv reports a malformed query as a feed with one entry describing it.
        raise SearchFailed(f"arXiv refused the query: {text('atom:summary')}")
    arxiv_id = match["id"]
    # A paper can list several DOIs, separated by spaces (arXiv's metadata guide):
    # the first is the one Found gives, and the payload keeps them all.
    listed = text("arxiv:doi")
    journal_doi = listed.split()[0].lower() if listed else ""
    summary = text("atom:summary")
    payload: dict[str, Any] = {
        "id": link,
        "title": text("atom:title"),
        "summary": summary,
        "published": text("atom:published"),
        "updated": text("atom:updated"),
        "authors": [
            " ".join((author.findtext("atom:name", default="", namespaces=NS)).split())
            for author in entry.findall("atom:author", NS)
        ],
        "categories": [c.get("term") for c in entry.findall("atom:category", NS)],
        "doi": listed or None,
        "journal_ref": text("arxiv:journal_ref") or None,
        "comment": text("arxiv:comment") or None,
    }
    return Found(
        query=query,
        title=text("atom:title"),
        url=f"https://arxiv.org/abs/{arxiv_id}",
        external_ids={
            "arxiv": arxiv_id,
            "doi": journal_doi or f"10.48550/arxiv.{arxiv_id.lower()}",
        },
        date=text("atom:published")[:10] or None,
        snippet=summary[:SNIPPET] or None,
        payload=payload,
    )
