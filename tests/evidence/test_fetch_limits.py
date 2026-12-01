"""Time limits, parallel fetching and the pending result (ADR 11)."""

import threading
import time
from collections.abc import Iterator
from typing import Any, cast

import httpx
import pytest

from watchbook.evidence import Fetcher, FetchFailed, QuoteChecker
from watchbook.store import Store
from watchbook.store.sql import SqlStore

QUOTE = "The quick brown fox jumps over the lazy dog"


@pytest.fixture
def store() -> Iterator[Store]:
    opened = SqlStore("sqlite://")
    yield opened
    opened.close()


def page(text: str = f"{QUOTE} near the river bank.") -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/plain"}, content=text.encode())


def slow(seconds: float) -> httpx.MockTransport:
    def serve(request: httpx.Request) -> httpx.Response:
        time.sleep(seconds)
        return page()

    return httpx.MockTransport(serve)


def check(checker: QuoteChecker, url: str, quote: str = QUOTE) -> dict[str, Any]:
    return cast(dict[str, Any], checker.check(url, quote))


class Drip(httpx.SyncByteStream):
    """A body that arrives one byte every 0.1 seconds, for two seconds."""

    def __iter__(self) -> Iterator[bytes]:
        for _ in range(20):
            time.sleep(0.1)
            yield b"z"


def test_a_page_that_drips_is_cut_off_by_the_clock() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/plain"}, stream=Drip())

    start = time.monotonic()
    with (
        Fetcher(transport=httpx.MockTransport(serve), timeout=0.3) as fetcher,
        pytest.raises(FetchFailed, match=r"took too long: over 0.3 seconds"),
    ):
        fetcher.fetch("https://slow.example/")

    assert time.monotonic() - start < 1.0


def test_the_checker_gives_up_on_a_page_at_its_time_limit(store: Store) -> None:
    with Fetcher(transport=slow(2), timeout=0.3) as fetcher:
        checker = QuoteChecker(store, fetcher, batch_seconds=5)
        start = time.monotonic()
        checker.prefetch(["https://slow.example/"])
        elapsed = time.monotonic() - start
        result = check(checker, "https://slow.example/")

    assert elapsed < 1.0
    assert result["result"] == "fetch_failed"
    assert "took too long" in result["reason"]


def test_a_batch_fetches_its_pages_in_parallel_each_once(store: Store) -> None:
    seen: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        time.sleep(0.2)
        return page()

    urls = [f"https://site.example/{n}" for n in range(6)]
    with Fetcher(transport=httpx.MockTransport(serve)) as fetcher:
        checker = QuoteChecker(store, fetcher, batch_seconds=5)
        start = time.monotonic()
        checker.prefetch(urls + [f"{url}#again" for url in urls])
        elapsed = time.monotonic() - start
        results = [check(checker, url)["result"] for url in urls]

    assert elapsed < 0.8  # one at a time would take 1.2 seconds
    assert sorted(seen) == sorted(urls)
    assert results == ["verified"] * 6


def test_a_page_not_fetched_within_the_batch_limit_is_pending(store: Store) -> None:
    with Fetcher(transport=slow(1), timeout=5) as fetcher:
        checker = QuoteChecker(store, fetcher, batch_seconds=0.2)
        start = time.monotonic()
        checker.prefetch(["https://slow.example/"])
        elapsed = time.monotonic() - start
        result = check(checker, "https://slow.example/")

    assert elapsed < 0.6
    assert result["result"] == "pending"
    assert "checked_at" in result
    assert "evidence.batch_seconds" in result["reason"]
    assert "watchbook evidence recheck" in result["reason"]


class MainThreadOnly:
    """A store that fails if anything calls it from another thread."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def __getattr__(self, name: str) -> object:
        assert threading.current_thread() is threading.main_thread(), name
        return getattr(self._store, name)


def test_fetching_threads_never_touch_the_store(store: Store) -> None:
    guarded = cast(Store, MainThreadOnly(store))
    urls = [f"https://site.example/{n}" for n in range(4)]
    with Fetcher(transport=slow(0.05)) as fetcher:
        checker = QuoteChecker(guarded, fetcher, batch_seconds=5)
        checker.prefetch(urls)
        checker.store_texts()

    assert check(checker, urls[0])["result"] == "verified"


def test_an_exact_match_says_so_and_a_loose_one_doesnt(store: Store) -> None:
    text = "It is not. Safe to use in production environments today."
    transport = httpx.MockTransport(lambda request: page(text))
    with Fetcher(transport=transport) as fetcher:
        checker = QuoteChecker(store, fetcher)
        exact = check(checker, "https://e.org/", "It is not. Safe to use in production")
        loose = check(checker, "https://e.org/", "It is not safe to use, in production")
        missing = check(checker, "https://e.org/", "Entirely different words here")

    assert (exact["result"], exact["exact"]) == ("verified", True)
    assert (loose["result"], loose["exact"]) == ("verified", False)
    assert "exact" not in missing
