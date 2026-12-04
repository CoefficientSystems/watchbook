"""``watchbook init``: write a project's config, schema, ``.mcp.json`` and skills; make its store.

Like ``uv init`` with ``pyproject.toml``, it refuses a folder that already has a
``watchbook.yaml`` and never overwrites a file. If a step fails, it removes
everything it made, so it can simply be run again.
"""

import json
from contextlib import ExitStack, suppress
from importlib.resources import files
from pathlib import Path

from watchbook.io.xlsx_draft import draft_schema
from watchbook.io.xlsx_import import read_workbook
from watchbook.schema import Project, load_project
from watchbook.schema.loader import CONFIG_FILE, ProjectNotFoundError
from watchbook.store import open_store
from watchbook.store.sql import parse_store_url

SCHEMA_FILE = Path("schema", "register.yaml")
MCP_FILE = Path(".mcp.json")
# Where agents such as Claude Code look for a project's skills (ADR 7).
SKILLS_DIR = Path(".claude", "skills")

# The entry that starts `watchbook mcp` from the project folder, for agents that read .mcp.json.
MCP_CONFIG = {"mcpServers": {"watchbook": {"command": "watchbook", "args": ["mcp"]}}}


class ProjectExistsError(Exception):
    """The folder already has a ``watchbook.yaml``."""


def init_project(
    folder: Path, name: str, from_xlsx: Path | None = None
) -> tuple[Project, list[Path]]:
    """Write a project named ``name`` into ``folder``, made if missing, and create its store.

    The schema is a placeholder, or with ``from_xlsx`` a draft read from that
    workbook. Returns the project and the files made. A ``schema/register.yaml``
    already there is kept, unless ``from_xlsx`` is given, which refuses it; an
    ``.mcp.json`` or a skill's ``SKILL.md`` already there is kept. Raises
    ProjectExistsError, ImportFailed or ImportInvalid for the workbook, OSError
    if a file can't be written, SchemaError if the schema is invalid, and
    StoreError.
    """
    config, schema = folder / CONFIG_FILE, folder / SCHEMA_FILE
    if config.exists(follow_symlinks=False):
        raise ProjectExistsError(f"{config} already exists: the project is already initialised")
    if from_xlsx is not None and schema.exists(follow_symlinks=False):
        raise ProjectExistsError(f"{schema} already exists: remove it to draft one from a workbook")

    schema_text = _template(SCHEMA_FILE.name) if from_xlsx is None else draft_schema(from_xlsx)

    with ExitStack() as undo:
        made = [_write(config, _template(CONFIG_FILE).replace("$name", json.dumps(name)), undo)]
        if not schema.exists(follow_symlinks=False):
            made.append(_write(schema, schema_text, undo))
        if not (folder / MCP_FILE).exists(follow_symlinks=False):
            made.append(_write(folder / MCP_FILE, json.dumps(MCP_CONFIG, indent=2) + "\n", undo))
        made += _copy_skills(folder, undo)[0]
        project = load_project(folder)
        if from_xlsx is not None:
            read_workbook(project, from_xlsx)
        store = Path(str(parse_store_url(project.store_url).database))
        if not store.exists():
            _mkdir(store.parent, undo)
            for suffix in ("", "-wal", "-shm"):
                undo.callback(Path(f"{store}{suffix}").unlink, missing_ok=True)
            made.append(store)
        open_store(project, create=True).close()
        undo.pop_all()
    return project, made


def install_skills(folder: Path, force: bool = False) -> tuple[list[Path], list[Path]]:
    """Copy the bundled skills into the project in ``folder``: what was written, and what kept.

    A ``SKILL.md`` already there that differs from this version's is kept, so
    a person's edits survive, unless ``force``. Raises ProjectNotFoundError
    and OSError.
    """
    if not (folder / CONFIG_FILE).exists(follow_symlinks=False):
        raise ProjectNotFoundError(f"no {CONFIG_FILE} in {folder}")
    with ExitStack() as undo:
        written, kept = _copy_skills(folder, undo, force)
        undo.pop_all()
    return written, kept


def _copy_skills(
    folder: Path, undo: ExitStack, force: bool = False
) -> tuple[list[Path], list[Path]]:
    written: list[Path] = []
    kept: list[Path] = []
    for skill in sorted(files("watchbook.skills").iterdir(), key=lambda s: s.name):
        if not (skill / "SKILL.md").is_file():
            continue
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        target = folder / SKILLS_DIR / skill.name / "SKILL.md"
        if not target.exists(follow_symlinks=False):
            written.append(_write(target, text, undo))
        elif target.is_symlink() or target.read_text(encoding="utf-8") != text:
            if force and not target.is_symlink():
                target.write_text(text, encoding="utf-8")
                written.append(target)
            else:
                kept.append(target)
    return written, kept


def _template(name: str) -> str:
    return (files(__name__) / "templates" / name).read_text(encoding="utf-8")


def _write(path: Path, text: str, undo: ExitStack) -> Path:
    _mkdir(path.parent, undo)
    with path.open("x", encoding="utf-8") as file:
        undo.callback(path.unlink)
        file.write(text)
    return path


def _mkdir(folder: Path, undo: ExitStack) -> None:
    for missing in reversed([p for p in (folder, *folder.parents) if not p.exists()]):
        missing.mkdir()
        undo.callback(_rmdir, missing)


def _rmdir(folder: Path) -> None:
    with suppress(OSError):  # not empty: something else is in it now
        folder.rmdir()
