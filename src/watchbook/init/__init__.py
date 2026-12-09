"""``watchbook init``: write a project's config, schema, ``.mcp.json`` and skills; make its store.

Like ``uv init`` with ``pyproject.toml``, it refuses a folder that already has a
``watchbook.yaml`` and never overwrites a file. If a step fails, it removes
everything it made, so it can simply be run again.
"""

import json
from contextlib import ExitStack, suppress
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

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
        made += _copy_skills(folder, undo).written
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


class SkillsCopied(NamedTuple):
    """What copying the skills did to each ``SKILL.md``."""

    written: list[Path]  # new copies
    replaced: list[Path]  # copies that differed, overwritten with force
    kept: list[Path]  # copies that differ, kept without force
    linked: list[Path]  # never written, even with force: a symbolic link is on the path


def install_skills(folder: Path, force: bool = False) -> SkillsCopied:
    """Copy the bundled skills into the project in ``folder``.

    A ``SKILL.md`` already there that differs from this version's is kept, so
    a person's edits survive, unless ``force``, which overwrites it, edits
    and all. A skill with a symbolic link anywhere on its path
    below ``folder`` is never written, since it may lead outside the project.
    If a skill can't be written, the others are put back as they were. Raises
    ProjectNotFoundError and OSError.
    """
    if not (folder / CONFIG_FILE).exists(follow_symlinks=False):
        raise ProjectNotFoundError(f"no {CONFIG_FILE} in {folder}")
    with ExitStack() as undo:
        copied = _copy_skills(folder, undo, force)
        undo.pop_all()
    return copied


def _copy_skills(folder: Path, undo: ExitStack, force: bool = False) -> SkillsCopied:
    copied = SkillsCopied([], [], [], [])
    for skill in sorted(files("watchbook.skills").iterdir(), key=lambda s: s.name):
        if not (skill / "SKILL.md").is_file():
            continue
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        target = folder / SKILLS_DIR / skill.name / "SKILL.md"
        if _linked(folder, target):
            copied.linked.append(target)
        elif not target.exists():
            copied.written.append(_write(target, text, undo))
        elif (old := target.read_text(encoding="utf-8")) == text:
            continue
        elif force:
            undo.callback(target.write_text, old, encoding="utf-8")
            target.write_text(text, encoding="utf-8")
            copied.replaced.append(target)
        else:
            copied.kept.append(target)
    return copied


def _template(name: str) -> str:
    return (files(__name__) / "templates" / name).read_text(encoding="utf-8")


def _write(path: Path, text: str, undo: ExitStack) -> Path:
    _mkdir(path.parent, undo)
    with path.open("x", encoding="utf-8") as file:
        undo.callback(path.unlink)
        file.write(text)
    return path


def _linked(folder: Path, target: Path) -> bool:
    # .claude, .claude/skills, the skill's folder or SKILL.md itself.
    parts = target.relative_to(folder).parts
    return any(folder.joinpath(*parts[:n]).is_symlink() for n in range(1, len(parts) + 1))


def _mkdir(folder: Path, undo: ExitStack) -> None:
    for missing in reversed([p for p in (folder, *folder.parents) if not p.exists()]):
        missing.mkdir()
        undo.callback(_rmdir, missing)


def _rmdir(folder: Path) -> None:
    with suppress(OSError):  # not empty: something else is in it now
        folder.rmdir()
