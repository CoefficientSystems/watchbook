"""Source adapters: the Found item, filling the inbox, and loading adapters by entry point."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from watchbook.sources import (
    AdapterLoadError,
    Found,
    Loaded,
    SearchFailed,
    SourceAdapter,
    fill_inbox,
    find_adapter,
    load_adapters,
    mapped,
    nested,
    required,
)
from watchbook.sources import adapters as adapters_module
from watchbook.sources.arxiv import Arxiv
from watchbook.sources.github import GitHub
from watchbook.sources.huggingface import HuggingFaceDatasets, HuggingFaceModels
from watchbook.sources.kaggle import Kaggle
from watchbook.sources.openalex import OpenAlex
from watchbook.sources.rss import Rss
from watchbook.store.sql import SqlStore

SINCE = datetime(2026, 11, 1, tzinfo=UTC)


class Fake(SourceAdapter):
    """Finds what it was given, and remembers what it was asked."""

    id = "fake"

    def __init__(self, *found: Found) -> None:
        self.found = found
        self.asked: list[tuple[str, datetime | None]] = []

    def search(self, query: str, since: datetime | None) -> Iterable[Found]:
        self.asked.append((query, since))
        return self.found


class Down(SourceAdapter):
    id = "down"

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        yield paper("One")
        raise SearchFailed("the source answered 503")


def paper(title: str, url: str | None = None, **extra: Any) -> Found:
    return Found(
        query="web frameworks", title=title, url=url or f"https://example.org/{title}", **extra
    )


@pytest.fixture
def store() -> Iterator[SqlStore]:
    store = SqlStore("sqlite://")
    yield store
    store.close()


# Found


def test_found_keeps_its_url_normalised() -> None:
    assert paper("One", "HTTPS://Example.org:443/One#abstract").url == "https://example.org/One"


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ({"title": " "}, "needs a title"),
        ({"query": ""}, "needs a query"),
        ({"external_ids": {"url": "https://example.org/x"}}, "as url, not in external_ids"),
        ({"date": "2026-11"}, "date must be YYYY-MM-DD"),
        ({"date": "2026-02-30"}, "date must be YYYY-MM-DD"),
        ({"url": ""}, "the evidence needs a url"),
        ({"url": "javascript:alert(1)"}, "isn't an http:// or https:// URL"),
        ({"url": "not a url"}, "isn't an http:// or https:// URL"),
    ],
)
def test_a_badly_mapped_found_is_refused_as_it_is_made(extra: dict[str, Any], problem: str) -> None:
    fields = {"query": "web frameworks", "title": "One", "url": "https://example.org/one", **extra}

    with pytest.raises(ValueError, match=problem):
        Found(**fields)


# Filling the inbox


def test_fill_inbox_adds_each_item_as_a_new_candidate(store: SqlStore) -> None:
    adapter = Fake(
        paper(
            "One",
            external_ids={"doi": "10.1000/1"},
            date="2026-11-02",
            licence="CC-BY-4.0",
            payload={"n": 1},
        ),
        paper("Two", snippet="The second."),
    )

    added = fill_inbox(store, adapter, "web frameworks", SINCE)

    assert adapter.asked == [("web frameworks", SINCE)]
    assert added == store.list_candidates()
    one, two = added
    assert (one.source, one.query, one.title, one.status) == (
        "fake",
        "web frameworks",
        "One",
        "new",
    )
    assert one.external_ids == {"doi": "10.1000/1", "url": "https://example.org/One"}
    assert (one.date, one.licence, one.payload) == ("2026-11-02", "CC-BY-4.0", {"n": 1})
    assert two.licence is None
    assert (two.snippet, two.external_ids) == ("The second.", {"url": "https://example.org/Two"})


def test_an_item_already_in_the_inbox_is_skipped_whatever_found_it(store: SqlStore) -> None:
    fill_inbox(store, Fake(paper("One")), "web frameworks", None)
    [first] = store.list_candidates()
    store.set_candidate_status(first.id, "dismissed", actor="preethi", reason="old")

    class Other(Fake):
        id = "other"

    again = Other(paper("One", "https://EXAMPLE.org/One#top"), paper("Two"), paper("Two"))
    added = fill_inbox(store, again, "web frameworks", None)

    assert [c.title for c in added] == ["Two"]
    assert [c.title for c in store.list_candidates()] == ["One", "Two"]


def test_a_failed_search_adds_nothing(store: SqlStore) -> None:
    with pytest.raises(SearchFailed):
        fill_inbox(store, Down(), "web frameworks", None)

    assert store.list_candidates() == []


def test_since_must_be_an_aware_time(store: SqlStore) -> None:
    adapter = Fake(paper("One"))

    with pytest.raises(ValueError, match="aware time"):
        fill_inbox(store, adapter, "web frameworks", datetime(2026, 11, 1))
    assert adapter.asked == []


# Loading adapters


@dataclass
class Point:
    """Stands in for an importlib.metadata entry point."""

    name: str
    loads: Any
    value: str = "somewhere:Adapter"

    def load(self) -> Any:
        if isinstance(self.loads, Exception):
            raise self.loads
        return self.loads


def installed(monkeypatch: pytest.MonkeyPatch, *points: Point) -> None:
    def entry_points(*, group: str, name: str | None = None) -> list[Point]:
        assert group == "watchbook.sources"
        return [point for point in points if name is None or point.name == name]

    monkeypatch.setattr(adapters_module, "entry_points", entry_points)


def test_load_adapters_gives_each_installed_adapter_by_id(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch, Point("fake", Fake), Point("down", Down))

    assert load_adapters() == Loaded({"fake": Fake, "down": Down}, [])


UNUSABLE = [
    (Point("broken", ImportError("no module named broken")), "can't be loaded: no module named"),
    (Point("broken", object), "isn't a SourceAdapter subclass"),
    (Point("broken", Fake()), "isn't a SourceAdapter subclass"),
    (Point("broken", Fake), "with the ID 'fake'; the entry point must be named"),
]
UNUSABLE_IDS = ["fails", "not-an-adapter", "an-instance", "wrong-name"]


@pytest.mark.parametrize(("point", "problem"), UNUSABLE, ids=UNUSABLE_IDS)
def test_an_unusable_entry_point_is_listed_and_the_others_still_load(
    monkeypatch: pytest.MonkeyPatch, point: Point, problem: str
) -> None:
    installed(monkeypatch, Point("fake", Fake), point)

    loaded = load_adapters()

    assert loaded.adapters == {"fake": Fake}
    [listed] = loaded.problems
    assert re.search(f"entry point 'broken'.*{problem}", listed)


@pytest.mark.parametrize(("point", "problem"), UNUSABLE, ids=UNUSABLE_IDS)
def test_finding_an_unusable_adapter_by_name_is_refused(
    monkeypatch: pytest.MonkeyPatch, point: Point, problem: str
) -> None:
    installed(monkeypatch, point)

    with pytest.raises(AdapterLoadError, match=f"entry point 'broken'.*{problem}"):
        find_adapter("broken")


def test_an_adapter_is_found_by_name_without_loading_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed(monkeypatch, Point("fake", Fake), Point("broken", ImportError("broken")))

    assert find_adapter("fake") is Fake


def test_an_adapter_nobody_installed_or_two_packages_did_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed(monkeypatch, Point("fake", Fake), Point("fake", Fake, "elsewhere:Fake"))

    with pytest.raises(AdapterLoadError, match="no adapter is called 'arxiv'; installed: fake"):
        find_adapter("arxiv")
    with pytest.raises(AdapterLoadError, match="more than one package installs an adapter 'fake'"):
        find_adapter("fake")


def test_a_name_two_packages_install_is_left_out_and_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As find_adapter refuses it: neither package's adapter is the one meant."""
    installed(
        monkeypatch, Point("fake", Fake), Point("fake", Fake, "elsewhere:Fake"), Point("down", Down)
    )

    assert load_adapters() == Loaded(
        {"down": Down},
        ["more than one package installs an adapter 'fake': somewhere:Adapter; elsewhere:Fake"],
    )


# The adapters Watchbook ships

RECORDED = Path(__file__).parent / "fixtures" / "sources"


def test_watchbook_registers_its_own_adapters() -> None:
    shipped = {
        "arxiv": Arxiv,
        "github": GitHub,
        "huggingface-datasets": HuggingFaceDatasets,
        "huggingface-models": HuggingFaceModels,
        "kaggle": Kaggle,
        "openalex": OpenAlex,
        "rss": Rss,
    }
    assert shipped.items() <= load_adapters().adapters.items()


@pytest.mark.parametrize("limit", [0, -5])
@pytest.mark.parametrize(
    "adapter",
    [Arxiv, GitHub, HuggingFaceDatasets, HuggingFaceModels, Kaggle, OpenAlex, Rss],
)
def test_every_adapter_refuses_a_limit_below_one(adapter: type[SourceAdapter], limit: int) -> None:
    with pytest.raises(ValueError, match=f"limit must be at least 1, not {limit}"):
        adapter(limit=limit)  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize(
    "adapter",
    [Arxiv, GitHub, HuggingFaceDatasets, HuggingFaceModels, Kaggle, OpenAlex, Rss],
)
def test_every_adapter_refuses_a_since_with_no_time_zone(adapter: type[SourceAdapter]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("asked the source")

    searcher = adapter(transport=httpx.MockTransport(refuse))  # pyright: ignore[reportCallIssue]

    with pytest.raises(ValueError, match="since must be an aware time"):
        list(searcher.search("https://feed.example/", datetime(2026, 12, 1)))


def test_the_same_paper_from_arxiv_and_openalex_gives_matching_ids() -> None:
    def replay(name: str) -> httpx.MockTransport:
        body = (RECORDED / name).read_bytes()
        return httpx.MockTransport(lambda request: httpx.Response(200, content=body))

    arxiv = Arxiv(transport=replay("arxiv/attention.xml"))
    openalex = OpenAlex(transport=replay("openalex/attention.json"))
    from_arxiv = {f.external_ids["arxiv"]: f for f in arxiv.search("attention", None)}
    from_openalex = {
        f.external_ids["arxiv"]: f
        for f in openalex.search("attention", None)
        if "arxiv" in f.external_ids
    }

    both = sorted(from_arxiv.keys() & from_openalex.keys())
    assert both == ["1706.03762", "2010.13154"]
    for paper in both:
        assert from_arxiv[paper].url == from_openalex[paper].url
    # arXiv's own DOI where OpenAlex has no other; a conference's DOI can differ.
    assert (
        from_arxiv["1706.03762"].external_ids["doi"]
        == (from_openalex["1706.03762"].external_ids["doi"])
    )
    assert from_openalex["2010.13154"].external_ids["doi"].startswith("10.1109/")


# The guide


GUIDE = Path(__file__).parents[1] / "docs" / "sources.md"


def test_every_example_in_the_sources_guide_runs() -> None:
    blocks = re.findall(r"```python\n(.*?)```", GUIDE.read_text(), re.S)
    assert len(blocks) == 2
    namespace: dict[str, Any] = {}

    for number, block in enumerate(blocks, start=1):
        exec(compile(block, f"docs/sources.md, example {number}", "exec"), namespace)

    [candidate] = namespace["added"]
    assert (candidate.source, candidate.title) == ("releases", "Django 6.0 released")
    assert namespace["again"] == []
    namespace["store"].close()


def found_from(item: Any) -> Found:
    return Found(query="q", title=str(required(item, "title")), url="https://example.org/")


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ("text", r"something that isn't an item \(a str\)"),
        ({"id": 7}, r"can't read \(id '7'\): it has no 'title'"),
        ({"title": "T", "meta": [1]}, r"can't read \(title 'T'\): its 'meta' isn't an object"),
    ],
    ids=["not-an-object", "field-missing", "field-of-the-wrong-kind"],
)
def test_an_item_the_source_gave_wrongly_fails_the_search_naming_it(
    item: Any, message: str
) -> None:
    def found(item: Any) -> Found:
        nested(item, "meta")
        return found_from(item)

    with pytest.raises(SearchFailed, match=message):
        list(mapped("A source", [item], found))


def test_a_bug_in_the_adapter_isnt_blamed_on_the_source() -> None:
    def found(item: Any) -> Found:
        return item.title  # a mistake: the item is a mapping

    with pytest.raises(AttributeError):
        list(mapped("A source", [{"title": "T"}], found))


def test_an_item_with_nothing_to_triage_is_left_out() -> None:
    def found(item: Any) -> Found | None:
        return found_from(item) if item.get("title") else None

    assert [f.title for f in mapped("A source", [{"id": 1}, {"title": "T"}], found)] == ["T"]


def test_each_item_left_out_is_logged_naming_the_source_and_the_item(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def found(item: Any) -> Found | None:
        return found_from(item) if item.get("title") else None

    items = [{"id": 1}, {"title": "T"}, {"link": "https://example.org/b"}]
    with caplog.at_level("WARNING", logger="watchbook.sources"):
        kept = list(mapped("A source", items, found))

    assert [f.title for f in kept] == ["T"]
    assert [r.getMessage() for r in caplog.records] == [
        "A source gave an item with nothing to triage (id '1'); left out",
        "A source gave an item with nothing to triage (link 'https://example.org/b'); left out",
    ]
