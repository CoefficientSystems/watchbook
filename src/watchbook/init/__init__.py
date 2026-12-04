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
from watchbook.schema.loader import CONFIG_FILE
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
        for skill in sorted(files("watchbook.skills").iterdir(), key=lambda s: s.name):
            target = folder / SKILLS_DIR / skill.name / "SKILL.md"
            if (skill / "SKILL.md").is_file() and not target.exists(follow_symlinks=False):
                made.append(_write(target, (skill / "SKILL.md").read_text(encoding="utf-8"), undo))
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
