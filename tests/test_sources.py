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
    SearchFailed,
    SourceAdapter,
    fill_inbox,
    load_adapters,
)
from watchbook.sources import adapters as adapters_module
from watchbook.sources.arxiv import Arxiv
from watchbook.sources.github import GitHub
from watchbook.sources.huggingface import HuggingFaceDatasets, HuggingFaceModels
from watchbook.sources.kaggle import Kaggle
from watchbook.sources.openalex import OpenAlex
from watchbook.store.sql import SqlStore

SINCE = datetime(2026, 11, 1, tzinfo=UTC)


class Fake(SourceAdapter):
    """Finds what it was given, and remembers what it was asked."""

    id = "fake"
    url = "https://fake.example"

    def __init__(self, *found: Found) -> None:
        self.found = found
        self.asked: list[tuple[str, datetime | None]] = []

    def search(self, query: str, since: datetime | None) -> Iterable[Found]:
        self.asked.append((query, since))
        return self.found


class Down(SourceAdapter):
    id = "down"
    url = "https://down.example"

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
    def entry_points(*, group: str) -> list[Point]:
        assert group == "watchbook.sources"
        return list(points)

    monkeypatch.setattr(adapters_module, "entry_points", entry_points)


def test_load_adapters_gives_each_installed_adapter_by_id(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch, Point("fake", Fake), Point("down", Down))

    assert load_adapters() == {"fake": Fake, "down": Down}


class NoUrl(Fake):
    id = "no-url"
    url = ""


@pytest.mark.parametrize(
    ("point", "problem"),
    [
        (Point("fake", ImportError("no module named fake")), "can't be loaded: no module named"),
        (Point("fake", object), "isn't a SourceAdapter subclass"),
        (Point("fake", Fake()), "isn't a SourceAdapter subclass"),
        (Point("arxiv", Fake), "with the ID 'fake'; the entry point must be named"),
        (Point("no-url", NoUrl), "with no url"),
    ],
    ids=["fails", "not-an-adapter", "an-instance", "wrong-name", "no-url"],
)
def test_an_unusable_entry_point_is_refused(
    monkeypatch: pytest.MonkeyPatch, point: Point, problem: str
) -> None:
    installed(monkeypatch, point)

    with pytest.raises(AdapterLoadError, match=f"entry point '{point.name}'.*{problem}"):
        load_adapters()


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
    }
    assert shipped.items() <= load_adapters().items()


@pytest.mark.parametrize("limit", [0, -5])
@pytest.mark.parametrize(
    "adapter", [Arxiv, GitHub, HuggingFaceDatasets, HuggingFaceModels, Kaggle, OpenAlex]
)
def test_every_adapter_refuses_a_limit_below_one(adapter: type[SourceAdapter], limit: int) -> None:
    with pytest.raises(ValueError, match=f"limit must be at least 1, not {limit}"):
        adapter(limit=limit)  # pyright: ignore[reportCallIssue]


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
