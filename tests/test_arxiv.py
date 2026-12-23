"""The arXiv adapter, replaying arXiv's recorded answers (tests/fixtures/sources/record.py)."""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources.arxiv import Arxiv

FIXTURES = Path(__file__).parent / "fixtures" / "sources" / "arxiv"
QUERY = 'ti:"attention is all you need"'


def answering(body: bytes, status: int = 200) -> tuple[Arxiv, list[httpx.Request]]:
    """An adapter whose requests get ``body``, and the requests it made."""
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, content=body)

    return Arxiv(limit=5, transport=httpx.MockTransport(serve)), asked


def recorded(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_each_entry_is_found_at_its_abs_page_with_its_ids() -> None:
    adapter, asked = answering(recorded("attention.xml"))

    found = list(adapter.search(QUERY, None))

    assert len(found) == 36
    days = [f.date or "" for f in found]
    assert days == sorted(days, reverse=True)  # newest first, as the adapter asks
    paper = next(f for f in found if f.title == "Attention Is All You Need")
    assert paper.url == "https://arxiv.org/abs/1706.03762"
    # No version in the ID; arXiv's own DOI when it lists no journal's.
    assert dict(paper.external_ids) == {"arxiv": "1706.03762", "doi": "10.48550/arxiv.1706.03762"}
    assert (paper.date, paper.query) == ("2017-06-12", QUERY)
    assert paper.snippet is not None and paper.snippet.startswith("The dominant sequence")
    assert paper.payload["authors"][0] == "Ashish Vaswani"
    [request] = asked
    assert dict(request.url.params) == {
        "search_query": QUERY,
        "max_results": "5",
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    }
    assert request.headers["user-agent"].startswith("watchbook/")


def test_since_becomes_a_submitted_date_filter_in_utc() -> None:
    adapter, asked = answering(recorded("attention.xml"))
    since = datetime(2026, 11, 1, 9, 30, tzinfo=timezone(timedelta(hours=1)))

    list(adapter.search(QUERY, since))

    assert asked[0].url.params["search_query"] == (
        f"({QUERY}) AND submittedDate:[202611010830 TO 999912312359]"
    )


def test_a_journal_doi_arxiv_lists_is_the_doi_and_old_style_ids_keep_their_archive() -> None:
    adapter, _ = answering(recorded("journal.xml"))

    found = {f.external_ids["arxiv"]: f for f in adapter.search('ti:"protein folding"', None)}

    listed, unlisted = found["q-bio/0611061"], found["q-bio/0611062"]
    assert listed.url == "https://arxiv.org/abs/q-bio/0611061"
    assert listed.external_ids["doi"] == "10.1088/0953-8984/19/28/285212"
    assert unlisted.external_ids["doi"] == "10.48550/arxiv.q-bio/0611062"  # none listed: arXiv's
    # In lower case, as every source gives it; the payload keeps arXiv's spelling.
    physics = found["cond-mat/0606774"]
    assert physics.external_ids["doi"] == "10.1103/physrevlett.97.068106"
    assert physics.payload["doi"] == "10.1103/PhysRevLett.97.068106"


def test_text_that_looks_like_a_tag_is_kept() -> None:
    adapter, _ = answering(recorded("journal.xml"))

    found = {f.external_ids["arxiv"]: f for f in adapter.search('ti:"protein folding"', None)}

    # arXiv's abstracts are plain text: "<0 or >1" is a comparison, not a tag.
    assert "Phi-values <0 or >1 in these helices" in found["q-bio/0605048"].payload["summary"]


def test_of_several_dois_arxiv_lists_the_first_is_the_doi() -> None:
    # arXiv's metadata separates several DOIs with spaces.
    two = recorded("journal.xml").replace(
        b"<arxiv:doi>10.1021/jp053770b</arxiv:doi>",
        b"<arxiv:doi>10.1021/jp053770b 10.1021/jp053770c</arxiv:doi>",
    )
    adapter, _ = answering(two)

    first = next(iter(adapter.search('ti:"protein folding"', None)))

    assert first.external_ids["doi"] == "10.1021/jp053770b"
    assert first.payload["doi"] == "10.1021/jp053770b 10.1021/jp053770c"


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (429, b"", "arXiv is limiting requests"),
        (503, b"", "arXiv answered 503"),
        (200, b"<html>not a feed", "isn't a feed it can read"),
    ],
    ids=["rate-limited", "down", "not-a-feed"],
)
def test_a_source_that_cant_be_searched_fails_the_search(
    status: int, body: bytes, message: str
) -> None:
    adapter, _ = answering(body, status)

    with pytest.raises(SearchFailed, match=message):
        list(adapter.search(QUERY, None))


def test_an_entity_expansion_bomb_fails_the_search() -> None:
    # Each entity ten of the one before: a billion characters, if expanded.
    levels = b"".join(b'<!ENTITY e%d "%s">' % (n, b"&e%d;" % (n - 1) * 10) for n in range(1, 9))
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY e0 "aaaaaaaaaa">' + levels + b"]>"
        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>&e8;</title></feed>'
    )
    adapter, _ = answering(bomb)

    with pytest.raises(SearchFailed, match="isn't a feed it can read"):
        list(adapter.search(QUERY, None))


def test_a_feed_naming_an_external_entity_fails_without_reading_it(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("not for the inbox")
    feed = (
        recorded("attention.xml")
        .replace(
            b"<feed ",
            b'<!DOCTYPE feed [<!ENTITY x SYSTEM "file://%s">]><feed ' % str(secret).encode(),
            1,
        )
        .replace(b"<title>Attention Is All You Need</title>", b"<title>Attention &x;</title>", 1)
    )
    adapter, _ = answering(feed)

    # feedparser leaves the entity unread, and strict reading refuses what's left.
    with pytest.raises(SearchFailed, match="isn't a feed it can read") as failed:
        list(adapter.search(QUERY, None))

    assert "not for the inbox" not in str(failed.value)


def test_a_query_arxiv_refuses_fails_the_search() -> None:
    # arXiv answers a malformed query with a feed holding one entry that describes it.
    error = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        b"<id>http://arxiv.org/api/errors#incorrect_id_format_for_1234</id>"
        b"<title>Error</title><summary>incorrect id format for 1234</summary>"
        b"</entry></feed>"
    )
    adapter, _ = answering(error)

    with pytest.raises(SearchFailed, match="arXiv refused the query: incorrect id format"):
        list(adapter.search("id:1234", None))


def test_an_unreachable_arxiv_fails_the_search() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    adapter = Arxiv(transport=httpx.MockTransport(refuse))

    with pytest.raises(SearchFailed, match="arXiv couldn't be reached"):
        list(adapter.search(QUERY, datetime(2026, 1, 1, tzinfo=UTC)))


def feed(*entries: bytes) -> bytes:
    return b'<feed xmlns="http://www.w3.org/2005/Atom">' + b"".join(entries) + b"</feed>"


def test_an_entry_with_no_title_is_left_out() -> None:
    adapter, _ = answering(
        feed(
            b"<entry><id>http://arxiv.org/abs/1706.03762v7</id><title> </title></entry>",
            b"<entry><id>http://arxiv.org/abs/2010.13154v2</id><title>Kept</title></entry>",
        )
    )

    assert [f.title for f in adapter.search(QUERY, None)] == ["Kept"]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (b"<entry><title>No ID</title></entry>", r"\(title 'No ID'\): its ID isn't an abstract"),
        (
            b"<entry><id>https://example.org/1</id><title>Elsewhere</title></entry>",
            r"\(id 'https://example.org/1'\): its ID isn't an abstract page",
        ),
    ],
    ids=["no-id", "not-arxiv"],
)
def test_an_entry_arxiv_gives_wrongly_fails_the_search_naming_it(
    entry: bytes, message: str
) -> None:
    adapter, _ = answering(feed(entry))

    with pytest.raises(SearchFailed, match=f"arXiv gave an item Watchbook can't read {message}"):
        list(adapter.search(QUERY, None))
