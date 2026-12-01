from importlib.metadata import version

import pytest
from typer.testing import CliRunner

import watchbook
from watchbook.cli import app
from watchbook.cli.output import ERROR_CODES, UnknownTable, count
from watchbook.schema.codes import CODES

runner = CliRunner()


def test_version_matches_package_metadata() -> None:
    assert watchbook.__version__ == version("watchbook")


def test_version_flag_prints_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"watchbook {watchbook.__version__}"


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "Usage" in result.output


@pytest.mark.parametrize(
    "args",
    [["--help"], ["schema", "--help"], ["schema", "check", "--help"], ["schema", "show"]],
    ids=["help", "schema_help", "check_help", "usage_error"],
)
def test_help_and_usage_errors_are_plain_text(args: list[str]) -> None:
    result = runner.invoke(app, args)
    assert "Usage:" in result.output
    assert "<bool>" not in result.output
    assert not set("╭╮╰╯│─") & set(result.output), "help should not draw boxes"


def test_schema_show_names_its_argument_as_the_docs_do() -> None:
    usage = runner.invoke(app, ["schema", "show"]).output.splitlines()[0]
    assert usage.startswith("Usage: watchbook schema show [OPTIONS]")
    assert "TABLE" in usage


def test_each_error_gets_its_own_code() -> None:
    """The table is checked in order, so a subclass must come before its base class."""
    for kind, expected in ERROR_CODES.items():
        error = UnknownTable("t", []) if kind is UnknownTable else kind("x")
        first = next(code for k, code in ERROR_CODES.items() if isinstance(error, k))
        assert first == expected, kind.__name__
        assert expected in CODES


@pytest.mark.parametrize(
    ("n", "expected"), [(0, "0 tables"), (1, "1 table"), (2, "2 tables")], ids=["0", "1", "2"]
)
def test_count_is_singular_only_for_one(n: int, expected: str) -> None:
    assert count(n, "table") == expected
