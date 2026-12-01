"""Fetching a cited page, within a time limit, a size cap and the network policy (ADR 6, 11, 12).

``timeout`` limits one whole fetch by the clock, not each read: a page that
drips its body slowly is cut off. The fetcher checks it between chunks, so on
its own it can overrun by one read; ``QuoteChecker`` holds the caller to the
limit exactly.

Every request goes through ``GuardedTransport``, so internal addresses are
refused on the first URL and on every redirect (ADR 12). Proxy environment
variables are ignored, because through a proxy the checks can't see where a
connection goes.

Tests never touch the network: they pass a transport that serves recorded
pages (watchbook.evidence.recorded), which the guard wraps without doing DNS.
"""

import time
from dataclasses import dataclass

import httpx

from watchbook import __version__
from watchbook.evidence.guard import (
    AddressRefused,
    GuardedTransport,
    NetworkPolicy,
    Resolver,
    system_resolve,
)

USER_AGENT = f"watchbook/{__version__}"
MAX_REDIRECTS = 5


class FetchFailed(Exception):
    """The page couldn't be fetched: a refused address, an error status, too slow, or too large."""


@dataclass(frozen=True)
class Page:
    """A fetched page: its final URL after redirects, its content type and its body."""

    url: str
    content_type: str
    body: bytes
    encoding: str | None


def too_slow(seconds: float) -> str:
    """Why a fetch was cut off by ``evidence.timeout_seconds``."""
    return f"the page took too long: over {seconds:g} seconds (evidence.timeout_seconds)"


class Fetcher:
    """Fetches pages over HTTP(S), one client for many fetches, safe to share between threads.

    Use it as a context manager, or call ``close`` when done. Pass
    ``transport`` to serve pages without the network (recorded pages, tests).
    """

    def __init__(
        self,
        *,
        timeout: float = 20,
        max_bytes: int = 5_000_000,
        transport: httpx.BaseTransport | None = None,
        policy: NetworkPolicy | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes
        policy = policy or NetworkPolicy()
        if transport is None:
            # No keep-alive: a pinned connection must never serve another host name.
            real = httpx.HTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))
            guarded = GuardedTransport(real, policy, resolver or system_resolve, pin=True)
        else:
            guarded = GuardedTransport(transport, policy, resolver, pin=False)
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            headers={"User-Agent": USER_AGENT},
            transport=guarded,
            trust_env=False,
        )

    def __enter__(self) -> "Fetcher":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def fetch(self, url: str) -> Page:
        """The page at ``url``. Raises FetchFailed, with a reason a person or agent can act on."""
        stop = time.monotonic() + self.timeout
        try:
            with self._client.stream("GET", url, timeout=httpx.Timeout(self.timeout)) as response:
                if response.status_code >= 400:
                    phrase = response.reason_phrase or "error"
                    raise FetchFailed(f"the server answered {response.status_code} {phrase}")
                declared = response.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > self.max_bytes:
                    raise FetchFailed(self._too_large())
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    if time.monotonic() > stop:
                        raise FetchFailed(too_slow(self.timeout))
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise FetchFailed(self._too_large())
                    chunks.append(chunk)
                return Page(
                    url=str(response.url),
                    content_type=response.headers.get("content-type", ""),
                    body=b"".join(chunks),
                    encoding=response.charset_encoding,
                )
        except AddressRefused as error:
            raise FetchFailed(str(error)) from None
        except httpx.TimeoutException:
            raise FetchFailed(too_slow(self.timeout)) from None
        except httpx.TooManyRedirects:
            raise FetchFailed(f"the page redirected more than {MAX_REDIRECTS} times") from None
        except httpx.UnsupportedProtocol:
            raise FetchFailed("the URL isn't an http:// or https:// URL") from None
        except httpx.HTTPError as error:
            raise FetchFailed(f"the page couldn't be fetched ({error})") from None

    def _too_large(self) -> str:
        return f"the page is larger than the {self.max_bytes:,}-byte limit (evidence.max_bytes)"
