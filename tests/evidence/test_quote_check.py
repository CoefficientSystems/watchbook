"""The quote check against the example's recorded pages, and its parts on their own (ADR 6)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml

from watchbook.evidence import (
    USER_AGENT,
    Fetcher,
    FetchFailed,
    QuoteChecker,
    Unreadable,
    extract,
    find_quote,
    normalise,
    normalise_url,
    quote_problem,
    text_hash,
    url_problem,
)
from watchbook.evidence.check import JAVASCRIPT_HINT
from watchbook.evidence.extract import markdown_text, rst_text
from watchbook.evidence.match import date_forms, date_in_passage, value_in_passage
from watchbook.evidence.recorded import recorded_transport
from watchbook.store import Store
from watchbook.store.sql import SqlStore

EXAMPLE = Path(__file__).parents[2] / "examples" / "frameworks"
FIXTURES = EXAMPLE / "fixtures"


def recorded_pages() -> httpx.MockTransport:
    return recorded_transport(FIXTURES / "manifest.json")


EVIDENCE: list[dict[str, str]] = yaml.safe_load((EXAMPLE / "evidence.yaml").read_text())
CASES: list[dict[str, str]] = yaml.safe_load((FIXTURES / "quote_cases.yaml").read_text())


@pytest.fixture
def store() -> Iterator[Store]:
    opened = SqlStore("sqlite://")
    yield opened
    opened.close()


@pytest.fixture
def checker(store: Store) -> Iterator[QuoteChecker]:
    with Fetcher(transport=recorded_pages()) as fetcher:
        yield QuoteChecker(store, fetcher, clock=lambda: "2026-12-01T09:00:00Z")


def check(checker: QuoteChecker, url: str, quote: str) -> dict[str, Any]:
    """The result as a plain dict, so a test can read any key."""
    return cast(dict[str, Any], checker.check(url, quote))


# The example's evidence and cases


@pytest.mark.parametrize("item", EVIDENCE, ids=[f"{e['record']}.{e['field']}" for e in EVIDENCE])
def test_every_example_quote_verifies(checker: QuoteChecker, item: dict[str, str]) -> None:
    result = check(checker, item["url"], item["quote"])

    assert result["result"] == "verified", result


@pytest.mark.parametrize("case", CASES, ids=[c["why"][:50] for c in CASES])
def test_quote_cases_give_their_expected_result(
    checker: QuoteChecker, case: dict[str, str]
) -> None:
    assert checker.check(case["url"], case["quote"])["result"] == case["expect"]


def test_a_verified_result_names_the_stored_text_and_passage(
    checker: QuoteChecker, store: Store
) -> None:
    url = "https://raw.githubusercontent.com/fastapi/fastapi/0.100.0/LICENSE"

    result = check(checker, url, "The MIT License (MIT)")
    assert store.get_page_text(result["text_hash"]) is None  # kept until store_texts
    checker.store_texts()

    assert result == {
        "result": "verified",
        "checked_at": "2026-12-01T09:00:00Z",
        "text_hash": result["text_hash"],
        "matched_passage": "The MIT License (MIT)",
        "exact": True,
    }
    stored = store.get_page_text(result["text_hash"])
    assert stored is not None
    assert text_hash(stored.text) == result["text_hash"]
    assert stored.text.startswith("The MIT License (MIT)")


def test_a_straight_quote_matches_curly_marks(checker: QuoteChecker) -> None:
    url = "https://docs.djangoproject.com/en/6.0/topics/async/"

    result = check(checker, url, 'Django has support for writing asynchronous ("async") views')

    assert result["result"] == "verified"
    assert (
        result["matched_passage"] == 'Django has support for writing asynchronous ("async") views'
    )


def test_quotes_across_two_elements_stay_joined(checker: QuoteChecker) -> None:
    spdx = "https://spdx.org/licenses/MIT.html"
    django = "https://docs.djangoproject.com/en/6.0/releases/6.0/"

    assert checker.check(spdx, "Full name MIT License")["result"] == "verified"
    assert checker.check(django, "December 3, 2025 Welcome to Django 6.0!")["result"] == "verified"


def test_not_found_and_fetch_failed_give_a_reason(checker: QuoteChecker) -> None:
    readme = "https://raw.githubusercontent.com/django/django/6.0/README.rst"
    missing = "https://raw.githubusercontent.com/pallets/flask/3.1.0/NO_SUCH_FILE"
    icon = "https://raw.githubusercontent.com/pallets/flask/3.1.0/docs/_static/shortcut-icon.png"

    paraphrase = check(checker, readme, "Django is a web framework for perfectionists only")
    gone = check(checker, missing, "anything at all on this page")
    image = check(checker, icon, "Flask shortcut icon image")

    assert paraphrase["matched_passage"] is None
    assert paraphrase["reason"] == "the quote isn't on the page, word for word"
    assert gone == {
        "result": "fetch_failed",
        "checked_at": "2026-12-01T09:00:00Z",
        "reason": "the server answered 404 Not Found",
    }
    assert image["reason"] == "the page is image/png, which has no text Watchbook can check"


def test_each_url_is_fetched_once_per_checker(store: Store) -> None:
    seen: list[str] = []
    inner = recorded_pages()

    def counting(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return inner.handle_request(request)

    url = "https://raw.githubusercontent.com/fastapi/fastapi/0.100.0/README.md"
    with Fetcher(transport=httpx.MockTransport(counting)) as fetcher:
        checker = QuoteChecker(store, fetcher)
        checker.check(url, "If your code uses async / await, use async def")
        checker.check(url + "#top", "(thanks to Starlette and Pydantic)")

    assert seen == [url]


def test_a_javascript_page_says_so(store: Store) -> None:
    html = b"<html><head><script src='app.js'></script></head><body><div id=app></div></body>"
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "text/html"}, content=html)
    )
    with Fetcher(transport=transport) as fetcher:
        result = check(
            QuoteChecker(store, fetcher),
            "https://www.example.org/group",
            "The next meetup is on Tuesday",
        )

    assert result["result"] == "not_found"
    assert result["reason"] == JAVASCRIPT_HINT


# Fetching


def serve(response: httpx.Response) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: response)


def test_fetch_sends_the_watchbook_user_agent() -> None:
    agents: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        agents.append(request.headers["user-agent"])
        return httpx.Response(200, text="ok")

    with Fetcher(transport=httpx.MockTransport(answer)) as fetcher:
        fetcher.fetch("https://www.example.org/")

    assert agents == [USER_AGENT]
    assert USER_AGENT.startswith("watchbook/")


def test_fetch_refuses_a_body_over_the_limit() -> None:
    with (
        Fetcher(max_bytes=10, transport=serve(httpx.Response(200, text="x" * 11))) as fetcher,
        pytest.raises(FetchFailed, match="larger than the 10-byte limit"),
    ):
        fetcher.fetch("https://www.example.org/")


def test_fetch_reports_a_timeout_and_a_network_error() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with (
        Fetcher(transport=httpx.MockTransport(timeout)) as fetcher,
        pytest.raises(FetchFailed, match="took too long"),
    ):
        fetcher.fetch("https://www.example.org/")
    with (
        Fetcher(transport=httpx.MockTransport(refused)) as fetcher,
        pytest.raises(FetchFailed, match="couldn't be fetched"),
    ):
        fetcher.fetch("https://www.example.org/")


def test_fetch_follows_redirects_and_gives_the_final_url() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://www.example.org/new"})
        return httpx.Response(200, text="moved here")

    with Fetcher(transport=httpx.MockTransport(answer)) as fetcher:
        page = fetcher.fetch("https://www.example.org/old")

    assert page.url == "https://www.example.org/new"
    assert page.body == b"moved here"


# Matching


@pytest.mark.parametrize(
    ("quote", "text", "passage"),
    [
        ("the quick brown fox", "Then The Quick, Brown Fox jumped.", "The Quick, Brown Fox"),
        ("it's a dash - here", "It\u2019s a dash \u2014 here", "It's a dash - here"),
        ("spread over lines", "spread\n  over\t\tlines", "spread over lines"),
        ("café au lait", "CAFÉ AU LAIT", "CAFÉ AU LAIT"),
        ("ligature ﬁne", "ligature fine", "ligature fine"),
    ],
)
def test_find_quote_tolerates_case_punctuation_and_spacing(
    quote: str, text: str, passage: str
) -> None:
    found = find_quote(quote, text)

    assert found is not None
    assert found.passage == passage


@pytest.mark.parametrize(
    ("quote", "text"),
    [
        ("the quick fox", "the quick brown fox"),
        ("quick brown", "thequick brownish"),
        ("...", "anything"),
        ("", "anything"),
    ],
)
def test_find_quote_needs_the_same_words_in_order(quote: str, text: str) -> None:
    assert find_quote(quote, text) is None


def test_an_exact_match_is_marked_exact() -> None:
    exact = find_quote("brown fox", "the brown fox")
    loose = find_quote("Brown Fox", "the brown fox")

    assert exact is not None and exact.exact
    assert loose is not None and not loose.exact


def test_normalise_folds_quotes_dashes_and_spaces() -> None:
    assert normalise("  \u201cA\u201d \u2013 \u2018b\u2019\u00a0c\u200b  ") == "\"A\" - 'b' c"


@pytest.mark.parametrize(
    ("quote", "problem"),
    [
        ("A long enough quote", None),
        ("MIT", "shorter than 16 characters"),
        ("   short    one  ", "shorter than 16 characters"),
        ("", "needs a quote"),
        (None, "needs a quote"),
    ],
)
def test_quote_problem(quote: Any, problem: str | None) -> None:
    found = quote_problem(quote)

    assert found is None if problem is None else problem in (found or "")


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("https://www.example.org/a", None),
        ("http://www.example.org/a", None),
        ("ftp://www.example.org/a", "isn't an http"),
        ("www.example.org", "isn't an http"),
        ("https://www.example.org:99999/", "isn't a valid URL"),
        ("", "needs a url"),
        (None, "needs a url"),
    ],
)
def test_url_problem(url: Any, problem: str | None) -> None:
    found = url_problem(url)

    assert found is None if problem is None else problem in (found or "")


def test_normalise_url() -> None:
    assert normalise_url(" HTTPS://WWW.Example.ORG:443/Path?q=1#frag ") == (
        "https://www.example.org/Path?q=1"
    )
    assert normalise_url("http://example.org") == "http://example.org/"
    assert normalise_url("http://example.org:8080/x") == "http://example.org:8080/x"
    assert normalise_url("http://[2606:4700::1111]:8080/x") == "http://[2606:4700::1111]:8080/x"
    assert normalise_url("HTTPS://[2606:4700::ABCD]:443/") == "https://[2606:4700::abcd]/"


# Extraction


def test_html_keeps_visible_text_and_drops_scripts_styles_and_head() -> None:
    html = (
        "<html><head><title>T</title><style>p{}</style></head><body>"
        "<h2>Full name</h2><p><code>MIT License</code></p>"
        "<script>var x = 'hidden';</script><p>One <b>bold</b>&nbsp;word &amp; more</p>"
        "<svg><text>icon</text></svg><br/>After</body></html>"
    )

    text = normalise(extract(html.encode(), "text/html; charset=utf-8", "https://e.org/"))

    assert text == "Full name MIT License One bold word & more After"


def test_markdown_is_read_as_it_renders() -> None:
    source = (
        "# Title\n\n* Compatible with `asyncio` and **trio** backends.\n\n"
        "See [the docs](https://e.org) and ![logo](x.png) _here_.\n\n"
        "[ref]: https://e.org\n\n<p align=center>centred</p>\n\n| a | b |\n|---|---|\n| c | d |\n\n"
        "keep snake_case_names\n\n```python\ncode()\n```\n"
    )

    text = normalise(markdown_text(source))

    # An image shows as a picture, so its alt text isn't text a reader sees.
    assert text == (
        "Title Compatible with asyncio and trio backends. See the docs and here. "
        "centred a b c d keep snake_case_names code()"
    )


@pytest.mark.parametrize(
    ("source", "quote"),
    [
        ("| Licence | Use |\n|---|---|\n| MIT License | permissive |\n", "MIT License permissive"),
        ("Some ***really important*** words in a sentence.", "Some really important words"),
        ("Text <span>with inline html</span> inside it.", "Text with inline html inside"),
        ("See [the guide][g] for setup.\n\n[g]: https://e.org/guide", "See the guide for setup."),
        ("A sentence split\nacross two lines of source.", "A sentence split across two lines"),
        ("1. First item in a list\n2. Second item", "First item in a list Second item"),
    ],
)
def test_quotes_copied_from_rendered_markdown_verify(source: str, quote: str) -> None:
    assert find_quote(quote, markdown_text(source)) is not None


def test_a_page_without_a_closing_head_tag_keeps_its_body() -> None:
    page = (
        "<!doctype html><html><head><title>T</title><meta charset=utf-8>"
        "<body><p>The quick brown fox jumps over the lazy dog.</p></body></html>"
    )
    unclosed = "<head><title>T</title><link rel=icon href=x.png><p>Body text right here.</p>"

    text = normalise(extract(page.encode(), "text/html", "https://e.org/"))

    assert text == "The quick brown fox jumps over the lazy dog."
    assert normalise(extract(unclosed.encode(), "text/html", "https://e.org/")) == (
        "Body text right here."
    )
    bare = "<html><head><title>T</title>The quoted sentence is right here.</html>"
    assert normalise(extract(bare.encode(), "text/html", "https://e.org/")) == (
        "The quoted sentence is right here."
    )


def test_a_title_outside_the_head_isnt_visible_text() -> None:
    page = "<!doctype html><title>Page title</title><p>The first paragraph of the page.</p>"

    assert normalise(extract(page.encode(), "text/html", "https://e.org/")) == (
        "The first paragraph of the page."
    )


def test_rst_markup_is_stripped() -> None:
    source = (
        "Title\n=====\n\n.. image:: badge.svg\n   :target: https://e.org\n\n"
        "`Tornado <http://www.tornadoweb.org>`_ is a Python web framework.\n"
        "Bottle is a WSGI_ micro web-framework for Python_. Use ``pip`` and :pep:`8`.\n"
        "Keep snake_case here::\n\n    code\n"
    )

    text = normalise(rst_text(source))

    assert "Tornado is a Python web framework." in text
    assert "Bottle is a WSGI micro web-framework for Python. Use pip and 8." in text
    assert "snake_case here:" in text
    assert "badge.svg" not in text
    assert "=====" not in text


def test_json_and_plain_text_are_kept_as_served() -> None:
    body = b'{"upload_time": "2010-05-17T20:04:28"}'

    assert extract(body, "application/json", "https://e.org/x/json") == body.decode()
    assert extract(b"*not* markdown", "text/plain", "https://e.org/LICENSE") == "*not* markdown"


def test_markdown_and_rst_are_recognised_by_path() -> None:
    assert normalise(extract(b"*em*", "text/plain", "https://e.org/README.md")) == "em"
    assert extract(b"``lit``", "text/plain; charset=utf-8", "https://e.org/x.rst") == "lit"


def test_unsupported_content_is_unreadable() -> None:
    with pytest.raises(Unreadable, match="image/png"):
        extract(b"\x89PNG", "image/png", "https://e.org/x.png")
    with pytest.raises(Unreadable, match="no content type"):
        extract(b"?", "", "https://e.org/x")


def test_pdf_text_layer_is_read() -> None:
    assert "Watchbook checks quotes" in extract(
        minimal_pdf(), "application/pdf", "https://e.org/a.pdf"
    )


def test_a_damaged_pdf_is_unreadable() -> None:
    with pytest.raises(Unreadable, match="PDF can't be read"):
        extract(b"%PDF-1.4 not really", "application/pdf", "https://e.org/a.pdf")


def minimal_pdf() -> bytes:
    """A one-page PDF whose text layer says 'Watchbook checks quotes in PDFs'."""
    stream = b"BT /F1 12 Tf 72 720 Td (Watchbook checks quotes in PDFs) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return out


@pytest.mark.parametrize(
    "meta",
    [
        b'<meta charset="iso-8859-1">',
        b'<meta http-equiv="Content-Type" content="text/html; charset=ISO-8859-1">',
    ],
)
def test_html_honours_a_meta_charset_when_the_header_gives_none(meta: bytes) -> None:
    body = b"<html><head>" + meta + b"</head><body><p>Caf\xe9 au lait, s'il vous pla\xeet</p>"

    text = extract(body, "text/html", "https://e.org/")

    assert "Café au lait, s'il vous plaît" in text


def test_the_header_charset_wins_and_an_unknown_meta_charset_is_ignored() -> None:
    latin = b'<meta charset="iso-8859-1"><p>Caf\xc3\xa9</p>'
    unknown = b'<meta charset="no-such-charset"><p>Caf\xc3\xa9</p>'

    assert "Café" in extract(latin, "text/html", "https://e.org/", encoding="utf-8")
    assert "Café" in extract(unknown, "text/html", "https://e.org/")


def test_an_unknown_header_charset_falls_back_to_the_page_then_utf8() -> None:
    latin = b'<meta charset="iso-8859-1"><p>Caf\xe9</p>'

    assert "Café" in extract(latin, "text/html", "https://e.org/", encoding="utf8mb4")
    assert "Café" in extract("Café".encode(), "text/plain", "https://e.org/", encoding="nope")
    for codec in ("base64", "rot13", "hex"):  # codecs Python has, but not text encodings
        assert "Café" in extract(latin, "text/html", "https://e.org/", encoding=codec)
    meta = b'<meta charset="base64"><p>Caf\xc3\xa9</p>'
    assert "Café" in extract(meta, "text/html", "https://e.org/")


# Whether a value appears in a matched passage (ADR 10)


@pytest.mark.parametrize(
    ("forms", "passage", "expected"),
    [
        (["native"], "Flask has native support for async views.", True),
        (["native"], "Built with NativeScript bindings.", False),  # not a whole word
        (["MIT License"], "The MIT License (MIT)", True),
        (["mit license"], "THE MIT LICENSE", True),  # case ignored, as quotes are
        (["L002", "MIT License"], "Released under L002.", True),
        (["optional"], "Async support is not required.", False),
        (["MIT"], "Licensed under MIT-0.", False),  # only part of a longer token
        (["GPL-3.0"], "Licensed GPL-3.0-or-later.", False),
        (["1"], "Now at version 1.5.", False),
        (["0"], "Licensed under MIT-0.", False),
        (["MIT"], "Licensed under MIT.", True),  # a full stop that ends the sentence
        (["MIT"], "Either MIT-0 or MIT.", True),  # a later whole-token match counts
        (["GPL-3.0"], "Licensed under GPL 3.0 only.", True),
    ],
)
def test_value_in_passage(forms: list[str], passage: str, expected: bool) -> None:
    assert value_in_passage(forms, passage) is expected


@pytest.mark.parametrize(
    ("passage", "expected"),
    [
        ("Released 2018-12-08.", True),
        ('"upload_time": "2018-12-08T08:14:13"', True),
        ("Released on 8 December 2018.", True),
        ("Released on 8th December 2018.", True),
        ("Released on December 8, 2018.", True),
        ("Released on Dec. 8, 2018.", True),
        ("Released on 8 Dec 2018.", True),
        ("Released on 8 December 2019.", False),
        ("Released 2018-12-081.", False),
    ],
)
def test_date_in_passage(passage: str, expected: bool) -> None:
    assert date_in_passage("2018-12-08", passage) is expected


def test_date_forms_cover_ordinals_and_september() -> None:
    assert "1st September 2020" in date_forms("2020-09-01")
    assert "Sept 1, 2020" in date_forms("2020-09-01")
    assert "13th May 2020" in date_forms("2020-05-13")
    assert date_forms("not a date") == ["not a date"]
