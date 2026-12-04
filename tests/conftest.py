"""Fixtures shared by more than one test file."""

import shutil
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from watchbook.cli.records import RECORDED_PAGES
from watchbook.core.register import Register
from watchbook.evidence.recorded import recorded_transport
from watchbook.schema import load_project, read_yaml
from watchbook.schema import loader as schema_loader
from watchbook.store import open_store

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
FIXTURES = EXAMPLE / "fixtures"


@pytest.fixture(
    params=schema_loader._LOADERS,  # pyright: ignore[reportPrivateUsage]
    ids=lambda loader: loader.__name__.strip("_").removesuffix("Loader").lower(),
)
def each_parser(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run a test once on libyaml's parser (when installed) and once on pure Python."""
    monkeypatch.setattr(schema_loader, "_Loader", request.param)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that opens a network connection: tests use recorded pages."""
    real_connect = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            raise RuntimeError(f"a test tried to reach the network: {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture(autouse=True)
def forget_test_modules(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Drop modules a test imported from a temporary folder, such as a project's plug-in.

    Python keeps one module per name for the whole run, so without this a module
    one test wrote would stand in for another test's module of the same name.
    """
    yield
    base = tmp_path_factory.getbasetemp()
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if file and Path(file).is_relative_to(base):
            del sys.modules[name]


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the recorded pages to every command run during the test, through its register."""
    monkeypatch.setenv(RECORDED_PAGES, str(FIXTURES / "manifest.json"))


def example_records() -> list[tuple[str, str, dict[str, Any]]]:
    """The example register's records, as the seed import gives them to the store."""
    items: list[tuple[str, str, dict[str, Any]]] = []
    for table in ("licences", "frameworks", "releases"):
        for row in read_yaml(EXAMPLE / "records" / f"{table}.yaml").data:
            rid = row.pop("id")
            items.append((table, rid, row))
    return items


def copy_example(folder: Path) -> Path:
    """A copy of the example project in ``folder``, with no store yet."""
    shutil.copytree(
        EXAMPLE, folder, ignore=shutil.ignore_patterns("data", "fixtures", "*.xlsx", "__pycache__")
    )
    return folder


@pytest.fixture
def register(tmp_path: Path) -> Iterator[Register]:
    """The example register, seeded, with the quote check served from the recorded pages."""
    project = load_project(copy_example(tmp_path / "frameworks"))
    store = open_store(project, create=True)
    store.seed_records(example_records(), actor="preethi")
    yield Register(project, store, transport=recorded_transport(FIXTURES / "manifest.json"))
    store.close()
