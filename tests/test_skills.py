"""The bundled skills restate commands, options and error codes; keep them true to the CLI.

Nothing else fails when a command or an option is renamed, so an agent following
a skill would hit exit 2 instead.
"""

import re
import shlex
from pathlib import Path

import pytest
import typer.main
import yaml
from pydantic import BaseModel

from watchbook.cli import app
from watchbook.schema.codes import CODES
from watchbook.schema.models import ProjectConfig

SKILLS = Path(__file__).parents[1] / "src" / "watchbook" / "skills"
SKILL_FILES = sorted(SKILLS.glob("*/SKILL.md"))

# A command in backticks, or a line of a code block.
COMMAND = re.compile(r"`(watchbook [^`]+)`|^\s*(watchbook .+)$", re.MULTILINE)
DOTTED = re.compile(r"`([a-z_]+\.[a-z_]+)`")
FAMILIES = {code.split(".")[0] for code in CODES}
# Config keys such as review.spot_check_rate share a family's prefix but aren't codes.
CONFIG_KEYS = {
    f"{section}.{key}"
    for section, field in ProjectConfig.model_fields.items()
    if isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel)
    for key in field.annotation.model_fields
}


def ids(paths: list[Path]) -> list[str]:
    return [path.parent.name for path in paths]


def test_every_skill_is_found() -> None:
    assert len(SKILL_FILES) == 5


@pytest.mark.parametrize("path", SKILL_FILES, ids=ids(SKILL_FILES))
def test_name_matches_folder(path: Path) -> None:
    frontmatter = path.read_text().split("---")[1]
    assert yaml.safe_load(frontmatter)["name"] == path.parent.name


@pytest.mark.parametrize("path", SKILL_FILES, ids=ids(SKILL_FILES))
def test_commands_and_options_exist(path: Path) -> None:
    # Typer bundles its own click, so walk .commands rather than isinstance(click.Group).
    root = typer.main.get_command(app)
    for match in COMMAND.finditer(path.read_text()):
        words = shlex.split(match[1] or match[2], comments=True)[1:]
        command = root
        while words and words[0] in getattr(command, "commands", {}):
            command = command.commands[words.pop(0)]  # pyright: ignore[reportAttributeAccessIssue]
        assert command is not root, f"no command in {match[0]!r}"
        options = {opt for param in command.params for opt in param.opts}
        for word in words:
            if word.startswith("-"):
                assert word.split("=")[0] in options, f"{word} in {match[0]!r}"


@pytest.mark.parametrize("path", SKILL_FILES, ids=ids(SKILL_FILES))
def test_error_codes_exist(path: Path) -> None:
    for name in DOTTED.findall(path.read_text()):
        # Files such as snapshot.yaml aren't codes either.
        if name.split(".")[0] in FAMILIES and name not in CONFIG_KEYS | {"snapshot.yaml"}:
            assert name in CODES, name
