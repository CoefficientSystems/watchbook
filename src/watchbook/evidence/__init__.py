"""Evidence: fetching a cited page, extracting its text and checking a quote against it (ADR 6)."""

from watchbook.evidence.check import (
    NOT_REQUIRED,
    QuoteCheck,
    QuoteChecker,
    QuoteResult,
    normalise_url,
    quote_problem,
    text_hash,
    url_problem,
)
from watchbook.evidence.extract import Unreadable, extract
from watchbook.evidence.fetch import USER_AGENT, Fetcher, FetchFailed, Page
from watchbook.evidence.guard import NetworkPolicy
from watchbook.evidence.match import MIN_QUOTE_LENGTH, Match, find_quote, normalise

__all__ = [
    "MIN_QUOTE_LENGTH",
    "NOT_REQUIRED",
    "USER_AGENT",
    "FetchFailed",
    "Fetcher",
    "Match",
    "NetworkPolicy",
    "Page",
    "QuoteCheck",
    "QuoteChecker",
    "QuoteResult",
    "Unreadable",
    "extract",
    "find_quote",
    "normalise",
    "normalise_url",
    "quote_problem",
    "text_hash",
    "url_problem",
]
