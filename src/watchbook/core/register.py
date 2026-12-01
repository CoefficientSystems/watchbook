"""A Register: a loaded project and its open store, the handle every core service takes."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

from watchbook.evidence import Fetcher, NetworkPolicy, QuoteChecker
from watchbook.schema import Project, Schema
from watchbook.store import Store


@dataclass
class Register:
    """A project and its store. ``transport`` replaces the network for the quote check (tests)."""

    project: Project
    store: Store
    transport: httpx.BaseTransport | None = None

    @property
    def schema(self) -> Schema:
        return self.project.schema

    @contextmanager
    def quote_checker(self) -> Iterator[QuoteChecker]:
        """A quote checker using the project's evidence settings, for one batch of proposals."""
        config = self.project.config.evidence
        with Fetcher(
            timeout=config.timeout_seconds,
            max_bytes=config.max_bytes,
            transport=self.transport,
            policy=NetworkPolicy.from_config(config.allow_hosts),
        ) as fetcher:
            yield QuoteChecker(self.store, fetcher, batch_seconds=config.batch_seconds)
