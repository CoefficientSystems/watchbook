"""Every adapter Watchbook ships, run through fill_inbox on its recorded answers.

What each adapter maps is tested in its own file; this checks what every one of
them owes the inbox: valid candidates, under its own ID, with external IDs of
the documented keys in their normal form, and nothing added twice.
"""

import re
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from watchbook.sources import SourceAdapter, fill_inbox, ids, load_adapters
from watchbook.sources.arxiv import Arxiv
from watchbook.sources.github import GitHub
from watchbook.sources.googlenews import GoogleNews
from watchbook.sources.huggingface import HuggingFaceDatasets, HuggingFaceModels
from watchbook.sources.kaggle import Kaggle
from watchbook.sources.openalex import OpenAlex
from watchbook.sources.recording import pages, replaying
from watchbook.sources.rss import Rss
from watchbook.store.sql import SqlStore

RECORDED = Path(__file__).parent / "fixtures" / "sources"
GUIDE = Path(__file__).parents[1] / "docs" / "sources.md"

type Make = Callable[[httpx.BaseTransport], SourceAdapter]

# Each shipped adapter, with a search tests/fixtures/sources/record.py recorded for it.
SHIPPED: dict[str, tuple[Make, str, str]] = {
    "arxiv": (
        lambda transport: Arxiv(limit=50, transport=transport),
        'ti:"attention is all you need"',
        "arxiv/attention.xml",
    ),
    "openalex": (
        lambda transport: OpenAlex(limit=5, transport=transport),
        "attention is all you need",
        "openalex/attention.json",
    ),
    "github": (
        lambda transport: GitHub(limit=6, transport=transport),
        "python web framework stars:>5000",
        "github/frameworks.json",
    ),
    "huggingface-datasets": (
        lambda transport: HuggingFaceDatasets(limit=5, transport=transport),
        "squad",
        "huggingface/datasets.json",
    ),
    "huggingface-models": (
        lambda transport: HuggingFaceModels(limit=3, transport=transport),
        "whisper",
        "huggingface/models.json",
    ),
    "kaggle": (
        lambda transport: Kaggle(limit=25, transport=transport),
        "titanic",
        "kaggle/titanic.json",
    ),
    "googlenews": (
        lambda transport: GoogleNews(limit=100, transport=transport),
        "deepfake",
        "googlenews/deepfake.xml",
    ),
    "rss": (
        lambda transport: Rss(limit=100, transport=transport),
        "https://feeds.bbci.co.uk/news/technology/rss.xml",
        "rss/bbc-technology.xml",
    ),
}
# The keys whose values have a normal form in watchbook.sources.ids.
NORMAL = {"doi": ids.doi, "arxiv": ids.arxiv, "googlenews": ids.googlenews}


@pytest.fixture
def store() -> Iterator[SqlStore]:
    store = SqlStore("sqlite://")
    yield store
    store.close()


def adapter(name: str) -> tuple[SourceAdapter, str]:
    make, query, first = SHIPPED[name]
    return make(replaying(*pages(RECORDED / first))), query


def documented_keys() -> set[str]:
    section = GUIDE.read_text().split("### External ID keys", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `([a-z]+)` \|", section, re.M))


def test_every_shipped_adapter_is_in_the_contract() -> None:
    shipped = {
        name
        for name, found in load_adapters().adapters.items()
        if found.__module__.startswith("watchbook.sources.")
    }
    assert shipped == SHIPPED.keys()


@pytest.mark.parametrize("name", SHIPPED)
def test_a_shipped_adapter_fills_the_inbox_once(store: SqlStore, name: str) -> None:
    searcher, query = adapter(name)

    added = fill_inbox(store, searcher, query, None)

    assert added, "the recorded answer gives at least one candidate"
    keys = documented_keys()
    for candidate in added:
        assert (candidate.source, candidate.query, candidate.status) == (name, query, "new")
        assert str(candidate.external_ids["url"]).startswith(("https://", "http://"))
        assert set(candidate.external_ids) - {"url"} <= keys
        for key, normal in NORMAL.items():
            if key in candidate.external_ids:
                value = str(candidate.external_ids[key])
                assert normal(value) == value, f"{key} {value!r} isn't in its normal form"
    again, _ = adapter(name)
    assert fill_inbox(store, again, query, None) == []


def test_a_paper_on_arxiv_is_added_once_whichever_source_finds_it(store: SqlStore) -> None:
    arxiv, arxiv_query = adapter("arxiv")
    openalex, openalex_query = adapter("openalex")

    from_arxiv = fill_inbox(store, arxiv, arxiv_query, None)
    from_openalex = fill_inbox(store, openalex, openalex_query, None)

    # 2010.13154 has a different DOI from each source, but one abstract page.
    on_arxiv = {c.external_ids["arxiv"] for c in from_arxiv}
    assert {"1706.03762", "2010.13154"} <= on_arxiv
    assert [c.external_ids.get("arxiv") for c in from_openalex] == [None] * len(from_openalex)
    assert len(from_openalex) == 3  # of five works, the three not on arXiv


@pytest.mark.parametrize(
    "make",
    [
        lambda key: OpenAlex(key),
        lambda key: GitHub(key),
        lambda key: HuggingFaceDatasets(key),
        lambda key: Kaggle("someone", key),
    ],
    ids=["openalex", "github", "huggingface", "kaggle"],
)
def test_a_credential_that_cant_be_a_header_is_refused_without_showing_it(
    make: Callable[[str], SourceAdapter],
) -> None:
    with pytest.raises(ValueError, match="printable ASCII") as refused:
        make("SECRET\nKEY")
    assert "SECRET" not in str(refused.value)


@pytest.mark.parametrize("name", ["openalex", "github", "huggingface-datasets", "kaggle"])
def test_a_credential_never_shows_in_the_adapters_repr(name: str) -> None:
    made = {
        "openalex": lambda: OpenAlex("sk-not-real"),
        "github": lambda: GitHub("sk-not-real"),
        "huggingface-datasets": lambda: HuggingFaceDatasets("sk-not-real"),
        "kaggle": lambda: Kaggle("someone", "sk-not-real"),
    }[name]()

    assert "sk-not-real" not in f"{made!r} {made} {vars(made)}"
