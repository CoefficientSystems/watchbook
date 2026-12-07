import json
from pathlib import Path

import pytest
from openpyxl import Workbook
from typer.testing import CliRunner

import watchbook.init
from watchbook.cli import app
from watchbook.init import SkillsCopied, init_project, install_skills
from watchbook.schema import load_project
from watchbook.store import StoreError, open_store

runner = CliRunner()

SKILLS = Path(watchbook.init.__file__).parents[1] / "skills"
SKILL_NAMES = sorted(p.parent.name for p in SKILLS.glob("*/SKILL.md"))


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
        *(f"  created .claude/skills/{name}/SKILL.md" for name in SKILL_NAMES),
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
            *(str(tmp_path / ".claude" / "skills" / name / "SKILL.md") for name in SKILL_NAMES),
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


def test_init_copies_every_bundled_skill(tmp_path: Path) -> None:
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    assert SKILL_NAMES  # found the bundled skills
    for name in SKILL_NAMES:
        copied = tmp_path / ".claude" / "skills" / name / "SKILL.md"
        assert copied.read_text() == (SKILLS / name / "SKILL.md").read_text()


def test_an_existing_skill_is_kept(tmp_path: Path) -> None:
    mine = tmp_path / ".claude" / "skills" / SKILL_NAMES[0] / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("my edits\n")
    payload = json.loads(runner.invoke(app, ["init", str(tmp_path), "--json"]).stdout)
    assert str(mine) not in payload["data"]["created"]
    assert mine.read_text() == "my edits\n"


def test_skills_install_adds_missing_skills_and_keeps_edited_ones(tmp_path: Path) -> None:
    init_project(tmp_path, "things")
    missing = tmp_path / ".claude" / "skills" / SKILL_NAMES[0] / "SKILL.md"
    edited = tmp_path / ".claude" / "skills" / SKILL_NAMES[1] / "SKILL.md"
    missing.unlink()
    edited.write_text("my edits\n")

    assert install_skills(tmp_path) == SkillsCopied([missing], [], [edited], [])
    assert edited.read_text() == "my edits\n"
    assert install_skills(tmp_path, force=True) == SkillsCopied([], [edited], [], [])
    assert edited.read_text() == (SKILLS / SKILL_NAMES[1] / "SKILL.md").read_text()
    up_to_date = runner.invoke(app, ["skills", "install", "-p", str(tmp_path)])
    assert up_to_date.stdout == "The skills are up to date.\n"


def test_skills_install_json_lists_each_skill_by_what_happened(tmp_path: Path) -> None:
    init_project(tmp_path, "things")
    edited = tmp_path / ".claude" / "skills" / SKILL_NAMES[0] / "SKILL.md"
    edited.write_text("my edits\n")

    result = runner.invoke(app, ["skills", "install", "-p", str(tmp_path), "--json"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)["data"]
    assert data == {"written": [], "replaced": [], "kept": [str(edited)], "linked": []}

    result = runner.invoke(app, ["skills", "install", "--force", "-p", str(tmp_path), "--json"])
    data = json.loads(result.stdout)["data"]
    assert data == {"written": [], "replaced": [str(edited)], "kept": [], "linked": []}


@pytest.mark.parametrize(
    "link",
    [
        ".claude",
        ".claude/skills",
        f".claude/skills/{SKILL_NAMES[0]}",
        f".claude/skills/{SKILL_NAMES[0]}/SKILL.md",
    ],
)
def test_a_symbolic_link_on_a_skills_path_is_never_written_through(
    tmp_path: Path, link: str
) -> None:
    project, outside = tmp_path / "project", tmp_path / "outside"
    outside.mkdir()
    (project / link).parent.mkdir(parents=True)
    if link.endswith("SKILL.md"):
        (outside / "SKILL.md").write_text("my edits\n")
        (project / link).symlink_to(outside / "SKILL.md")
    else:
        (project / link).symlink_to(outside, target_is_directory=True)
    before = files_in(outside)

    assert runner.invoke(app, ["init", str(project)]).exit_code == 0
    assert files_in(outside) == before

    # An edited copy beyond the link survives --force too, and the output says why.
    skill = project / ".claude" / "skills" / SKILL_NAMES[0] / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("my edits\n")
    before = files_in(outside)
    result = runner.invoke(app, ["skills", "install", "--force", "-p", str(project)])
    kept = f"kept {skill.relative_to(project)}: a symbolic link is on its path"
    assert kept in result.stdout.splitlines()
    assert skill.read_text() == "my edits\n"
    assert files_in(outside) == before


def test_skills_install_needs_a_project(tmp_path: Path) -> None:
    assert errors(["skills", "install", "-p", str(tmp_path)]) == ["project.not_found"]
    assert files_in(tmp_path) == set()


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


EXAMPLE_XLSX = Path(__file__).parents[1] / "examples" / "frameworks" / "frameworks.xlsx"


def test_from_xlsx_drafts_a_schema_the_workbook_imports_into(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", str(tmp_path), "--from-xlsx", str(EXAMPLE_XLSX)])
    assert result.exit_code == 0, result.output
    check = runner.invoke(app, ["schema", "check", "-p", str(tmp_path)])
    assert check.stdout == f"{tmp_path.name}: schema OK, 3 tables in 1 schema file\n"
    imported = runner.invoke(app, ["import", str(EXAMPLE_XLSX), "-p", str(tmp_path)])
    assert imported.exit_code == 0, imported.output

    tables = load_project(tmp_path).schema.tables
    assert tables["licences"].id_pattern == "L{n:03}"
    assert tables["releases"].id_pattern == "R{n:04}"
    assert tables["frameworks"].name_field == "framework"
    fields = tables["frameworks"].fields
    assert (fields["licence"].type, fields["licence"].to) == ("link", "licences")
    assert (fields["tags"].type, fields["tags"].vocab) == (
        "multienum",
        ["full-stack", "micro", "api", "async"],
    )
    assert fields["first_pypi_release"].type == "date"
    assert fields["repository"].type == "url"
    assert tables["licences"].fields["permissive"].type == "bool"


def test_from_xlsx_reads_awkward_headers_into_a_valid_schema(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Things"
    sheet.append(["ID", "Name!", "Name 2", "1st seen", None, "id."])
    sheet.append(["T001", "a", "x", "2026-01-01", "ignored", "q"])
    sheet.append(["T002", "b", "y", "2026-01-02", None, "r"])
    workbook.create_sheet("About").append(["Not a table"])
    workbook.save(path := tmp_path / "book.xlsx")

    result = runner.invoke(app, ["init", str(tmp_path / "p"), "--from-xlsx", str(path)])
    assert result.exit_code == 0, result.output
    things = load_project(tmp_path / "p").schema.tables["things"]
    assert list(things.fields) == ["name", "name_2", "field_1st_seen", "id_2"]
    assert things.field_for_header("Name!") == "name"
    assert things.field_for_header("Name 2") == "name_2"
    imported = runner.invoke(app, ["import", str(path), "-p", str(tmp_path / "p")])
    assert imported.exit_code == 0, imported.output


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([["ID", "Name", "NAME"], ["T001", "a", "b"]], "import.header"),
        ([["ID", "Name", "Kind"], ["T001", "a", "k"], ["T002", "b", None]], "import.cell"),
    ],
    ids=["headers differing in case", "merged cell"],
)
def test_from_xlsx_refuses_a_workbook_import_would_refuse(
    tmp_path: Path, rows: list[list[object]], code: str
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Things"
    for row in rows:
        sheet.append(row)
    if code == "import.cell":
        sheet.merge_cells("C2:C3")
    workbook.save(path := tmp_path / "book.xlsx")

    result = runner.invoke(app, ["init", str(tmp_path / "p"), "--from-xlsx", str(path), "--json"])

    assert result.exit_code == 4
    assert code in [error["code"] for error in json.loads(result.stdout)["errors"]]
    assert not (tmp_path / "p").exists()


def save_sheets(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    workbook = Workbook()
    for title, rows in sheets.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(row)
    del workbook["Sheet"]  # the empty sheet every new workbook starts with
    workbook.save(path)
    return path


@pytest.mark.parametrize(
    ("sheets", "code", "message", "line", "where"),
    [
        (
            {"Things": [["Name"], ["a"]]},
            "import.header",
            "sheet Things has no ID column",
            1,
            "Things",
        ),
        (
            {"Things": [["Id", "Name"], ["T001", "a"], ["f001", "b"]]},
            "import.id",
            "found 'f001'",
            3,
            "Things.Id",
        ),
        (
            {"Things": [["ID", "Name"], ["T001", "a"], ["U002", "b"]]},
            "import.id",
            "'U002' doesn't start T",
            3,
            "Things.ID",
        ),
        (
            {"A": [["ID", "N"], ["F001", "a"]], "B": [["ID", "N"], ["FX001", "b"]]},
            "import.id",
            "sheet B's ID prefix FX overlaps sheet A's F",
            2,
            "B.ID",
        ),
    ],
    ids=["no ID column", "lower-case IDs", "two prefixes", "overlapping prefixes"],
)
def test_from_xlsx_refuses_a_sheet_without_usable_ids_as_import_does(
    tmp_path: Path,
    sheets: dict[str, list[list[object]]],
    code: str,
    message: str,
    line: int,
    where: str,
) -> None:
    path = save_sheets(tmp_path / "book.xlsx", sheets)

    result = runner.invoke(app, ["init", str(tmp_path / "p"), "--from-xlsx", str(path), "--json"])

    assert result.exit_code == 4
    [error] = json.loads(result.stdout)["errors"]
    assert (error["code"], error["line"], error["path"]) == (code, line, where)
    assert message in error["message"]
    assert not (tmp_path / "p").exists()


def test_from_xlsx_reports_every_sheet_without_usable_ids(tmp_path: Path) -> None:
    sheets: dict[str, list[list[object]]] = {
        "A": [["Name"], ["a"]],
        "B": [["ID", "Name"], ["b-1", "b"]],
        "C": [["ID", "Name"], ["C001", "c"]],
    }
    path = save_sheets(tmp_path / "book.xlsx", sheets)

    result = runner.invoke(app, ["init", str(tmp_path / "p"), "--from-xlsx", str(path), "--json"])

    assert result.exit_code == 4
    errors = json.loads(result.stdout)["errors"]
    assert [(e["code"], e["path"]) for e in errors] == [
        ("import.header", "A"),
        ("import.id", "B.ID"),
    ]


def test_from_xlsx_drafts_a_sheet_with_no_rows_yet(tmp_path: Path) -> None:
    sheets: dict[str, list[list[object]]] = {
        "Things": [["ID", "Name"], ["T001", "a"]],
        "Tasks": [["ID", "Name"]],
    }
    path = save_sheets(tmp_path / "book.xlsx", sheets)

    result = runner.invoke(app, ["init", str(tmp_path / "p"), "--from-xlsx", str(path)])
    assert result.exit_code == 0, result.output

    tables = load_project(tmp_path / "p").schema.tables
    assert tables["tasks"].id_pattern == "A{n:03}"  # T is taken by Things
    imported = runner.invoke(app, ["import", str(path), "-p", str(tmp_path / "p"), "--json"])
    assert imported.exit_code == 0, imported.output
    assert json.loads(imported.stdout)["data"]["records"] == {"things": 1}


def test_from_xlsx_links_by_name_to_a_one_row_sheet(tmp_path: Path) -> None:
    workbook = Workbook()
    statuses = workbook.active
    assert statuses is not None
    statuses.title = "Statuses"
    statuses.append(["ID", "Name"])
    statuses.append(["S001", "open"])
    items = workbook.create_sheet("Items")
    items.append(["ID", "Title", "Status"])
    items.append(["I001", "x", "open"])
    items.append(["I002", "y", "open"])
    workbook.save(path := tmp_path / "book.xlsx")

    assert (
        runner.invoke(app, ["init", str(tmp_path / "p"), "--from-xlsx", str(path)]).exit_code == 0
    )
    imported = runner.invoke(app, ["import", str(path), "-p", str(tmp_path / "p"), "--json"])

    assert json.loads(imported.stdout)["data"]["lint"] == []


def test_from_xlsx_refuses_an_existing_schema(tmp_path: Path) -> None:
    schema = tmp_path / "schema" / "register.yaml"
    schema.parent.mkdir()
    schema.write_text("mine\n")
    assert errors(["init", str(tmp_path), "--from-xlsx", str(EXAMPLE_XLSX)]) == ["project.exists"]
    assert files_in(tmp_path) == {"schema", "schema/register.yaml"}


def test_from_xlsx_refuses_a_workbook_it_cant_read(tmp_path: Path) -> None:
    (bad := tmp_path / "bad.xlsx").write_text("not a workbook")
    assert errors(["init", str(tmp_path / "p"), "--from-xlsx", str(bad)]) == ["import.unreadable"]
    empty = Workbook()
    empty.save(blank := tmp_path / "blank.xlsx")
    assert errors(["init", str(tmp_path / "p"), "--from-xlsx", str(blank)]) == ["import.sheet"]
    assert files_in(tmp_path) == {"bad.xlsx", "blank.xlsx"}
