"""The SourceAdapter base class, the Found item, and loading adapters by entry point.

An adapter searches one source (GitHub, arXiv, a feed) and maps its results to
``Found`` items itself, so no code pairs each source with each table. What it
finds goes into the inbox as candidates, for triage before anything becomes a
proposal. Adapters register under the ``watchbook.sources`` entry point, named
by their ``id``. How to write one: docs/sources.md.
"""

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from importlib.metadata import EntryPoint, entry_points
from typing import Any, ClassVar, NamedTuple, cast

from watchbook.evidence import normalise_url, url_problem
from watchbook.store import Candidate, Store
from watchbook.store.interface import JSON

GROUP = "watchbook.sources"
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Found:
    """One search result, as an adapter maps it, before it goes into the inbox.

    ``url`` is the item's own page, an http or https address, which becomes the
    evidence if it is proposed; it is kept normalised. ``external_ids`` are its
    other IDs (``doi``, ``arxiv``, a repository ID and so on); ``date`` is the
    item's own date as ``YYYY-MM-DD``, if it has one; ``licence`` is its licence
    as the source names it (an SPDX ID where the source gives one), if it names
    one; ``payload`` is the source's raw result.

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
        if problem := url_problem(self.url):
            raise ValueError(f"{self.title!r}: {problem}")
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

    @abstractmethod
    def search(self, query: str, since: datetime | None) -> Iterable[Found]:
        """What the source holds for ``query``, new since ``since`` (an aware time).

        None means no lower bound. Raise SearchFailed when the source can't be
        searched (it is down, refuses the request or answers with nonsense);
        any other exception is a bug in the adapter.
        """
        ...


def checked_since(since: datetime | None) -> None:
    """Refuse, with ValueError, a ``since`` with no time zone: when it is would be a guess."""
    if since is not None and since.utcoffset() is None:
        raise ValueError(f"since must be an aware time, not {since!r}")


def checked_limit(limit: int) -> int:
    """``limit``, the most results one search gives, refused with ValueError below 1."""
    if limit < 1:
        raise ValueError(f"limit must be at least 1, not {limit}")
    return limit


def paged[T](
    page: Callable[[int], Sequence[T]],
    *,
    limit: int,
    per_page: int,
    past: Callable[[T], bool] | None = None,
) -> list[T]:
    """Up to ``limit`` items, from ``page`` asked for page 1, 2 and so on.

    A page shorter than ``per_page`` is the last. With ``past``, the source gives
    newest first, and paging stops at the first item ``past`` says is too old.
    """
    items: list[T] = []
    number = 1
    while len(items) < limit:
        got = page(number)
        for item in got:
            if past is not None and past(item):
                return items[:limit]
            items.append(item)
        if len(got) < per_page:
            break
        number += 1
    return items[:limit]


def mapped(
    source: str,
    items: Iterable[object],
    found: Callable[[Mapping[str, Any]], Found | None],
) -> Iterator[Found]:
    """Each of ``items`` as ``found`` maps it, under one policy for a malformed item.

    ``found`` gives None for an item with nothing to triage, no title or no page
    to cite, and it is left out with a warning naming it, so a source that stops
    sending titles or links doesn't pass for a quiet day. An item that isn't an
    object, one ``found`` raises Unreadable for (a field missing or of the wrong
    kind), or one whose Found raises ValueError (a date that isn't a day) fails
    the search with SearchFailed naming it: the source answered with nonsense,
    and an item quietly dropped would hide that. Any other exception is a bug in
    the adapter, and is raised as it is.
    """
    for item in items:
        if not isinstance(item, Mapping):
            kind = type(item).__name__
            raise SearchFailed(f"{source} gave something that isn't an item (a {kind})")
        try:
            result = found(cast(Mapping[str, Any], item))
        except (Unreadable, ValueError) as error:
            raise SearchFailed(
                f"{source} gave an item Watchbook can't read ({_named(item)}): {error}"
            ) from None
        if result is None:
            log.warning(
                "%s gave an item with nothing to triage (%s); left out", source, _named(item)
            )
        else:
            yield result


class Unreadable(Exception):
    """An item a source gave isn't the shape its adapter reads: a field is missing
    or of the wrong kind. Raised while ``mapped`` maps it, it fails the search."""


def required(item: Mapping[str, Any], key: str) -> Any:
    """The item's ``key``, refused with Unreadable when it is missing or null."""
    value = item.get(key)
    if value is None:
        raise Unreadable(f"it has no {key!r}")
    return value


def nested(item: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """The object the item holds under ``key``, empty when there is none; refused with
    Unreadable when it is something else."""
    value = item.get(key) or {}
    if not isinstance(value, Mapping):
        raise Unreadable(f"its {key!r} isn't an object")
    return cast(Mapping[str, Any], value)


def _named(item: Mapping[Any, Any]) -> str:
    """The item, by the first ID or title it has, for a message."""
    for key in ("id", "ref", "full_name", "link", "title"):
        value = item.get(key)
        if isinstance(value, str | int) and str(value).strip():
            return f"{key} {str(value)[:100]!r}"
    return "with no ID"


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
    checked_since(since)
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


class Loaded(NamedTuple):
    """Every installed adapter that loads, by ID, and what is wrong with each that doesn't."""

    adapters: dict[str, type[SourceAdapter]]
    problems: list[str]


def find_adapter(name: str) -> type[SourceAdapter]:
    """The installed adapter called ``name``, loaded and checked; no other is loaded,
    so a broken package elsewhere can't stop it.

    Raises AdapterLoadError when no package, or more than one, installs an adapter
    by that name, or when its entry point isn't a usable adapter.
    """
    points = list(entry_points(group=GROUP, name=name))
    if not points:
        known = ", ".join(sorted(p.name for p in entry_points(group=GROUP))) or "none"
        raise AdapterLoadError(f"no adapter is called {name!r}; installed: {known}")
    if len(points) > 1:
        raise AdapterLoadError(_clash(name, points))
    return _loaded(points[0])


def load_adapters() -> Loaded:
    """Every installed adapter, by ID. An entry point that isn't a usable adapter, or a
    name more than one package installs, is left out and its problem listed, as
    ``find_adapter`` refuses it, so one broken package doesn't hide the others."""
    by_name: dict[str, list[EntryPoint]] = {}
    for point in entry_points(group=GROUP):
        by_name.setdefault(point.name, []).append(point)
    adapters: dict[str, type[SourceAdapter]] = {}
    problems: list[str] = []
    for name, points in by_name.items():
        if len(points) > 1:
            problems.append(_clash(name, points))
            continue
        try:
            adapters[name] = _loaded(points[0])
        except AdapterLoadError as error:
            problems.append(str(error))
    return Loaded(adapters, problems)


def _clash(name: str, points: list[EntryPoint]) -> str:
    listed = "; ".join(point.value for point in points)
    return f"more than one package installs an adapter {name!r}: {listed}"


def _loaded(point: EntryPoint) -> type[SourceAdapter]:
    """The adapter class ``point`` names. Raises AdapterLoadError for one that fails to
    load, isn't a SourceAdapter subclass, or is named other than the adapter's ID."""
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
    return loaded
