"""Source adapters: how discovery fetches candidates from many sources.

The base class is in ``adapters``; each adapter gets a module of its own. What
every adapter shares is in ``http`` (asking a source and holding a credential),
``ids`` (one form for each kind of external ID) and ``recording`` (recording a
source's answers for tests). How to write one: docs/sources.md. An adapter
isn't the store's ``Source``, which is a page cited as evidence.
"""

from watchbook.sources import ids
from watchbook.sources.adapters import (
    AdapterLoadError,
    Found,
    Loaded,
    SearchFailed,
    SourceAdapter,
    Unreadable,
    fill_inbox,
    find_adapter,
    load_adapters,
    mapped,
    nested,
    paged,
    required,
)

__all__ = [
    "AdapterLoadError",
    "Found",
    "Loaded",
    "SearchFailed",
    "SourceAdapter",
    "Unreadable",
    "fill_inbox",
    "find_adapter",
    "ids",
    "load_adapters",
    "mapped",
    "nested",
    "paged",
    "required",
]
