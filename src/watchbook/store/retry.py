"""Retrying a write transaction that couldn't get the store's write lock.

SQLite doesn't queue writers. A writer that finds the lock taken sleeps and
tries again until its busy timeout passes, so under heavy contention it can give
up even when no one holds the lock for long (ADR 8). The core's write path runs
each whole transaction through retry_busy, so a busy moment doesn't reach people.
"""

import random
import time
from collections.abc import Callable

from watchbook.store.interface import StoreBusy


def retry_busy[T](
    work: Callable[[], T],
    *,
    attempts: int = 3,
    delay: float = 0.05,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
) -> T:
    """``work()``, run again after StoreBusy, up to ``attempts`` times in all.

    ``work`` must open and finish its own ``store.transaction()``, so a retry
    repeats the whole transaction from the start; a busy write has already been
    rolled back. Don't call it inside another transaction: that transaction
    already holds the write lock, so nothing inside it can be busy.

    Between attempts it sleeps ``delay`` seconds, doubling each time, scaled by
    a random factor from 0.5 to 1.5 so that processes retrying together spread
    out. The last StoreBusy is raised if every attempt is busy.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be at least 1, not {attempts!r}")
    for attempt in range(attempts):
        try:
            return work()
        except StoreBusy:
            if attempt == attempts - 1:
                raise
            sleep(delay * 2**attempt * (0.5 + jitter()))
    raise AssertionError("unreachable")  # pragma: no cover
