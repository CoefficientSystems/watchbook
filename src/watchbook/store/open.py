"""Open a project's store from the ``store`` URL in its ``watchbook.yaml``."""

from pathlib import Path

from watchbook.schema import Project
from watchbook.store.interface import Store, StoreError
from watchbook.store.sql import (
    DEFAULT_BUSY_TIMEOUT,
    Clock,
    SqlStore,
    is_in_memory,
    parse_store_url,
    utc_now,
)


def open_store(
    project: Project,
    *,
    create: bool = False,
    clock: Clock = utc_now,
    busy_timeout: float = DEFAULT_BUSY_TIMEOUT,
) -> Store:
    """The project's store.

    Only ``watchbook init``, the seed import and restore pass ``create``; every other
    command opens an existing store, and a missing one raises StoreNotFound
    rather than leaving an empty register behind (ADR 8). Raises StoreError for
    a URL Watchbook can't use, and StoreFormatError for a database that is newer
    than this Watchbook or isn't a Watchbook store.

    ``busy_timeout`` is how many seconds a write waits for the write lock; an
    interactive command can ask for longer than the default.
    """
    # project.store_url already has a relative SQLite path made absolute against
    # the folder holding watchbook.yaml (ADR 3); that rule lives in the loader only.
    url = project.store_url
    try:
        parsed = parse_store_url(url)
    except StoreError as error:
        raise StoreError(f"watchbook.yaml: {error}") from None
    if not is_in_memory(parsed) and not Path(str(parsed.database)).is_absolute():
        raise StoreError(
            f"store {url!r} has a relative path, but the loader should have resolved it "
            "against the project"
        )
    return SqlStore(url, create=create, clock=clock, busy_timeout=busy_timeout)
