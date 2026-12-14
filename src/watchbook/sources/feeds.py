"""Reading a feed, RSS or Atom, with feedparser, for the adapters whose sources answer in one.

An adapter fetches the feed itself (sources/http.py) and passes its bytes here, so
feedparser never opens a URL or a file. feedparser reads a slightly broken feed
anyway and says so (``bozo``): a feed from any site is read that way, and a
source that should always answer with a valid feed, such as arXiv, is checked
with ``strict``. feedparser expands no XML entity tricks either way.
"""

import calendar
import html
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from time import struct_time
from typing import Any

import feedparser

from watchbook.sources.adapters import SearchFailed

_TAG = re.compile(r"<[^>]+>")


def read(
    content: bytes, *, source: str, strict: bool = False, address: str | None = None
) -> feedparser.FeedParserDict:
    """The feed in ``content``. Raises SearchFailed for an answer that isn't a feed, or,
    with ``strict``, for any feed feedparser had to read loosely. ``address``, where the
    feed came from, is what a relative link in it is read against."""
    headers = {"content-location": address} if address else None
    parsed = feedparser.parse(content, response_headers=headers)
    if parsed.bozo and (strict or not parsed.entries):
        raise SearchFailed(f"{source}'s answer isn't a feed it can read: {parsed.bozo_exception}")
    return parsed


def entries(feed: feedparser.FeedParserDict) -> list[Mapping[str, Any]]:
    return list(feed.entries)


def channel(feed: feedparser.FeedParserDict) -> Mapping[str, Any]:
    """The feed's own details: its title, link and licence, as opposed to its entries."""
    details = feed.get("feed")
    return details if isinstance(details, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]


def day(entry: Mapping[str, Any]) -> str | None:
    """When the entry was published (or, failing that, updated), as YYYY-MM-DD in UTC."""
    moment = moment_of(entry)
    return f"{moment:%Y-%m-%d}" if moment else None


def moment_of(entry: Mapping[str, Any]) -> datetime | None:
    """When the entry was published, or failing that updated, in UTC; feedparser converts it."""
    parsed: struct_time | None = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed is None:
        return None
    return datetime.fromtimestamp(calendar.timegm(parsed), UTC)


def text(markup: str | None) -> str:
    """``markup`` as plain text on one line: tags dropped, entities read, spaces collapsed."""
    return " ".join(html.unescape(_TAG.sub(" ", markup or "")).split())


def plain(value: Any) -> Any:
    """``value`` as plain JSON for a payload: feedparser's parsed dates (``*_parsed``) left out."""
    if isinstance(value, Mapping):
        return {
            str(key): plain(item)
            for key, item in value.items()  # pyright: ignore[reportUnknownVariableType]
            if not str(key).endswith("_parsed")  # pyright: ignore[reportUnknownArgumentType]
        }
    if isinstance(value, list | tuple):
        return [plain(item) for item in value]  # pyright: ignore[reportUnknownVariableType]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)
