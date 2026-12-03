"""The store as code that must only read it sees it: exporters (ADR 14).

Only ``apply_change`` writes records (ADR 5), so project code the engine runs
gets the store through ``ReadOnlyStore``, which offers only the methods of
``StoreReader``. A write is then an AttributeError at once, for every author,
not only those who run a type checker. It guards against accidents, not
attackers: code that means to can still reach the store behind it.
"""

from collections.abc import Mapping
from typing import Protocol

from watchbook.store.interface import JSON, Record, Store, StoreState


class StoreReader(Protocol):
    """The read methods of ``Store``, with the same meaning (see store/interface.py)."""

    def get(self, rid: str) -> Record | None: ...

    def list_records(
        self,
        table: str,
        *,
        where: Mapping[str, JSON] | None = None,
        include_retired: bool = False,
    ) -> list[Record]: ...

    def search(
        self, text: str, *, table: str | None = None, include_retired: bool = False
    ) -> list[Record]: ...

    def dump(self) -> StoreState: ...


class ReadOnlyStore:
    """``store`` with only the methods of ``StoreReader``. A test keeps the two in step."""

    __slots__ = ("_store",)

    def __init__(self, store: Store) -> None:
        self._store = store

    def get(self, rid: str) -> Record | None:
        return self._store.get(rid)

    def list_records(
        self,
        table: str,
        *,
        where: Mapping[str, JSON] | None = None,
        include_retired: bool = False,
    ) -> list[Record]:
        return self._store.list_records(table, where=where, include_retired=include_retired)

    def search(
        self, text: str, *, table: str | None = None, include_retired: bool = False
    ) -> list[Record]:
        return self._store.search(text, table=table, include_retired=include_retired)

    def dump(self) -> StoreState:
        return self._store.dump()
