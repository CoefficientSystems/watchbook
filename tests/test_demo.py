"""The steps in examples/frameworks/DEMO.md, run offline against the recorded pages."""

import json
import shutil
from pathlib import Path

import openpyxl
from typer.testing import CliRunner

from watchbook.cli import app

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
runner = CliRunner()


def test_the_demo_runs_end_to_end(tmp_path: Path, pages: object) -> None:
    demo = tmp_path / "frameworks"
    shutil.copytree(EXAMPLE, demo, ignore=shutil.ignore_patterns("data", "__pycache__"))
    project = ["-p", str(demo)]

    def watchbook(*args: str, input: str | None = None) -> str:
        result = runner.invoke(app, [*args, *project], input=input)
        assert result.exit_code == 0, result.output
        return result.stdout

    watchbook("import", str(demo / "frameworks.xlsx"))
    watchbook("propose", "--jsonl", str(demo / "demo" / "proposals.jsonl"))
    listed = watchbook("proposals")
    # The test stands in for the person at the terminal that DEMO.md's review expects.
    answers = "a\nr\nA paraphrase\nr\nThe link is dead\n"
    reviewed = watchbook("review", "--i-am-human", input=answers)
    watchbook("export", str(demo / "frameworks-reviewed.xlsx"))

    assert [line.split()[-2] for line in listed.splitlines()[:3]] == [
        "[verified]",
        "[not_found]",
        "[fetch_failed]",
    ]
    assert "spot-check" in reviewed
    assert reviewed.strip().endswith("Accepted 1, rejected 2, skipped 0.")
    sheet = openpyxl.load_workbook(demo / "frameworks-reviewed.xlsx")["Frameworks"]
    rows = {row[0]: row for row in sheet.iter_rows(values_only=True)}
    header = rows["ID"]
    summary = header.index("Summary")
    assert rows["F003"][summary] == (
        "A modern, fast framework for building APIs with Python, based on standard type hints."
    )
    history = json.loads(runner.invoke(app, ["history", "F003", *project, "--json"]).stdout)
    assert [(e["kind"], e["op"]) for e in history["data"]["timeline"]] == [
        ("event", "seed"),
        ("event", "set"),
    ]
    assert history["data"]["timeline"][1]["claims"][0]["quote"].startswith("FastAPI is a modern")


def test_the_demo_matches_what_demo_md_says() -> None:
    text = (EXAMPLE / "DEMO.md").read_text()
    lines = (EXAMPLE / "demo" / "proposals.jsonl").read_text().splitlines()

    assert len(lines) == 3
    assert 'uv run watchbook propose --jsonl "$DEMO/demo/proposals.jsonl"' in text
