"""The Google News adapter: searches Google News through its RSS search (docs/sources.md).

The query is Google News's own search, as in ``deepfake site:bbc.co.uk``. One
query gives at most 100 stories, so a search fans out: across ``editions`` (a
country and language, as in ``GB:en``), and, when ``since`` is given, across
date slices of ``slice_days`` days each, with ``after:`` and ``before:``. The
same story from two requests is kept once, by its ID. Stories come newest first,
up to ``limit``. Google refuses a quick burst of searches without saying how long
to wait, so the requests are ``pause_seconds`` apart (1 by default).

A story's URL is Google's own link to it, which is stable and unique per story.
Watchbook doesn't decode it to the publisher's address: that would mean skipping
Google's consent page and calling an undocumented endpoint. The publisher's name
and homepage, which Google gives, are the snippet, so whoever triages can find
the story on the publisher's site and cite that page.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from watchbook.sources.adapters import (
    Found,
    SearchFailed,
    SourceAdapter,
    checked_limit,
    checked_since,
)
from watchbook.sources.feeds import day, entries, moment_of, plain, read, text
from watchbook.sources.http import get, open_client, pause

API = "https://news.google.com/rss/search"
# A country and a language, as Google News names an edition: GB:en, US:en, BR:pt-419.
_EDITION = re.compile(r"^(?P<country>[A-Z]{2}):(?P<language>[a-z]{2,3}(?:-[A-Za-z0-9]+)?)$")


def _today() -> date:
    """Today in UTC; replaced in tests, so date slices don't depend on the day they run."""
    return datetime.now(UTC).date()


class GoogleNews(SourceAdapter):
    """Searches Google News in each of ``editions``. ``limit`` caps the stories of one
    search; a rate limit shorter than ``max_wait`` seconds is waited out (sources/http.py)."""

    id = "googlenews"
    url = "https://news.google.com/rss"

    def __init__(
        self,
        *,
        editions: Sequence[str] = ("GB:en",),
        slice_days: int = 7,
        pause_seconds: float = 1,
        limit: int = 100,
        max_wait: float = 60,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if isinstance(editions, str):
            editions = (editions,)  # one edition, not a sequence of letters
        if not editions:
            raise ValueError("Google News needs at least one edition, as in GB:en")
        for edition in editions:
            if not _EDITION.match(edition):
                raise ValueError(
                    f"{edition!r} isn't an edition: a country and language, as in GB:en"
                )
        if slice_days < 1:
            raise ValueError(f"slice_days must be at least 1, not {slice_days}")
        self.editions = tuple(editions)
        self.slice_days = slice_days
        self.pause_seconds = pause_seconds
        self.limit = checked_limit(limit)
        self.max_wait = max_wait
        self.transport = transport

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        checked_since(since)
        stories: dict[str, Mapping[str, Any]] = {}
        with open_client(self.transport) as client:
            requests = [(t, e) for t in self._queries(query, since) for e in self.editions]
            for n, (terms, edition) in enumerate(requests):
                if n:
                    pause(self.pause_seconds)  # Google refuses a quick burst of searches
                for entry in self._stories(client, terms, edition):
                    key = str(entry.get("id") or entry.get("link"))
                    stories.setdefault(key, entry)
        moment = {key: moment_of(entry) for key, entry in stories.items()}
        newest = sorted(
            stories,
            key=lambda key: moment[key] or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        kept = 0
        for key in newest:
            if kept == self.limit:
                return
            entry = stories[key]
            if since is not None and (moment[key] or since) < since:
                continue
            if not entry.get("link") or not text(entry.get("title")):
                continue
            kept += 1
            yield _found(query, entry)

    def _queries(self, query: str, since: datetime | None) -> list[str]:
        """The query once, or for each date slice from ``since`` to today."""
        if since is None:
            return [query]
        start, today = since.astimezone(UTC).date(), _today()
        slices: list[str] = []
        while start <= today:
            end = start + timedelta(days=self.slice_days)
            slices.append(f"{query} after:{_day(start - timedelta(days=1))} before:{_day(end)}")
            start = end
        return slices

    def _stories(self, client: httpx.Client, terms: str, edition: str) -> list[Mapping[str, Any]]:
        match = _EDITION.match(edition)
        assert match is not None  # checked when the adapter was made
        country, language = match["country"], match["language"]
        params = {
            "q": terms,
            "hl": language if "-" in language else f"{language}-{country}",
            "gl": country,
            "ceid": edition,
        }
        response = get(client, API, source="Google News", params=params, max_wait=self.max_wait)
        if response.status_code != 200:
            raise SearchFailed(f"Google News answered {response.status_code}")
        return entries(read(response.content, source="Google News"))


def _day(moment: date) -> str:
    return f"{moment:%Y-%m-%d}"


def _found(query: str, entry: Mapping[str, Any]) -> Found:
    publisher: Mapping[str, Any] = entry.get("source") or {}
    name, homepage = text(publisher.get("title")), str(publisher.get("href") or "")
    title = text(entry.get("title"))
    # Google ends each title with " - " and the publisher's name, which the snippet gives.
    if name and title.endswith(f" - {name}"):
        title = title.removesuffix(f" - {name}")
    return Found(
        query=query,
        title=title,
        url=str(entry["link"]),
        external_ids={"googlenews": str(entry.get("id") or "")} if entry.get("id") else {},
        date=day(entry),
        snippet=" ".join(part for part in (name, f"({homepage})" if homepage else "") if part)
        or None,
        payload=plain(entry),
    )
