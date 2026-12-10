"""The SourceAdapter base class, the Found item, and loading adapters by entry point.

An adapter searches one source (GitHub, arXiv, a feed) and maps its results to
``Found`` items itself, so no code pairs each source with each table. What it
finds goes into the inbox as candidates, for triage before anything becomes a
proposal. Adapters register under the ``watchbook.sources`` entry point, named
by their ``id``. How to write one: docs/sources.md.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from importlib.metadata import entry_points
from typing import ClassVar

from watchbook.evidence import normalise_url
from watchbook.store import Candidate, Store
from watchbook.store.interface import JSON

GROUP = "watchbook.sources"


@dataclass(frozen=True)
class Found:
    """One search result, as an adapter maps it, before it goes into the inbox.

    ``url`` is the item's own page, which becomes the evidence if it is
    proposed; it is kept normalised. ``external_ids`` are its other IDs
    (``doi``, ``arxiv``, a repository ID and so on); ``date`` is the item's own
    date as ``YYYY-MM-DD``, if it has one; ``licence`` is its licence as the
    source names it (an SPDX ID where the source gives one), if it names one;
    ``payload`` is the source's raw result.

    A Found that breaks these rules raises ValueError as it is made, so a
    badly mapped result fails in the adapter rather than reaching the inbox.
    """

    query: str
    title: str
    url: str
    external_ids: Mapping[str, JSON] = field(default_factory=dict[str, JSON])
    date: str | None = None
    snippet: str | None = None
    licence: str | None = None
    payload: JSON = None

    def __post_init__(self) -> None:
        for name in ("query", "title"):
            if not getattr(self, name).strip():
                raise ValueError(f"a found item needs a {name}")
        object.__setattr__(self, "url", normalise_url(self.url))
        if "url" in self.external_ids:
            raise ValueError(f"{self.title!r}: give the item's address as url, not in external_ids")
        if self.date is not None and not _is_day(self.date):
            raise ValueError(f"{self.title!r}: date must be YYYY-MM-DD, not {self.date!r}")


def _is_day(text: str) -> bool:
    try:
        return date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


class SourceAdapter(ABC):
    """The base every source adapter extends.

    Settings such as an API token are the adapter's own ``__init__`` arguments.
    """

    id: ClassVar[str]
    """The adapter's ID: its entry point's name, and what its candidates record."""

    url: ClassVar[str]
    """The address the adapter searches, such as ``https://api.github.com``."""

    @abstractmethod
    def search(self, query: str, since: datetime | None) -> Iterable[Found]:
        """What the source holds for ``query``, new since ``since`` (an aware time).

        None means no lower bound. Raise SearchFailed when the source can't be
        searched (it is down, refuses the request or answers with nonsense);
        any other exception is a bug in the adapter.
        """
        ...


def checked_limit(limit: int) -> int:
    """``limit``, the most results one search gives, refused with ValueError below 1."""
    if limit < 1:
        raise ValueError(f"limit must be at least 1, not {limit}")
    return limit


class AdapterLoadError(Exception):
    """An entry point in ``watchbook.sources`` isn't a usable adapter."""


class SearchFailed(Exception):
    """A source couldn't be searched. A run over several adapters goes on to the next."""


def fill_inbox(
    store: Store, adapter: SourceAdapter, query: str, since: datetime | None
) -> list[Candidate]:
    """Search with ``adapter`` and put each new item into the inbox; return the candidates added.

    An item whose URL is already in the inbox, from any adapter and with any
    status, is skipped, so running a search again adds only what is new. The
    whole search runs before anything is written, so a failure (SearchFailed,
    or ValueError for an item the adapter mapped wrongly) adds nothing, and the
    store isn't locked while the source is being searched.
    """
    if since is not None and since.utcoffset() is None:
        raise ValueError(f"since must be an aware time, not {since!r}")
    found = list(adapter.search(query, since))
    added: list[Candidate] = []
    with store.transaction():
        seen = {c.external_ids.get("url") for c in store.list_candidates()}
        for item in found:
            if item.url in seen:
                continue
            seen.add(item.url)
            added.append(
                store.add_candidate(
                    source=adapter.id,
                    query=item.query,
                    title=item.title,
                    external_ids={**item.external_ids, "url": item.url},
                    date=item.date,
                    snippet=item.snippet,
                    licence=item.licence,
                    payload=item.payload,
                )
            )
    return added


def load_adapters() -> dict[str, type[SourceAdapter]]:
    """Every installed adapter class, by ID.

    Raises AdapterLoadError for an entry point that fails to load, doesn't name
    a SourceAdapter subclass, whose name differs from the adapter's ID, or whose
    adapter has no url.
    """
    adapters: dict[str, type[SourceAdapter]] = {}
    for point in entry_points(group=GROUP):
        where = f"entry point {point.name!r} ({point.value})"
        try:
            loaded = point.load()
        except Exception as error:
            raise AdapterLoadError(f"{where} can't be loaded: {error}") from error
        if not (isinstance(loaded, type) and issubclass(loaded, SourceAdapter)):
            raise AdapterLoadError(f"{where} isn't a SourceAdapter subclass")
        if getattr(loaded, "id", None) != point.name:
            raise AdapterLoadError(
                f"{where} loads an adapter with the ID {getattr(loaded, 'id', None)!r}; "
                "the entry point must be named for the adapter's ID"
            )
        if not isinstance(getattr(loaded, "url", None), str) or not loaded.url:
            raise AdapterLoadError(f"{where} loads an adapter with no url")
        adapters[point.name] = loaded
    return adapters
