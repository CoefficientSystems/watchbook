"""No references outsiders can't follow: the repository and its releases are public.

Internal tracker IDs, story IDs and internal plan documents mean nothing to a
reader outside the team, and the source and tests ship with every release. The
reason goes in plain words, or a public ADR is cited (see CONTRIBUTING.md).
"""

import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).parents[1]

# Where people read: walked on disk rather than through git, so the check also
# runs from an unpacked sdist, which has no git history.
FOLDERS = ["src", "tests", "docs", "examples"]
SUFFIXES = {".py", ".md", ".yaml", ".yml", ".toml", ".txt", ".jsonl", ".rst", ".json"}
# Reviews are never committed; recorded pages are third-party copies, never edited.
SKIPPED = [
    ROOT / "docs" / "reviews",
    ROOT / "examples" / "frameworks" / "fixtures" / "pages",
]

# Built from parts so that this file doesn't match itself.
TRACKER = "W" + "B"
PATTERNS = [
    re.compile(rf"\b{TRACKER}-\d+\b"),  # a tracker ticket
    re.compile(r"\bV\d{2}-D\d+-S\d+\b"),  # a story in an internal plan
    re.compile(r"\bplan, " r"decision \d+\b"),  # a decision in an internal plan
]


def files() -> Iterator[Path]:
    yield from sorted(ROOT.glob("*.md"))
    for folder in FOLDERS:
        for path in sorted((ROOT / folder).rglob("*")):
            if (
                path.is_file()
                and path.suffix in SUFFIXES
                and "__pycache__" not in path.parts
                and not any(path.is_relative_to(skipped) for skipped in SKIPPED)
            ):
                yield path


def test_there_are_files_to_check() -> None:
    checked = {path.relative_to(ROOT).as_posix() for path in files()}
    assert "src/watchbook/io/xlsx_export.py" in checked
    assert "tests/test_export.py" in checked


def test_no_file_cites_an_internal_reference() -> None:
    found = [
        f"{path.relative_to(ROOT)}:{number}: {match.group()}"
        for path in files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for pattern in PATTERNS
        for match in pattern.finditer(line)
    ]
    assert not found, "internal references outsiders can't follow:\n" + "\n".join(found)
