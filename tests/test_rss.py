"""The RSS adapter, replaying recorded RSS and Atom feeds (tests/fixtures/sources/record.py)."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources.feeds import read
from watchbook.sources.rss import Rss, without_tracking

FIXTURES = Path(__file__).parent / "fixtures" / "sources" / "rss"
BBC = "https://feeds.bbci.co.uk/news/technology/rss.xml"


def answering(body: bytes, status: int = 200, limit: int = 100) -> tuple[Rss, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, content=body)

    return Rss(limit=limit, transport=httpx.MockTransport(serve)), asked


def recorded(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_an_rss_feeds_entries_are_found_at_their_links_without_tracking() -> None:
    adapter, asked = answering(recorded("bbc-technology.xml"))

    found = list(adapter.search(BBC, None))

    assert len(found) == 21
    first = found[0]
    assert first.url == "https://www.bbc.co.uk/news/articles/c8lydr5k9wryo"
    assert first.title.startswith("Hargreaves Lansdown customers")
    assert (first.date, first.query) == ("2026-12-10", BBC)
    assert first.snippet is not None and first.snippet.startswith("Customers tell the BBC")
    assert all("at_medium" not in f.url for f in found)
    assert "published_parsed" not in first.payload  # the payload is plain JSON
    [request] = asked
    assert str(request.url) == BBC  # the query is the feed's address


def test_an_atom_feed_is_read_too() -> None:
    adapter, _ = answering(recorded("flask-releases.xml"))

    found = list(adapter.search("https://github.com/pallets/flask/releases.atom", None))

    assert [f.title for f in found[:2]] == ["3.1.3", "3.1.2"]
    assert found[0].url == "https://github.com/pallets/flask/releases/tag/3.1.3"
    assert found[0].date == "2026-02-19"


def test_since_leaves_out_older_entries() -> None:
    adapter, _ = answering(recorded("flask-releases.xml"))
    feed = "https://github.com/pallets/flask/releases.atom"

    every = list(adapter.search(feed, None))
    recent = list(adapter.search(feed, datetime(2025, 1, 1, tzinfo=UTC)))

    assert 0 < len(recent) < len(every)
    assert all((f.date or "") >= "2025-01-01" for f in recent)


def test_limit_caps_the_entries_found() -> None:
    adapter, _ = answering(recorded("bbc-technology.xml"), limit=3)

    assert len(list(adapter.search(BBC, None))) == 3


def test_a_slightly_broken_feed_is_read_anyway() -> None:
    broken = recorded("bbc-technology.xml").replace(b"<title>", b"<title>R&D: ", 1)
    assert read(broken, source="test").bozo  # an unescaped & isn't valid XML

    adapter, _ = answering(broken)

    assert len(list(adapter.search(BBC, None))) == 21


@pytest.mark.parametrize(
    ("query", "message"),
    [("not a url", "the query must be a feed's address"), ("ftp://x.example/f", "feed's address")],
    ids=["words", "not-http"],
)
def test_a_query_that_isnt_a_feeds_address_fails_the_search(query: str, message: str) -> None:
    adapter, asked = answering(b"")

    with pytest.raises(SearchFailed, match=message):
        list(adapter.search(query, None))
    assert asked == []


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "169.254.169.254"])
def test_a_feed_at_an_internal_address_isnt_fetched(host: str) -> None:
    adapter, asked = answering(recorded("flask-releases.xml"))

    with pytest.raises(SearchFailed, match=r"which Watchbook doesn't fetch$"):
        list(adapter.search(f"http://{host}/feed", None))
    assert asked == []  # refused before any connection


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [(404, b"", "answered 404"), (200, b"<html>not a feed", "isn't a feed it can read")],
    ids=["missing", "not-a-feed"],
)
def test_a_feed_that_cant_be_read_fails_the_search(status: int, body: bytes, message: str) -> None:
    adapter, _ = answering(body, status)

    with pytest.raises(SearchFailed, match=message):
        list(adapter.search(BBC, None))


def test_tracking_parameters_are_dropped_and_others_kept_as_written() -> None:
    url = "https://example.org/a?id=7&utm_source=rss&at_medium=RSS&q=x%20y/z&fbclid=x"

    assert without_tracking(url) == "https://example.org/a?id=7&q=x%20y/z"
    # Nothing to drop: unchanged, encoding and all.
    for untouched in ("https://example.org/a", "https://example.org/a?q=a/b&s=x%20y"):
        assert without_tracking(untouched) == untouched


def test_a_relative_link_is_read_against_the_feeds_address() -> None:
    feed = (
        b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
        b"<item><title>Relative</title><link>/news/article-1</link></item>"
        b"<item><title>Not a page</title><link>mailto:editor@site.example</link></item>"
        b"</channel></rss>"
    )
    adapter, _ = answering(feed)

    found = list(adapter.search("https://site.example/feeds/news.xml", None))

    assert [f.url for f in found] == ["https://site.example/news/article-1"]
