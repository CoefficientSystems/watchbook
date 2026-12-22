"""Asking a source: one client, one reading of its answer, and one way to hold a credential.

Every adapter asks its source through ``get``, which gives only a 200 answer,
read in full up to ``MAX_BYTES``. Anything else ends the search with
``SearchFailed``, the same way for every source:

- a source that can't be reached, or an answer larger than ``MAX_BYTES``;
- 401 or 403: the source refused the credential, or the request without one;
- a source limiting requests (a 429, or a 403 with no requests left or a
  ``Retry-After``, as GitHub gives): ``get`` waits the time the source names, if that is within
  ``max_wait`` seconds, and asks again, up to ``ATTEMPTS`` tries; otherwise the
  search fails saying when to try again, with the source's ``reason`` if it
  gives one. A run that stops this way resumes on its next search: ``since``
  and the inbox's URL check keep it from adding anything twice;
- a status the adapter names in ``query_errors``: the source refused the query,
  with its own message;
- any other status.

No message carries a header's value, so a credential can't reach one; and a
credential is a ``Secret``, checked as it is made and never shown.

Every request goes through ADR 12's guard (ADR 18), so no address a query
names, or a host resolves to, reaches the machine's or the network's internal
services.
"""

import json
import re
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from watchbook.evidence import USER_AGENT
from watchbook.evidence.fetch import MAX_REDIRECTS
from watchbook.evidence.guard import AddressRefused, GuardedTransport, NetworkPolicy, system_resolve
from watchbook.sources.adapters import SearchFailed

TIMEOUT = 60
MAX_BYTES = 20_000_000  # far more than any page of results; a cap on a runaway answer
ATTEMPTS = 3  # tries of one request, waits included
_SAID = 64_000  # of an answer that isn't a 200, as much as is read for its reason or message
_REASON = re.compile(r"^[A-Za-z0-9_ .:-]{1,80}$")

# Replaced in tests, so no test waits for real.
_sleep = time.sleep
_now = time.time


class Secret:
    """A token or key, checked as it is made and kept out of ``repr`` and ``str``.

    Surrounding whitespace is stripped. Anything but printable ASCII with no
    spaces is refused, as no source issues such a credential and an HTTP library
    would otherwise refuse the header with its value in the error.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str, *, what: str) -> None:
        value = value.strip()
        if not value:
            raise ValueError(f"the {what} is empty")
        if not all(" " < character < "\x7f" for character in value):
            raise ValueError(f"the {what} must be printable ASCII with no spaces (not shown here)")
        self._value = value

    def reveal(self) -> str:
        """The value, for the header that sends it."""
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__


def secret(value: str | None, *, what: str) -> Secret | None:
    """``value`` as a Secret, or None when it is None or blank: no credential given."""
    if value is None or not value.strip():
        return None
    return Secret(value, what=what)


def pause(seconds: float) -> None:
    """Wait between one request and the next, for a source that limits a burst of them."""
    if seconds > 0:
        _sleep(seconds)


def open_client(
    transport: httpx.BaseTransport | None,
    headers: Mapping[str, str] | None = None,
    *,
    auth: httpx.Auth | None = None,
) -> httpx.Client:
    """A client for one search, naming Watchbook as the user agent (ADR 18).

    Every request is checked by the guard. With no ``transport``, the client
    connects to the address the guard checked; a test's transport is wrapped
    without pinning, so the checks run without DNS. Proxy settings in the
    environment are ignored, since through a proxy the guard can't see where a
    request goes.

    A client with no credential (no ``auth`` and no Authorization header)
    follows up to ``MAX_REDIRECTS`` redirects, each hop checked, so a feed that
    moved is still read. One with a credential doesn't, since following a
    redirect could send the credential where no one chose.
    """
    policy = NetworkPolicy()  # no allowlist for adapters yet
    if transport is None:
        # No keep-alive: a pinned connection must never serve another host name.
        real = httpx.HTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))
        guarded = GuardedTransport(real, policy, system_resolve, pin=True)
    else:
        guarded = GuardedTransport(transport, policy, None, pin=False)
    credential = auth is not None or any(k.lower() == "authorization" for k in headers or {})
    return httpx.Client(
        transport=guarded,
        timeout=TIMEOUT,
        follow_redirects=not credential,
        max_redirects=MAX_REDIRECTS,
        trust_env=False,
        auth=auth,
        headers={"user-agent": USER_AGENT, **(headers or {})},
    )


@dataclass(frozen=True)
class Answer:
    """A source's 200 answer, read in full."""

    content: bytes
    headers: httpx.Headers

    def json(self) -> Any:
        """The answer as JSON. Raises ValueError if it isn't."""
        return json.loads(self.content)


def get(
    client: httpx.Client,
    url: str,
    *,
    source: str,
    params: Mapping[str, str] | None = None,
    max_wait: float = 60,
    hint: str = "",
    credential: str = "the request",
    query_errors: Collection[int] = (),
) -> Answer:
    """``url``'s answer, after waiting out the source's rate limit if it is short enough.

    ``source`` names the source in messages; ``credential`` says what a 401 or 403
    refused (``"the token"``, say); ``hint`` ends the message of a limit that
    isn't waited out (how to get a higher one, say). Raises SearchFailed for
    anything but a 200 answer, as the module says.
    """
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with client.stream("GET", url, params=params) as response:
                status = response.status_code
                if status == 200:
                    return Answer(_read(response, source, MAX_BYTES), response.headers)
                said = _read(response, source, _SAID, cut=True)
                limited = _limited(response)
                wait = _wait(response.headers) if limited else None
        except httpx.HTTPError as error:
            raise SearchFailed(f"{source} couldn't be reached: {_why(error)}") from None
        if not limited:
            raise SearchFailed(_refusal(source, status, said, credential, query_errors))
        if wait is None or wait > max_wait or attempt == ATTEMPTS:
            when = f"try again in {round(wait)} seconds" if wait is not None else "try again later"
            raise SearchFailed(
                f"{source} is limiting requests ({status}{_reason(said)}); {when}{hint}"
            )
        _sleep(wait)
    raise AssertionError("unreachable")  # the last attempt returns or raises


def _read(response: httpx.Response, source: str, most: int, *, cut: bool = False) -> bytes:
    """The answer's body, refused past ``most`` bytes, or with ``cut``, cut there."""
    declared = response.headers.get("content-length", "")
    if not cut and declared.isdigit() and int(declared) > most:
        raise SearchFailed(f"{source}'s answer is larger than the {most:,}-byte limit")
    body = bytearray()
    for chunk in response.iter_bytes():
        body += chunk
        if len(body) > most:
            if cut:
                return bytes(body[:most])
            raise SearchFailed(f"{source}'s answer is larger than the {most:,}-byte limit")
    return bytes(body)


def _why(error: httpx.HTTPError) -> str:
    """What went wrong, in words of Watchbook's own: an error's text can quote a header."""
    if isinstance(error, AddressRefused):
        return f"its address {error.where} is {error.why}, which Watchbook doesn't fetch"
    if isinstance(error, httpx.TooManyRedirects):
        return f"it redirected more than {MAX_REDIRECTS} times"
    if isinstance(error, httpx.TimeoutException):
        return "it didn't answer in time"
    if isinstance(error, httpx.ConnectError):
        return "no connection could be made"
    return f"the request failed ({type(error).__name__})"


def _refusal(
    source: str, status: int, said: bytes, credential: str, query_errors: Collection[int]
) -> str:
    if status in (401, 403):
        return f"{source} refused {credential} ({status})"
    if status in query_errors:
        message = _field(said, "message")
        return f"{source} refused the query ({status})" + (f": {message}" if message else "")
    return f"{source} answered {status}"


def _limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    # GitHub answers 403, with no requests left, when its limit is spent; and with
    # Retry-After, often with requests left, when its secondary limit is reached.
    return response.status_code == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers
    )


def _reason(said: bytes) -> str:
    """The source's short reason for limiting, as OpenAlex gives (daily_budget), if any."""
    reason = _field(said, "reason")
    return f", {reason}" if _REASON.match(reason) else ""


def _field(said: bytes, name: str) -> str:
    """A text field of a JSON answer, on one line and cut short, or "" if there isn't one."""
    try:
        value = json.loads(said).get(name)
    except (ValueError, AttributeError):
        return ""
    return " ".join(value.split())[:200] if isinstance(value, str) else ""


def _wait(headers: httpx.Headers) -> float | None:
    """Seconds until the source will answer again, as it says, or None if it doesn't."""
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
