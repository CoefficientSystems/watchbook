"""Opening a project's store from the ``store`` URL in its ``watchbook.yaml``."""

import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from watchbook.schema import Project, load_project
from watchbook.store import Store, StoreError, StoreFormatError, StoreNotFound, open_store

EXAMPLE = Path(__file__).parents[2] / "examples" / "frameworks"

type MakeProject = Callable[[str | None], Project]


@pytest.fixture
def make_project(tmp_path: Path) -> MakeProject:
    """A copy of the example project in tmp_path/project, with the given store line."""

    def make(store: str | None) -> Project:
        root = tmp_path / "project"
        shutil.copytree(EXAMPLE / "schema", root / "schema", dirs_exist_ok=True)
        lines = ["watchbook: 1", "name: frameworks", "schema:", "  - schema/*.yaml"]
        if store is not None:
            lines.append(f"store: {store}")
        (root / "watchbook.yaml").write_text("\n".join(lines) + "\n")
        return load_project(root)

    return make


def test_default_store_is_created_beside_the_config(make_project: MakeProject) -> None:
    project = make_project(None)

    store = open_store(project, create=True)
    store.create_record("frameworks", "F001", {"name": "Django"}, actor="test")
    store.close()

    assert (project.root / "data" / "watchbook.db").is_file()
    reopened = open_store(project)
    assert reopened.get("F001") is not None
    reopened.close()


def test_missing_store_is_not_created_without_asking(make_project: MakeProject) -> None:
    project = make_project(None)

    with pytest.raises(StoreNotFound, match=r"no Watchbook store at .*watchbook.db"):
        open_store(project)

    assert not (project.root / "data").exists()


def test_empty_database_is_not_a_store_without_asking(make_project: MakeProject) -> None:
    project = make_project("sqlite:///empty.db")
    (project.root / "empty.db").touch()

    with pytest.raises(StoreNotFound, match="empty"):
        open_store(project)

    open_store(project, create=True).close()
    open_store(project).close()


def test_relative_path_ignores_the_working_folder(
    make_project: MakeProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project("sqlite:///stores/2026/register.db")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    relative_root = project.root.relative_to(elsewhere, walk_up=True)
    assert str(relative_root) == "../project"

    open_store(load_project(relative_root), create=True).close()

    assert (project.root / "stores" / "2026" / "register.db").is_file()
    assert list(elsewhere.iterdir()) == []


def test_absolute_path_is_kept(make_project: MakeProject, tmp_path: Path) -> None:
    target = tmp_path / "shared" / "register.db"

    open_store(make_project(f"sqlite:///{target}"), create=True).close()

    assert target.is_file()


def test_in_memory_store_writes_no_file(make_project: MakeProject) -> None:
    project = make_project("sqlite://")

    store = open_store(project)
    store.create_record("frameworks", "F001", {"name": "Django"}, actor="test")
    store.close()

    assert not (project.root / "data").exists()


def test_url_options_are_kept(make_project: MakeProject) -> None:
    project = make_project("sqlite:///w.db?timeout=10")

    open_store(project, create=True).close()

    assert project.store_url == f"sqlite:///{project.root / 'w.db'}?timeout=10"
    assert (project.root / "w.db").is_file()


def test_parent_folders_in_a_relative_path_are_resolved(
    make_project: MakeProject, tmp_path: Path
) -> None:
    open_store(make_project("sqlite:///../shared/register.db"), create=True).close()

    assert (tmp_path / "shared" / "register.db").is_file()


def test_a_folder_that_cant_be_created_is_a_store_error(
    make_project: MakeProject, tmp_path: Path
) -> None:
    (tmp_path / "taken").write_text("a file, not a folder")
    project = make_project(f"sqlite:///{tmp_path / 'taken' / 'register.db'}")

    with pytest.raises(StoreError, match="can't create the folder"):
        open_store(project, create=True)


def test_other_databases_are_refused_without_showing_the_password(
    make_project: MakeProject,
) -> None:
    project = make_project("postgresql://reviewer:hunter2@localhost/watchbook")

    with pytest.raises(StoreError, match=r"watchbook.yaml: .*only sqlite:// stores") as error:
        open_store(project, create=True)
    assert "hunter2" not in str(error.value)
    assert not (project.root / "data").exists()


@pytest.mark.parametrize(
    "url",
    [
        "data/watchbook.db",
        "postgresql://localhost:port/watchbook",
        "postgresql://reviewer:hunter2@localhost:port/watchbook",
        "postgresql://reviewer:hun/ter2@localhost:port/watchbook",
    ],
    ids=["no scheme", "bad port", "bad port with a password", "password with a slash"],
)
def test_invalid_url_is_refused(make_project: MakeProject, url: str) -> None:
    with pytest.raises(
        StoreError, match=r"watchbook.yaml: .*isn't a valid SQLAlchemy URL"
    ) as error:
        open_store(make_project(url), create=True)
    assert "hunter2" not in str(error.value)
    assert "ter2" not in str(error.value)


# Files that aren't usable stores give the store's own errors, not SQLAlchemy's.


def damage(make_project: MakeProject, how: str) -> Project:
    """A store with enough records to span many pages, then damaged on disk.

    "scrambled" damages only the later pages, so the store still opens and the
    damage shows when records are read. "truncated" and "scrambled everywhere"
    damage the file so badly that opening it fails.
    """
    project = make_project("sqlite:///register.db")
    store = open_store(project, create=True)
    store.seed_records(
        [
            ("frameworks", f"F{n:04}", {"name": f"Framework {n}", "summary": "x" * 200})
            for n in range(2000)
        ],
        actor="test",
    )
    store.close()
    database = project.root / "register.db"
    for name in ("register.db-wal", "register.db-shm"):
        (project.root / name).unlink(missing_ok=True)
    data = bytearray(database.read_bytes())
    if how == "truncated":
        data = data[: len(data) // 3]
    else:  # scramble the start of many pages, after the header page
        first = 4096 if how == "scrambled everywhere" else len(data) // 2 // 4096 * 4096
        for offset in range(first, len(data), 4096):
            data[offset : offset + 64] = bytes(range(64))
    database.write_bytes(bytes(data))
    return project


def assert_damaged(error: pytest.ExceptionInfo[StoreError]) -> None:
    assert type(error.value) is StoreError
    assert "damaged" in str(error.value)


@pytest.mark.parametrize("how", ["truncated", "scrambled everywhere"])
def test_opening_a_badly_damaged_database_is_a_store_error(
    make_project: MakeProject, how: str
) -> None:
    project = damage(make_project, how)

    with pytest.raises(StoreError) as error:
        open_store(project)
    assert_damaged(error)


READS: dict[str, Callable[[Store], object]] = {
    "list": lambda store: store.list_records("frameworks"),
    "search": lambda store: store.search("framework"),
}


@pytest.mark.parametrize("read", READS)
def test_reading_a_damaged_database_is_a_store_error(make_project: MakeProject, read: str) -> None:
    store = open_store(damage(make_project, "scrambled"))
    try:
        with pytest.raises(StoreError) as error:
            READS[read](store)
        assert_damaged(error)
    finally:
        store.close()


@pytest.mark.parametrize("read", READS)
def test_a_damaged_database_is_a_store_error_inside_a_transaction(
    make_project: MakeProject, read: str
) -> None:
    """Inside a transaction or a savepoint, a read raises the store's error, not SQLAlchemy's.

    So a caller can catch it there. Each error is caught where it is raised:
    one that escaped would be turned into a store error as the transaction
    ends, and the test would pass without checking anything.
    """
    store = open_store(damage(make_project, "scrambled"))
    raised: list[Exception | None] = []

    def attempt() -> None:
        try:
            READS[read](store)
        except Exception as error:
            raised.append(error)
        else:
            raised.append(None)

    try:
        with store.transaction():
            attempt()
            with store.transaction():
                attempt()
    except StoreError as error:  # committing a damaged database may fail too
        assert "damaged" in str(error)
    finally:
        store.close()

    assert len(raised) == 2
    for error in raised:
        assert type(error) is StoreError
        assert "damaged" in str(error)


def test_a_file_that_isnt_a_database_is_refused(make_project: MakeProject) -> None:
    project = make_project("sqlite:///notes.db")
    (project.root / "notes.db").write_text("not a database " * 100)

    with pytest.raises(StoreFormatError, match="isn't a SQLite database"):
        open_store(project)


def test_a_folder_in_place_of_the_file_is_refused(make_project: MakeProject) -> None:
    project = make_project("sqlite:///register.db")
    (project.root / "register.db").mkdir()

    with pytest.raises(StoreError, match="can't open the store at"):
        open_store(project)


POSIX_PERMISSIONS = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions that apply to the user running the tests",
)


def make_read_only_store(make_project: MakeProject) -> Project:
    project = make_project("sqlite:///register.db")
    store = open_store(project, create=True)
    store.create_record("frameworks", "F001", {"name": "Django"}, actor="test")
    store.close()
    for name in ("register.db-wal", "register.db-shm"):
        (project.root / name).unlink(missing_ok=True)
    (project.root / "register.db").chmod(0o444)
    return project


@POSIX_PERMISSIONS
def test_a_read_only_file_reads_but_refuses_writes(make_project: MakeProject) -> None:
    project = make_read_only_store(make_project)
    try:
        store = open_store(project)
        assert store.get("F001") is not None
        with pytest.raises(StoreError, match="read-only"):
            store.create_record("frameworks", "F002", {"name": "Flask"}, actor="test")
        assert store.get("F002") is None
        store.close()
    finally:
        (project.root / "register.db").chmod(0o644)


@POSIX_PERMISSIONS
def test_a_read_only_folder_is_a_store_error(make_project: MakeProject) -> None:
    """SQLite can't make its WAL files beside the database, so the store can't open."""
    project = make_read_only_store(make_project)
    project.root.chmod(0o555)
    try:
        with pytest.raises(StoreError, match="read-only") as error:
            open_store(project)
        assert type(error.value) is StoreError
    finally:
        project.root.chmod(0o755)
        (project.root / "register.db").chmod(0o644)
