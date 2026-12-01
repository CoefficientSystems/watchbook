"""Pending quote checks and loose matches, through proposing and the bulk-accept policy (ADR 11)."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest

from watchbook.core.policy import why_not_eligible
from watchbook.core.proposals import Draft, Evidence, propose, recheck, shown_confidence
from watchbook.core.register import Register
from watchbook.evidence import Fetcher, QuoteChecker

QUOTE = "A modern framework for building fast APIs with Python"
TEXT = f"{QUOTE}, based on standard type hints."


def serve(text: str = TEXT, delay: float = 0) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        time.sleep(delay)
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=text.encode())

    return httpx.MockTransport(answer)


def summary(url: str = "https://pages.example/fastapi", quote: str = QUOTE) -> Draft:
    return Draft(
        kind="set",
        rid="F003",
        field="summary",
        value="A modern framework for building fast APIs.",
        evidence=Evidence(url, quote),
        confidence="high",
    )


def test_a_slow_page_leaves_the_proposal_pending_until_a_recheck(register: Register) -> None:
    with Fetcher(transport=serve(delay=1)) as fetcher:
        checker = QuoteChecker(register.store, fetcher, batch_seconds=0.2)
        proposal = propose(register, summary(), checker=checker)

    assert proposal.status == "pending"
    assert proposal.quote_check["result"] == "pending"
    assert shown_confidence(proposal) == "low"
    assert any("hasn't finished" in reason for reason in why_not_eligible(register, proposal))

    register.transport = serve()
    [rechecked] = recheck(register)

    assert (rechecked.before, rechecked.after) == ("pending", "verified")
    assert why_not_eligible(register, rechecked.proposal) == []


def test_a_create_with_one_pending_field_is_pending_overall(register: Register) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/slow":
            time.sleep(1)
        body = b"Full name ISC License. Short identifier ISC, as listed."
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=body)

    draft = Draft(
        kind="create",
        table="licences",
        fields={"name": "ISC License", "spdx_id": "ISC", "permissive": True},
        evidence_by_field={
            "name": Evidence("https://pages.example/fast", "Full name ISC License"),
            "spdx_id": Evidence("https://pages.example/slow", "Short identifier ISC"),
        },
    )
    with Fetcher(transport=httpx.MockTransport(answer)) as fetcher:
        checker = QuoteChecker(register.store, fetcher, batch_seconds=0.3)
        proposal = propose(register, draft, checker=checker)

    fields = proposal.quote_check["fields"]
    assert (fields["name"]["result"], fields["spdx_id"]["result"]) == ("verified", "pending")
    assert proposal.quote_check["result"] == "pending"


def test_a_recheck_keeps_each_create_field_it_cant_refresh(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = False

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/gone":
            return httpx.Response(500)
        if slow:
            time.sleep(1)
        body = b"Full name ISC License. Short identifier ISC, as listed."
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=body)

    draft = Draft(
        kind="create",
        table="licences",
        fields={"name": "ISC License", "spdx_id": "ISC", "permissive": True},
        evidence_by_field={
            "name": Evidence("https://pages.example/name", "Full name ISC License"),
            "spdx_id": Evidence("https://pages.example/gone", "Short identifier ISC"),
        },
    )
    register.transport = httpx.MockTransport(answer)
    proposal = propose(register, draft)
    assert proposal.quote_check["fields"]["name"]["result"] == "verified"
    assert proposal.quote_check["result"] == "fetch_failed"

    # The verified page now times out and the other still fails: fetch_failed
    # overall, but the name field keeps its verification rather than becoming pending.
    slow = True

    @contextmanager
    def short_limit() -> Iterator[QuoteChecker]:
        with Fetcher(transport=register.transport) as fetcher:
            yield QuoteChecker(register.store, fetcher, batch_seconds=0.3)

    monkeypatch.setattr(register, "quote_checker", short_limit)
    [rechecked] = recheck(register)

    assert rechecked.timed_out
    fields = rechecked.proposal.quote_check["fields"]
    assert (fields["name"]["result"], fields["spdx_id"]["result"]) == ("verified", "fetch_failed")
    assert rechecked.proposal.quote_check["result"] == "fetch_failed"


def test_a_loose_match_is_verified_but_not_bulk_eligible(register: Register) -> None:
    loose = QUOTE.replace("building fast", "building, fast").upper()
    register.transport = serve()

    proposal = propose(register, summary(quote=loose))

    assert proposal.quote_check["result"] == "verified"
    assert proposal.quote_check["exact"] is False
    assert why_not_eligible(register, proposal) == [
        "its quote matched only when case and punctuation are ignored"
    ]


def test_a_recheck_finishes_pending_checks_first_and_keeps_results_it_cant_refresh(
    register: Register, monkeypatch: pytest.MonkeyPatch
) -> None:
    register.transport = serve()
    verified = [propose(register, summary(url=f"https://pages.example/{n}")) for n in range(2)]
    with Fetcher(transport=serve(delay=1)) as fetcher:
        checker = QuoteChecker(register.store, fetcher, batch_seconds=0.1)
        waiting = propose(register, summary(url="https://pages.example/slow"), checker=checker)
    assert waiting.quote_check["result"] == "pending"

    # Each page now takes 0.3 seconds, one at a time, within a 0.5-second limit:
    # only the first page fetched again can finish.
    register.transport = serve(delay=0.3)

    @contextmanager
    def one_at_a_time() -> Iterator[QuoteChecker]:
        with Fetcher(transport=register.transport) as fetcher:
            yield QuoteChecker(register.store, fetcher, batch_seconds=0.5, parallel=1)

    monkeypatch.setattr(register, "quote_checker", one_at_a_time)
    results = {r.proposal.id: r for r in recheck(register)}

    assert (results[waiting.id].before, results[waiting.id].after) == ("pending", "verified")
    for proposal in verified:
        kept = results[proposal.id]
        assert (kept.before, kept.after, kept.timed_out) == ("verified", "verified", True)
        stored = register.store.get_proposal(proposal.id)
        assert stored is not None and stored.quote_check["result"] == "verified"
