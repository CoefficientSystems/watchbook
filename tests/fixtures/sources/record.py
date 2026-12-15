"""Record each source's answers to the searches the source adapter tests replay.

Runs each search through the adapter itself, so the fixtures are the answers to
the adapters' own requests, and saves each answer in a folder per source, named
for its search (with -2, -3 for further pages). Every source is searched without
credentials, so no key or token ever reaches a fixture. A search whose fixtures
exist is skipped, so one a source refused (arXiv limits its rate) can be
recorded on a later run. Run it only to add or refresh fixtures:

    uv run python tests/fixtures/sources/record.py

Tests never fetch; they read what this script saved.
"""

import time
from collections.abc import Callable
from pathlib import Path

import httpx

from watchbook.sources import SearchFailed, SourceAdapter
from watchbook.sources.arxiv import Arxiv
from watchbook.sources.github import GitHub
from watchbook.sources.googlenews import GoogleNews
from watchbook.sources.huggingface import HuggingFaceDatasets, HuggingFaceModels
from watchbook.sources.kaggle import Kaggle
from watchbook.sources.openalex import OpenAlex
from watchbook.sources.rss import Rss

HERE = Path(__file__).parent

type Adapter = Callable[[httpx.BaseTransport], SourceAdapter]

# One paper in both: "Attention Is All You Need" (arXiv 1706.03762), among the
# 36 arXiv papers with the phrase in their title. Protein folding papers from
# 2000 to 2006, before arXiv's IDs changed style in 2007, include old-style IDs
# and journal DOIs that arXiv lists.
SEARCHES: dict[str, tuple[Adapter, str]] = {
    "arxiv/attention": (
        lambda transport: Arxiv(limit=50, transport=transport),
        'ti:"attention is all you need"',
    ),
    "arxiv/journal": (
        lambda transport: Arxiv(limit=10, transport=transport),
        'ti:"protein folding" AND cat:q-bio.BM AND submittedDate:[200001010000 TO 200612312359]',
    ),
    "openalex/attention": (
        lambda transport: OpenAlex(limit=5, transport=transport),
        "attention is all you need",
    ),
    # Licences of several kinds; Kaggle's limit spans two of its 20-result pages.
    "github/frameworks": (
        lambda transport: GitHub(limit=6, transport=transport),
        "python web framework stars:>5000",
    ),
    "huggingface/datasets": (
        lambda transport: HuggingFaceDatasets(limit=5, transport=transport),
        "squad",
    ),
    "huggingface/models": (
        lambda transport: HuggingFaceModels(limit=3, transport=transport),
        "whisper",
    ),
    # One request each: Google News's search, an RSS feed and an Atom feed.
    "googlenews/deepfake": (
        lambda transport: GoogleNews(limit=100, transport=transport),
        "deepfake",
    ),
    "rss/bbc-technology": (
        lambda transport: Rss(limit=100, transport=transport),
        "https://feeds.bbci.co.uk/news/technology/rss.xml",
    ),
    "rss/flask-releases": (
        lambda transport: Rss(limit=100, transport=transport),
        "https://github.com/pallets/flask/releases.atom",
    ),
    "kaggle/titanic": (
        lambda transport: Kaggle(limit=25, transport=transport),
        "titanic",
    ),
}
EXTENSION = {
    "arxiv": ".xml",
    "openalex": ".json",
    "github": ".json",
    "huggingface": ".json",
    "kaggle": ".json",
    "googlenews": ".xml",
    "rss": ".xml",
}


class Saving(httpx.BaseTransport):
    """The network, keeping each answer's body."""

    def __init__(self) -> None:
        self.network = httpx.HTTPTransport()
        self.bodies: list[bytes] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self.network.handle_request(request)
        self.bodies.append(response.read())
        return response

    def close(self) -> None:
        self.network.close()


def main() -> None:
    for name, (adapter, query) in SEARCHES.items():
        source = name.split("/")[0]
        first = HERE / f"{name}{EXTENSION[source]}"
        if first.exists():
            continue  # delete a search's files to record it again
        if source == "arxiv":
            time.sleep(5)  # arXiv asks for at least 3 seconds between requests
        saving = Saving()
        try:
            list(adapter(saving).search(query, None))
        except SearchFailed as failed:
            print(f"skipped {name}: {failed}; run again later")
            continue
        first.parent.mkdir(exist_ok=True)
        for page, body in enumerate(saving.bodies, start=1):
            path = first if page == 1 else HERE / f"{name}-{page}{EXTENSION[source]}"
            path.write_bytes(body)
            print(f"wrote {path.relative_to(HERE)} ({len(body)} bytes)")


if __name__ == "__main__":
    main()
