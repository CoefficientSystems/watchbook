"""The RSS adapter, replaying recorded RSS and Atom feeds (tests/fixtures/sources/record.py)."""

import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import httpx
import pytest

from watchbook.sources import SearchFailed, http
from watchbook.sources.feeds import read
from watchbook.sources.rss import Rss, without_tracking

FIXTURES = Path(__file__).parent / "fixtures" / "sources" / "rss"
ARXIV = "https://rss.arxiv.org/rss/cs.DL"


def answering(body: bytes, status: int = 200, limit: int = 100) -> tuple[Rss, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, content=body)

    return Rss(limit=limit, transport=httpx.MockTransport(serve)), asked


def recorded(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def written(*items: str, head: str = "", channel: str = "") -> bytes:
    """An RSS feed of ``items``, written for a test."""
    return (
        f'{head}<rss version="2.0" xmlns:cc="http://web.resource.org/cc/">'
        f"<channel><title>A feed</title>{channel}{''.join(items)}</channel></rss>"
    ).encode()


def item(title: str = "A story", link: str = "https://example.org/a", extra: str = "") -> str:
    return f"<item><title>{title}</title><link>{link}</link>{extra}</item>"


def test_an_rss_feeds_entries_are_found_at_their_links() -> None:
    adapter, asked = answering(recorded("arxiv-cs-dl.xml"))

    found = list(adapter.search(ARXIV, None))

    assert len(found) == 8
    first = found[0]
    assert first.url == "https://arxiv.org/abs/2612.31496"
    assert first.title.startswith("From Digital Library Records to Trust-Grounded")
    assert (first.date, first.query) == ("2026-12-22", ARXIV)
    assert first.snippet is not None and first.snippet.startswith("arXiv:2612.31496v1")
    assert "published_parsed" not in first.payload  # the payload is plain JSON
    [request] = asked
    assert str(request.url) == ARXIV  # the query is the feed's address


def test_an_entrys_link_is_found_without_its_tracking_parameters() -> None:
    link = "https://example.org/story?id=7&utm_source=rss&utm_medium=feed"
    feed = (
        '<rss version="2.0"><channel><title>A feed</title><item><title>A story</title>'
        f"<link>{link.replace('&', '&amp;')}</link></item></channel></rss>"
    )
    adapter, _ = answering(feed.encode())

    [found] = adapter.search(ARXIV, None)

    assert found.url == "https://example.org/story?id=7"
    assert found.payload["link"] == link  # the payload keeps what the feed said


def test_html_is_read_as_text_and_text_that_looks_like_a_tag_is_kept() -> None:
    summary = "&lt;p&gt;Values &amp;lt;0 or &amp;gt;1 in &lt;b&gt;these&lt;/b&gt; helices&lt;/p&gt;"
    feed = written(item("n &lt; k and m &gt; j", extra=f"<description>{summary}</description>"))
    adapter, _ = answering(feed)

    [found] = adapter.search(ARXIV, None)

    assert found.title == "n < k and m > j"  # a plain-text title, kept as written
    assert found.snippet == "Values <0 or >1 in these helices"  # HTML: tags dropped, <0 kept


def test_an_entry_with_no_title_is_left_out_and_the_others_found() -> None:
    feed = written(item("First"), item("", link="https://example.org/b"), item("Third"))
    adapter, _ = answering(feed)

    assert [f.title for f in adapter.search(ARXIV, None)] == ["First", "Third"]


def test_an_entry_with_no_date_is_kept_whatever_since_says() -> None:
    adapter, _ = answering(written(item("Undated")))

    [found] = adapter.search(ARXIV, datetime(2026, 1, 1, tzinfo=UTC))

    assert (found.title, found.date) == ("Undated", None)


def test_the_feeds_creative_commons_licence_is_each_entrys() -> None:
    licence = "https://creativecommons.org/licenses/by/4.0/"
    feed = written(item(), channel=f'<cc:license rdf:resource="{licence}"/>')
    adapter, _ = answering(feed)

    [found] = adapter.search(ARXIV, None)

    assert found.licence == licence


def test_an_external_entity_is_never_read(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("not for the inbox")
    head = f'<!DOCTYPE rss [<!ENTITY x SYSTEM "file://{secret}">]>'
    feed = written(item("A story &x;", extra="<description>About &x;</description>"), head=head)
    adapter, _ = answering(feed)

    # feedparser reads a well-formed feed naming one without complaint, and drops it.
    found = list(adapter.search(ARXIV, None))

    assert found
    for f in found:
        assert "not for the inbox" not in f"{f.title} {f.snippet} {f.payload}"


def test_an_atom_feed_is_read_too() -> None:
    adapter, _ = answering(recorded("flask-releases.xml"))

    found = list(adapter.search("https://github.com/pallets/flask/releases.atom", None))

    assert [f.title for f in found[:2]] == ["3.1.3", "3.1.2"]
    assert found[0].url == "https://github.com/pallets/flask/releases/tag/3.1.3"
    assert found[0].date == "2026-02-19"


def test_an_atom_entrys_html_content_is_read_as_text() -> None:
    adapter, _ = answering(recorded("flask-releases.xml"))

    found = list(adapter.search("https://github.com/pallets/flask/releases.atom", None))

    # Each entry has only <content type="html">, which feedparser gives as the summary.
    assert found and all(f.snippet and "<" not in f.snippet for f in found)
    assert found[0].snippet is not None
    assert found[0].snippet.startswith("This is the Flask 3.1.3 security fix release")


def test_since_leaves_out_older_entries() -> None:
    adapter, _ = answering(recorded("flask-releases.xml"))
    feed = "https://github.com/pallets/flask/releases.atom"

    every = list(adapter.search(feed, None))
    recent = list(adapter.search(feed, datetime(2025, 1, 1, tzinfo=UTC)))

    assert 0 < len(recent) < len(every)
    assert all((f.date or "") >= "2025-01-01" for f in recent)


def test_limit_caps_the_entries_found() -> None:
    adapter, _ = answering(recorded("arxiv-cs-dl.xml"), limit=3)

    assert len(list(adapter.search(ARXIV, None))) == 3


def test_a_slightly_broken_feed_is_read_anyway() -> None:
    broken = recorded("arxiv-cs-dl.xml").replace(b"<title>", b"<title>R&D: ", 1)
    assert read(broken, source="test").bozo  # an unescaped & isn't valid XML

    adapter, _ = answering(broken)

    assert len(list(adapter.search(ARXIV, None))) == 8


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


def test_a_feed_whose_name_resolves_to_an_internal_address_isnt_fetched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No transport injected: the client an adapter really uses, with DNS made to answer
    # 127.0.0.1, and the network closed so a missing guard can't reach anything either.
    def closed(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("the request reached the network")

    monkeypatch.setattr(http, "system_resolve", lambda host, port: ["127.0.0.1"])
    monkeypatch.setattr(socket, "getaddrinfo", closed)
    monkeypatch.setattr(socket, "create_connection", closed)

    refused = r"its address 127\.0\.0\.1 \(feeds\.example\.org\) is a loopback address"
    with pytest.raises(SearchFailed, match=refused):
        list(Rss().search("https://feeds.example.org/feed", None))


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [(404, b"", "answered 404"), (200, b"<html>not a feed", "isn't a feed it can read")],
    ids=["missing", "not-a-feed"],
)
def test_a_feed_that_cant_be_read_fails_the_search(status: int, body: bytes, message: str) -> None:
    adapter, _ = answering(body, status)

    with pytest.raises(SearchFailed, match=message):
        list(adapter.search(ARXIV, None))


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
