"""The RSS adapter: reads any RSS or Atom feed (docs/sources.md).

The query is the feed's address, so one adapter serves every feed. A search reads
the feed once and gives its entries in the feed's order, up to ``limit``,
leaving out those published before ``since``; an entry with no date is kept, as
nothing says it is old. An entry with no link or no title is left out. Its
licence is the feed's Creative Commons licence, if it names one. A slightly
broken feed is read anyway (sources/feeds.py).

A link's tracking parameters (``utm_*`` and the few others in ``TRACKING``) are
dropped, so the same article from two feeds has one URL and the inbox keeps it
once; every other parameter is kept, as a site may need it.
"""

from collections.abc import Iterator, Mapping
from datetime import datetime
from itertools import islice
from typing import Any
from urllib.parse import unquote_plus, urlsplit, urlunsplit

import httpx

from watchbook.evidence import url_problem
from watchbook.sources.adapters import (
    Found,
    SearchFailed,
    SourceAdapter,
    checked_limit,
    checked_since,
    mapped,
)
from watchbook.sources.feeds import channel, day, entries, moment_of, plain, read, text
from watchbook.sources.http import get, open_client

SNIPPET = 500
# Query parameters that only say where a reader came from: never part of the page.
TRACKING = frozenset(
    {"fbclid", "gclid", "mc_cid", "mc_eid", "at_medium", "at_campaign", "ocid", "cmpid"}
)


class Rss(SourceAdapter):
    """Reads the feed each query names. ``limit`` caps the entries of one search; a rate
    limit shorter than ``max_wait`` seconds is waited out (sources/http.py)."""

    id = "rss"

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
        if problem := url_problem(query):
            raise SearchFailed(f"the query must be a feed's address: {problem}")
        source = f"The feed at {query}"
        with open_client(self.transport) as client:
            answer = get(client, query, source=source, max_wait=self.max_wait)
        feed = read(answer.content, source=source, address=query)
        licence = channel(feed).get("license")
        recent = (entry for entry in entries(feed) if not _before(entry, since))
        found = mapped(source, recent, lambda entry: _found(query, entry, licence))
        yield from islice(found, self.limit)


def _before(entry: Mapping[str, Any], since: datetime | None) -> bool:
    """Whether the entry was published before ``since``; one with no date isn't."""
    moment = moment_of(entry)
    return since is not None and moment is not None and moment < since


def _found(query: str, entry: Mapping[str, Any], licence: str | None) -> Found | None:
    # A link feedparser couldn't make absolute, or that isn't a web page, can't be cited.
    if url_problem(entry.get("link")) or not text(entry.get("title")):
        return None  # nothing to triage
    return Found(
        query=query,
        title=text(entry.get("title")),
        url=without_tracking(str(entry["link"])),
        date=day(entry),
        snippet=text(entry.get("summary"))[:SNIPPET] or None,
        licence=entry.get("license") or licence or None,
        payload=plain(entry),
    )


def without_tracking(url: str) -> str:
    """``url`` without its tracking parameters. The others are kept exactly as written,
    in their order, so a link with none to drop comes back unchanged."""
    parts = urlsplit(url)
    pairs = parts.query.split("&") if parts.query else []
    kept = [pair for pair in pairs if not _tracking(unquote_plus(pair.split("=", 1)[0]))]
    if len(kept) == len(pairs):
        return url
    return urlunsplit(parts._replace(query="&".join(kept)))


def _tracking(name: str) -> bool:
    return name in TRACKING or name.startswith("utm_")
