import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import watchbook.init
from watchbook.cli import app
from watchbook.init import init_project
from watchbook.schema import load_project
from watchbook.store import StoreError, open_store

runner = CliRunner()


def files_in(folder: Path) -> set[str]:
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*")}


def errors(args: list[str]) -> list[str]:
    result = runner.invoke(app, [*args, "--json"])
    return [error["code"] for error in json.loads(result.stdout)["errors"]]


def test_init_writes_a_project_that_checks_and_opens(tmp_path: Path) -> None:
    folder = tmp_path / "things"
    result = runner.invoke(app, ["init", str(folder)])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        f"Initialised things in {folder}",
        "  created watchbook.yaml",
        "  created schema/register.yaml",
        "  created .mcp.json",
        "  created data/watchbook.db",
    ]
    check = runner.invoke(app, ["schema", "check", "-p", str(folder)])
    assert check.stdout == "things: schema OK, 1 table in 1 schema file\n"
    open_store(load_project(folder)).close()  # it exists, so no create


def test_init_defaults_to_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert load_project(tmp_path).config.name == tmp_path.name


def test_name_is_written_quoted(tmp_path: Path) -> None:
    assert runner.invoke(app, ["init", str(tmp_path), "--name", "yes: 1 # no"]).exit_code == 0
    assert load_project(tmp_path).config.name == "yes: 1 # no"


def test_a_blank_name_is_a_usage_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", str(tmp_path / "new"), "--name", " "])
    assert result.exit_code == 2
    assert "--name" in result.output
    assert not (tmp_path / "new").exists()


def test_json_lists_the_files_made(tmp_path: Path) -> None:
    payload = json.loads(runner.invoke(app, ["init", str(tmp_path), "--json"]).stdout)
    assert payload["data"] == {
        "project": tmp_path.name,
        "folder": str(tmp_path),
        "created": [
            str(tmp_path / "watchbook.yaml"),
            str(tmp_path / "schema" / "register.yaml"),
            str(tmp_path / ".mcp.json"),
            str(tmp_path / "data" / "watchbook.db"),
        ],
    }


def test_init_writes_an_mcp_entry_that_runs_the_server(tmp_path: Path) -> None:
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    config = json.loads((tmp_path / ".mcp.json").read_text())
    assert config == {"mcpServers": {"watchbook": {"command": "watchbook", "args": ["mcp"]}}}


def test_an_existing_mcp_config_is_kept(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text('{"mcpServers": {}}\n')
    payload = json.loads(runner.invoke(app, ["init", str(tmp_path), "--json"]).stdout)
    assert str(tmp_path / ".mcp.json") not in payload["data"]["created"]
    assert (tmp_path / ".mcp.json").read_text() == '{"mcpServers": {}}\n'


def test_init_refuses_an_initialised_folder(tmp_path: Path) -> None:
    (tmp_path / "watchbook.yaml").write_text("mine\n")
    assert errors(["init", str(tmp_path)]) == ["project.exists"]
    assert (tmp_path / "watchbook.yaml").read_text() == "mine\n"
    assert files_in(tmp_path) == {"watchbook.yaml"}


def test_an_existing_schema_is_kept(tmp_path: Path) -> None:
    _, made = init_project(tmp_path / "first", "first")
    schema = tmp_path / "second" / "schema" / "register.yaml"
    schema.parent.mkdir(parents=True)
    schema.write_text(made[1].read_text().replace("Items", "Mine"))
    _, made = init_project(tmp_path / "second", "second")
    assert schema not in made
    assert "Mine" in schema.read_text()


def test_an_invalid_existing_schema_exits_3_and_is_rolled_back(tmp_path: Path) -> None:
    schema = tmp_path / "schema" / "register.yaml"
    schema.parent.mkdir()
    schema.write_text("watchbook_schema: 1\ntables: {}\n")
    assert errors(["init", str(tmp_path)]) == ["schema.empty"]
    assert files_in(tmp_path) == {"schema", "schema/register.yaml"}


def test_a_bad_store_is_reported_and_everything_made_is_removed(tmp_path: Path) -> None:
    store = tmp_path / "data" / "watchbook.db"
    store.parent.mkdir()
    store.write_bytes(b"not a database")
    # Every command reports a file that isn't a Watchbook store as store.format.
    assert errors(["init", str(tmp_path)]) == ["store.format"]
    assert files_in(tmp_path) == {"data", "data/watchbook.db"}
    assert store.read_bytes() == b"not a database"


def test_a_folder_that_is_a_file_is_an_io_error(tmp_path: Path) -> None:
    (tmp_path / "taken").write_text("")
    assert errors(["init", str(tmp_path / "taken")]) == ["project.io"]
    assert files_in(tmp_path) == {"taken"}


def test_folders_init_made_are_removed_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise StoreError("disk full")

    monkeypatch.setattr(watchbook.init, "open_store", fail)
    with pytest.raises(StoreError, match="disk full"):
        init_project(tmp_path / "a" / "b", "b")
    assert files_in(tmp_path) == set()
