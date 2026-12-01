"""The quote check: fetch the cited page and confirm the quote is on it (ADR 6, ADR 11).

The result is a JSON object kept on the proposal, and on the claim once the
proposal is accepted (docs/cli.md describes it):

    {"result": "verified", "checked_at": "2026-11-17T10:05:40Z", "exact": true,
     "text_hash": "sha256:9f2c...", "matched_passage": "The MIT License (MIT)"}

``result`` is ``verified``, ``not_found``, ``fetch_failed`` or ``pending`` (the
page wasn't fetched within the batch limit); a field that isn't checkable and
has no evidence gets ``not_required``. ``exact`` is false when the quote
matched only with case and punctuation ignored. Results other than
``verified`` carry a ``reason`` for the agent. The page text is stored once per
hash, so a reviewer can read the quote in context.

A batch's pages are fetched in parallel on daemon threads (``prefetch``), so a
page that never answers can't keep the process alive. The threads only fetch
and extract; everything that touches the store or the checker's state runs on
the calling thread.
"""

import hashlib
import queue
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlsplit, urlunsplit

from watchbook.evidence.extract import Unreadable, extract, kind_of
from watchbook.evidence.fetch import Fetcher, FetchFailed, too_slow
from watchbook.evidence.match import MIN_QUOTE_LENGTH, find_quote, normalise, tidy
from watchbook.store import Store

QuoteResult = Literal["verified", "not_found", "fetch_failed", "pending", "not_required"]


class QuoteCheck(TypedDict):
    """A quote-check result, as kept on a proposal and a claim (docs/cli.md)."""

    result: QuoteResult
    checked_at: NotRequired[str]
    text_hash: NotRequired[str | None]
    matched_passage: NotRequired[str | None]
    exact: NotRequired[bool]  # verified only
    reason: NotRequired[str]  # not_found, fetch_failed and pending
    fields: NotRequired[dict[str, "QuoteCheck"]]  # a create's result per field
    edited: NotRequired[bool]  # on a claim whose value a person edited
    restored_from_claim: NotRequired[int]  # on an undo, copied from the claim it restores


NOT_REQUIRED: QuoteCheck = {"result": "not_required"}

MAX_PARALLEL = 8
"""Pages fetched at once in one batch."""

# A page with less visible text than this, and scripts, was probably built by JavaScript.
_LITTLE_TEXT = 1000
JAVASCRIPT_HINT = (
    "the page has little text in its HTML and may be built by JavaScript, which Watchbook "
    "doesn't run; cite a page whose text is in the HTML, such as a project's own site, its "
    "documentation or a raw file"
)


def normalise_url(url: str) -> str:
    """A URL as sources are stored: scheme and host in lower case, no default port, no fragment."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if ":" in host:  # an IPv6 literal, which keeps its brackets
        host = f"[{host}]"
    if parts.port is not None and (scheme, parts.port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{parts.port}"
    return urlunsplit((scheme, host, parts.path or "/", parts.query, ""))


def url_problem(url: object) -> str | None:
    """What is wrong with an evidence URL, or None if it can be fetched."""
    if not isinstance(url, str) or not url.strip():
        return "the evidence needs a url"
    try:
        parts = urlsplit(url.strip())
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return f"{url!r} isn't a valid URL"
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return f"{url!r} isn't an http:// or https:// URL"
    return None


def quote_problem(quote: object) -> str | None:
    """What is wrong with a quote on its own, or None."""
    if not isinstance(quote, str) or not quote.strip():
        return "the evidence needs a quote, copied word for word from the page"
    if len(normalise(quote)) < MIN_QUOTE_LENGTH:
        return (
            f"the quote {quote!r} is shorter than {MIN_QUOTE_LENGTH} characters, so it could "
            "match by chance; quote the whole sentence or phrase"
        )
    return None


def text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class _Read:
    """What fetching one URL gave: its stored text and hash, or why it failed or is pending."""

    def __init__(
        self,
        text: str | None = None,
        digest: str | None = None,
        failure: str | None = None,
        hint: str | None = None,
        pending: str | None = None,
    ) -> None:
        self.text = text
        self.digest = digest
        self.failure = failure
        self.hint = hint
        self.pending = pending


def _pending_reason(seconds: float) -> str:
    return (
        f"the page wasn't fetched within the batch limit of {seconds:g} seconds "
        "(evidence.batch_seconds); run `watchbook evidence recheck` to finish the check"
    )


class QuoteChecker:
    """Checks quotes against the pages they cite, fetching each URL once.

    One checker serves one batch of proposals, so a JSONL file citing the same
    page fifty times fetches it once. ``prefetch`` fetches a batch's pages in
    parallel within ``batch_seconds``; a page not fetched by then gives
    ``pending``. Page text is kept in memory until ``store_texts`` writes it,
    which the caller does in the same transaction as the proposals that cite
    it, so a batch that fails leaves no text behind.
    """

    def __init__(
        self,
        store: Store,
        fetcher: Fetcher,
        *,
        clock: Callable[[], str] = _now,
        batch_seconds: float | None = None,
        parallel: int = MAX_PARALLEL,
    ) -> None:
        self._store = store
        self._fetcher = fetcher
        self._clock = clock
        self._batch_seconds = batch_seconds
        self._parallel = parallel
        self._reads: dict[str, _Read] = {}
        self._texts: dict[str, str] = {}

    def store_texts(self) -> None:
        """Write every page text read so far to the store. Safe to repeat: one row per hash."""
        for digest, text in self._texts.items():
            self._store.add_page_text(digest, text)

    def prefetch(self, urls: Iterable[str]) -> None:
        """Fetch these pages in parallel, each once, within the batch limit."""
        wanted: list[str] = []
        for url in urls:
            normalised = normalise_url(url)
            if normalised not in self._reads and normalised not in wanted:
                wanted.append(normalised)
        if not wanted:
            return
        deadline = None
        if self._batch_seconds is not None:
            deadline = time.monotonic() + self._batch_seconds
        done = _run_parallel(wanted, self._fetch, self._parallel, deadline, self._fetcher.timeout)
        for url in wanted:
            read = done.get(url)
            if read is None:
                assert self._batch_seconds is not None
                read = _Read(pending=_pending_reason(self._batch_seconds))
            self._remember(url, read)

    def check(self, url: str, quote: str) -> QuoteCheck:
        """The quote-check result for ``quote`` on the page at ``url``."""
        read = self._read(normalise_url(url))
        checked_at = self._clock()
        if read.pending is not None:
            return {"result": "pending", "checked_at": checked_at, "reason": read.pending}
        if read.failure is not None:
            return {"result": "fetch_failed", "checked_at": checked_at, "reason": read.failure}
        assert read.text is not None
        found = find_quote(quote, read.text)
        if found is None:
            return {
                "result": "not_found",
                "checked_at": checked_at,
                "text_hash": read.digest,
                "matched_passage": None,
                "reason": read.hint or "the quote isn't on the page, word for word",
            }
        return {
            "result": "verified",
            "checked_at": checked_at,
            "text_hash": read.digest,
            "matched_passage": found.passage,
            "exact": found.exact,
        }

    def _read(self, url: str) -> _Read:
        if url not in self._reads:
            self._remember(url, self._fetch(url))
        return self._reads[url]

    def _remember(self, url: str, read: _Read) -> None:
        self._reads[url] = read
        if read.text is not None and read.digest is not None:
            self._texts[read.digest] = read.text

    def _fetch(self, url: str) -> _Read:
        """Fetch and extract one page. Touches neither the store nor the checker's state."""
        try:
            page = self._fetcher.fetch(url)
            text = tidy(extract(page.body, page.content_type, page.url, page.encoding))
        except (FetchFailed, Unreadable) as error:
            return _Read(failure=str(error))
        hint = None
        if (
            kind_of(page.content_type, page.url) == "html"
            and len(text) < _LITTLE_TEXT
            and b"<script" in page.body.lower()
        ):
            hint = JAVASCRIPT_HINT
        return _Read(text=text, digest=text_hash(text), hint=hint)


def _run_parallel(
    urls: list[str],
    work: Callable[[str], _Read],
    limit: int,
    deadline: float | None,
    each_seconds: float,
) -> dict[str, _Read]:
    """``work`` for each URL on up to ``limit`` daemon threads, within the time limits.

    A URL whose work runs longer than ``each_seconds`` fails as too slow; one
    not finished by ``deadline`` is left out of the result. Threads still
    running at the end are abandoned: they are daemon threads, their results
    are ignored, and closing the fetcher ends their reads.
    """
    todo: queue.SimpleQueue[str] = queue.SimpleQueue()
    for url in urls:
        todo.put(url)
    results: dict[str, _Read] = {}
    started: dict[str, float] = {}
    changed = threading.Condition()

    def worker() -> None:
        while True:
            try:
                url = todo.get_nowait()
            except queue.Empty:
                return
            with changed:
                started[url] = time.monotonic()
                changed.notify_all()
            try:
                read = work(url)
            except Exception as error:
                read = _Read(failure=f"the page couldn't be checked ({error})")
            with changed:
                results.setdefault(url, read)
                changed.notify_all()

    for _ in range(min(limit, len(urls))):
        threading.Thread(target=worker, daemon=True, name="watchbook-fetch").start()
    with changed:
        while len(results) < len(urls):
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                break
            for url, at in started.items():
                if url not in results and now >= at + each_seconds:
                    results[url] = _Read(failure=too_slow(each_seconds))
            waits = [at + each_seconds for url, at in started.items() if url not in results]
            if deadline is not None:
                waits.append(deadline)
            if len(results) < len(urls):
                changed.wait(timeout=max(min(waits) - now, 0.001) if waits else None)
        return dict(results)
