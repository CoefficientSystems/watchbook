"""No references outsiders can't follow: the repository and its releases are public.

Internal tracker IDs, story IDs and internal plan documents mean nothing to a
reader outside the team, and the source and tests ship with every release. The
reason goes in plain words, or a public ADR is cited (see CONTRIBUTING.md).
"""

import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).parents[1]

# Where people read: walked on disk rather than through git, so the check also
# runs from an unpacked sdist, which has no git history and no .github folder.
# Inside a git checkout, files git ignores are skipped: they are local, and
# releases are built in CI from a fresh checkout, where they don't exist.
FOLDERS = ["src", "tests", "docs", "examples", ".github"]
SUFFIXES = {
    ".py",
    ".md",
    ".yaml",
    ".yml",
    ".toml",
    ".txt",
    ".jsonl",
    ".rst",
    ".json",
    ".html",
    ".css",
}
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
# The one place a tracker ID may appear: the PR template's example, since only a
# PR description may name one (see CLAUDE.md).
ALLOWED = {(".github/pull_request_template.md", f"{TRACKER}-12")}


def candidates() -> Iterator[Path]:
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


def ignored(paths: list[Path]) -> set[Path]:
    """The paths git ignores; none outside a git checkout, as in an unpacked sdist."""
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        return set()
    result = subprocess.run(
        [git, "check-ignore", "--stdin"],
        cwd=ROOT,
        input="\n".join(path.relative_to(ROOT).as_posix() for path in paths),
        capture_output=True,
        text=True,
        check=False,
    )
    # 0: some are ignored; 1: none are. Anything else is a git error, so check everything.
    if result.returncode not in (0, 1):
        return set()
    return {ROOT / line for line in result.stdout.splitlines()}


def files() -> list[Path]:
    paths = list(candidates())
    skip = ignored(paths)
    return [path for path in paths if path not in skip]


def test_there_are_files_to_check() -> None:
    checked = {path.relative_to(ROOT).as_posix() for path in files()}
    assert "src/watchbook/io/xlsx_export.py" in checked
    assert "tests/test_export.py" in checked
    if (ROOT / ".github").is_dir():  # not shipped in the sdist
        assert ".github/ISSUE_TEMPLATE/bug_report.yml" in checked


def test_no_file_cites_an_internal_reference() -> None:
    found = [
        f"{path.relative_to(ROOT)}:{number}: {match.group()}"
        for path in files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for pattern in PATTERNS
        for match in pattern.finditer(line)
        if (path.relative_to(ROOT).as_posix(), match.group()) not in ALLOWED
    ]
    assert not found, "internal references outsiders can't follow:\n" + "\n".join(found)
