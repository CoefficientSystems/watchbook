"""Asking a source politely: one client setup, and waiting out its rate limit.

Every adapter asks its source through ``get``. When the source says it is
limiting requests (a 429, or a 403 with no requests left, as GitHub gives), it
waits for the time the source names, if that is within ``max_wait`` seconds, and
asks again; otherwise the search fails with ``SearchFailed`` saying when to try.
A run that stops this way resumes on its next search: ``since`` and the inbox's
URL check keep it from adding anything twice.
"""

import time
from collections.abc import Mapping
from email.utils import parsedate_to_datetime

import httpx

from watchbook import __version__
from watchbook.sources.adapters import SearchFailed

TIMEOUT = 60
ATTEMPTS = 3  # tries of one request, waits included

# Replaced in tests, so no test waits for real.
_sleep = time.sleep
_now = time.time


def pause(seconds: float) -> None:
    """Wait between one request and the next, for a source that limits a burst of them."""
    if seconds > 0:
        _sleep(seconds)


def open_client(
    transport: httpx.BaseTransport | None, headers: Mapping[str, str] | None = None
) -> httpx.Client:
    """A client for one search, naming Watchbook as the user agent."""
    return httpx.Client(
        transport=transport,
        timeout=TIMEOUT,
        headers={"user-agent": f"watchbook/{__version__}", **(headers or {})},
    )


def get(
    client: httpx.Client,
    url: str,
    *,
    source: str,
    params: Mapping[str, str] | None = None,
    max_wait: float = 60,
    hint: str = "",
) -> httpx.Response:
    """``url``'s answer, after waiting out the source's rate limit if it is short enough.

    Raises SearchFailed when the source can't be reached, or limits requests for
    longer than ``max_wait`` seconds or past ``ATTEMPTS`` tries; ``hint`` ends
    that message (how to get a higher limit, say). Any other answer is returned,
    for the adapter to judge.
    """
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = client.get(url, params=params)
        except httpx.HTTPError as error:
            raise SearchFailed(f"{source} couldn't be reached: {error}") from None
        if not _limited(response):
            return response
        wait = _wait(response)
        if wait is None or wait > max_wait or attempt == ATTEMPTS:
            when = (
                f"; try again in {round(wait)} seconds" if wait is not None else "; try again later"
            )
            raise SearchFailed(
                f"{source} is limiting requests ({response.status_code}){when}{hint}"
            )
        _sleep(wait)
    raise AssertionError("unreachable")  # the last attempt returns or raises


def _limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    # GitHub answers 403, with no requests left, when its limit is spent.
    return response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"


def _wait(response: httpx.Response) -> float | None:
    """Seconds until the source will answer again, as it says, or None if it doesn't."""
    headers = response.headers
    if (after := headers.get("retry-after")) is not None:
        if after.strip().isdigit():
            return float(after)
        try:
            return max(0.0, parsedate_to_datetime(after).timestamp() - _now())
        except (TypeError, ValueError):
            return None
    if (reset := headers.get("x-ratelimit-reset", "")).isdigit():
        # GitHub gives a Unix time; OpenAlex, the seconds left. No wait is a billion seconds.
        seconds = int(reset)
        return max(0.0, seconds - _now()) if seconds > 1_000_000_000 else float(seconds)
    # The IETF RateLimit header, as Hugging Face gives it: "api";r=0;t=202
    for part in headers.get("ratelimit", "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "t" and value.isdigit():
            return float(value)
    return None
