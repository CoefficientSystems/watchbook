"""The OpenAlex adapter, replaying its recorded answers (tests/fixtures/sources/record.py)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from watchbook.sources import SearchFailed, openalex
from watchbook.sources.openalex import FIELDS, OpenAlex

FIXTURES = Path(__file__).parent / "fixtures" / "sources" / "openalex"
QUERY = "attention is all you need"
KEY = "test-key-not-real"


def recorded(name: str = "attention.json") -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def answering(
    *pages: dict[str, Any], status: int = 200, limit: int = 5
) -> tuple[OpenAlex, list[httpx.Request]]:
    """An adapter whose requests get ``pages`` in turn, and the requests it made."""
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, json=pages[len(asked) - 1] if pages else {})

    return OpenAlex(KEY, limit=limit, transport=httpx.MockTransport(serve)), asked


def test_each_work_is_found_with_its_ids() -> None:
    adapter, asked = answering(recorded())

    found = list(adapter.search(QUERY, None))

    assert [dict(f.external_ids) for f in found] == [
        {"openalex": "W2626778328", "doi": "10.48550/arxiv.1706.03762", "arxiv": "1706.03762"},
        {
            "openalex": "W3163652268",
            "doi": "10.1109/icassp39728.2021.9413901",
            "arxiv": "2010.13154",
        },
        {"openalex": "W2997150500", "doi": "10.1609/aaai.v34i07.6693"},
        {"openalex": "W4415754031", "doi": "10.1201/9781003561460-19"},
        {"openalex": "W4390678101", "doi": "10.1093/bib/bbad467"},
    ]
    first = found[0]
    assert (first.title, first.date, first.query) == (
        "Attention Is All You Need",
        "2017-06-12",
        QUERY,
    )
    # A paper on arXiv is found at its abstract page; others at their publisher's.
    assert [f.url for f in found[:3]] == [
        "https://arxiv.org/abs/1706.03762",
        "https://arxiv.org/abs/2010.13154",
        "https://doi.org/10.1609/aaai.v34i07.6693",
    ]
    assert first.snippet is not None and first.snippet.startswith("The dominant sequence")
    assert first.payload["id"] == "https://openalex.org/W2626778328"
    # OpenAlex's own licence names, where it gives one.
    assert [f.licence for f in found] == [None, None, None, None, "cc-by-nc"]
    [request] = asked
    assert dict(request.url.params) == {
        "search": QUERY,
        "per_page": "5",
        "select": FIELDS,
        "page": "1",
    }


def test_it_reads_only_the_fields_it_selects(monkeypatch: pytest.MonkeyPatch) -> None:
    # OpenAlex answers only the fields a search selects; the recorded works are whole.
    read: set[str] = set()

    class Watched(dict[str, Any]):
        def __getitem__(self, key: str) -> Any:
            read.add(key)
            return super().__getitem__(key)

        def __contains__(self, key: object) -> bool:
            read.add(str(key))
            return super().__contains__(key)

        def get(self, key: str, default: Any = None) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
            read.add(key)
            return super().get(key, default)

    works = openalex._works  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(openalex, "_works", lambda answer: [Watched(w) for w in works(answer)])
    adapter, _ = answering(recorded())

    list(adapter.search(QUERY, None))

    assert read and read <= set(FIELDS.split(","))


def test_the_key_goes_in_a_header_and_nowhere_else() -> None:
    adapter, asked = answering(recorded())

    found = list(adapter.search(QUERY, None))

    [request] = asked
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url)
    assert KEY not in repr(adapter)
    assert all(KEY not in json.dumps(f.payload) for f in found)


@pytest.mark.parametrize("key", [None, " "], ids=["none", "blank"])
def test_without_a_key_it_searches_with_no_authorization(key: str | None) -> None:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=recorded())

    found = list(OpenAlex(key, limit=5, transport=httpx.MockTransport(serve)).search(QUERY, None))

    assert len(found) == 5
    assert "authorization" not in asked[0].headers


def test_without_a_key_a_spent_budget_suggests_one() -> None:
    adapter = OpenAlex(transport=httpx.MockTransport(lambda request: httpx.Response(429)))

    with pytest.raises(
        SearchFailed, match=r"limiting requests.*a free API key from openalex\.org raises the limit"
    ):
        list(adapter.search(QUERY, None))


def test_since_becomes_a_publication_date_filter_in_utc() -> None:
    adapter, asked = answering(recorded())
    since = datetime(2026, 11, 1, 0, 30, tzinfo=timezone(timedelta(hours=1)))

    list(adapter.search(QUERY, since))

    assert asked[0].url.params["filter"] == "from_publication_date:2026-10-31"


def test_a_search_pages_through_up_to_its_limit() -> None:
    work = recorded()["results"][2]  # not on arXiv
    many = [{**work, "id": f"https://openalex.org/W{n}"} for n in range(250)]
    adapter, asked = answering({"results": many[:100]}, {"results": many[100:200]}, limit=150)

    found = list(adapter.search(QUERY, None))

    # 100 a page, OpenAlex's most; the second page is enough for 150.
    assert [dict(r.url.params) for r in asked] == [
        {"search": QUERY, "per_page": "100", "select": FIELDS, "page": "1"},
        {"search": QUERY, "per_page": "100", "select": FIELDS, "page": "2"},
    ]
    assert [f.external_ids["openalex"] for f in found] == [f"W{n}" for n in range(150)]


def test_a_short_page_is_the_last() -> None:
    adapter, asked = answering(recorded(), limit=50)

    found = list(adapter.search(QUERY, None))

    assert len(asked) == 1  # five works, fewer than the 50 asked for
    assert len(found) == 5


def test_a_work_without_a_title_is_left_out() -> None:
    page = recorded()
    page["results"][1]["title"] = None
    adapter, _ = answering(page)

    found = list(adapter.search(QUERY, None))

    assert [f.external_ids["openalex"] for f in found] == [
        "W2626778328",
        "W2997150500",
        "W4415754031",
        "W4390678101",
    ]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "OpenAlex refused the API key"),
        (429, "OpenAlex is limiting requests"),
        (503, "OpenAlex answered 503"),
    ],
    ids=["bad-key", "rate-limited", "down"],
)
def test_a_source_that_cant_be_searched_fails_the_search(status: int, message: str) -> None:
    adapter, _ = answering({"error": "no"}, status=status)

    with pytest.raises(SearchFailed, match=message) as failed:
        list(adapter.search(QUERY, None))

    assert KEY not in str(failed.value)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"publication_date": "2026-02-30"},
            r"can't read \(id 'https://openalex\.org/W2626778328'\).*date",
        ),
        ({"id": None}, r"can't read \(title 'Attention Is All You Need'\): it has no 'id'"),
    ],
    ids=["impossible-date", "no-id"],
)
def test_a_work_openalex_gives_wrongly_fails_the_search(
    change: dict[str, Any], message: str
) -> None:
    page = recorded()
    page["results"][0] = {**page["results"][0], **change}
    if change.get("id", "") is None:
        del page["results"][0]["id"]
    adapter, _ = answering(page)

    with pytest.raises(SearchFailed, match=message):
        list(adapter.search(QUERY, None))


def test_an_answer_holding_something_that_isnt_a_work_fails_the_search() -> None:
    adapter, _ = answering({"results": ["not a work"]})

    with pytest.raises(SearchFailed, match=r"something that isn't an item \(a str\)"):
        list(adapter.search(QUERY, None))


def test_an_answer_that_isnt_a_list_of_works_fails_the_search() -> None:
    adapter, _ = answering({"meta": {}})

    with pytest.raises(SearchFailed, match="isn't a list of works"):
        list(adapter.search(QUERY, None))
