"""The schema loader, the ``schema`` commands and the published JSON Schemas.

Each file in fixtures/schema/invalid/ is one broken schema (or, if its name
starts with ``config_``, one broken watchbook.yaml). Its first line says what
must be reported: ``# expect: <line> <code> <path and message>``.
"""

import json
import os
import random
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from watchbook.cli import app
from watchbook.cli.output import Exit
from watchbook.schema import Problem, ProjectNotFoundError, SchemaError, load_project
from watchbook.schema import loader as schema_loader
from watchbook.schema.codes import CODES
from watchbook.schema.jsonschema import HERE, MODELS, render

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
INVALID = sorted((Path(__file__).parent / "fixtures" / "schema" / "invalid").glob("*.yaml"))
EXPECT = re.compile(r"# expect: (?P<line>\d+) (?P<code>\S+) (?P<text>.+)")

CONFIG = "watchbook: 1\nname: things\nschema:\n  - schema/*.yaml\n"
SCHEMA = """\
watchbook_schema: 1
tables:
  things:
    label: Things
    description: Things to test the loader with.
    id_pattern: "T{n:03}"
    name_field: name
    fields:
      name: {type: text, required: true, description: The thing's name.}
"""

runner = CliRunner()


def make_project(root: Path, config: str = CONFIG, **schemas: str) -> Path:
    (root / "schema").mkdir()
    (root / "watchbook.yaml").write_text(config)
    for name, text in (schemas or {"register": SCHEMA}).items():
        (root / "schema" / f"{name}.yaml").write_text(text)
    return root


def problems_of(root: Path) -> list[Problem]:
    with pytest.raises(SchemaError) as raised:
        load_project(root)
    return raised.value.problems


def test_example_project_loads() -> None:
    project = load_project(EXAMPLE)
    assert project.config.name == "frameworks"
    assert project.schema_files == (EXAMPLE / "schema" / "register.yaml",)
    assert list(project.schema.tables) == ["licences", "frameworks", "releases"]
    frameworks = project.schema.tables["frameworks"].fields
    assert (frameworks["built_on"].type, frameworks["built_on"].to) == ("multilink", "frameworks")
    assert [name for name, spec in frameworks.items() if spec.derived] == ["licence_class"]
    assert [b.message for b in project.schema.lint.banned] == [
        "No em dashes",
        "No Markdown in cells",
    ]


def test_id_width_has_no_upper_limit(tmp_path: Path) -> None:
    schema = SCHEMA.replace("T{n:03}", "T{n:010}")
    assert load_project(make_project(tmp_path, register=schema)).schema.tables["things"]


def test_enum_vocab_may_contain_a_comma(tmp_path: Path) -> None:
    schema = SCHEMA + "      size: {type: enum, vocab: ['big, heavy', small], description: S.}\n"
    fields = load_project(make_project(tmp_path, register=schema)).schema.tables["things"].fields
    assert fields["size"].vocab == ["big, heavy", "small"]


@pytest.mark.parametrize(
    ("record_id", "table"),
    [
        ("F001", "frameworks"),
        ("F1000", "frameworks"),
        ("L004", "licences"),
        ("R0001", "releases"),
        ("F01", None),
        ("R001", None),
        ("X001", None),
        ("f001", None),
        ("F00\u0661", None),  # an Arabic-Indic digit is not a digit here
        ("F", None),
    ],
)
def test_table_for_id(record_id: str, table: str | None) -> None:
    assert load_project(EXAMPLE).schema.table_for_id(record_id) == table


def test_header_lookups() -> None:
    frameworks = load_project(EXAMPLE).schema.tables["frameworks"]
    assert frameworks.accepted_headers("name") == ["Name", "Framework", "Framework name"]
    assert frameworks.export_header("name") == "Framework"
    assert frameworks.export_header("summary") == "Summary"
    assert frameworks.field_for_header("framework NAME") == "name"
    assert frameworks.field_for_header("first pypi release") == "first_pypi_release"
    assert frameworks.field_for_header("Licence class") == "licence_class"
    assert frameworks.field_for_header("ID") is None
    assert frameworks.field_for_header("Nope") is None


@pytest.mark.parametrize(
    ("old", "new", "line", "path"),
    [
        ("label: Things", "label: '  '", 4, "tables.things.label"),
        (
            "description: Things to test the loader with.",
            "description: ' '",
            5,
            "tables.things.description",
        ),
        (
            "description: The thing's name.",
            "description: ' '",
            9,
            "tables.things.fields.name.description",
        ),
    ],
)
def test_text_must_not_be_only_spaces(
    tmp_path: Path, old: str, new: str, line: int, path: str
) -> None:
    [problem] = problems_of(make_project(tmp_path, register=SCHEMA.replace(old, new)))
    assert (problem.code, problem.line, problem.path, problem.message) == (
        "schema.empty",
        line,
        path,
        "must not be only spaces",
    )


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        ("label: Things", 'label: "Thi\\x07ngs"', "tables.things.label"),
        (
            "description: The thing's name.",
            'description: "Name\\x0b"',
            "tables.things.fields.name.description",
        ),
        (
            "description: The thing's name.}",
            'description: N., headers: ["Na\\x1fme"]}',
            "tables.things.fields.name.headers.0",
        ),
        (
            "name: {type: text,",
            'kind: {type: enum, vocab: [a, "b\\x00"], description: K.}\n      name: {type: text,',
            "tables.things.fields.kind.vocab.1",
        ),
    ],
)
def test_shown_text_holds_no_control_characters(
    tmp_path: Path, old: str, new: str, path: str
) -> None:
    [problem] = problems_of(make_project(tmp_path, register=SCHEMA.replace(old, new)))
    assert (problem.code, problem.path) == ("schema.invalid", path)
    assert problem.message.startswith("holds the control character")


def test_text_keeps_tabs_and_line_breaks(tmp_path: Path) -> None:
    schema = SCHEMA.replace("description: The thing's name.", 'description: "One.\\n\\tTwo.\\r\\n"')
    assert load_project(make_project(tmp_path, register=schema)).schema.tables["things"]


def test_project_name_holds_no_control_characters(tmp_path: Path) -> None:
    [problem] = problems_of(make_project(tmp_path, config=CONFIG.replace("things", '"a\\x07b"', 1)))
    assert (problem.code, problem.path) == ("schema.invalid", "name")


def test_project_name_must_not_be_only_spaces(tmp_path: Path) -> None:
    [problem] = problems_of(make_project(tmp_path, config=CONFIG.replace("things", "' '", 1)))
    assert (problem.code, problem.path) == ("schema.empty", "name")


@pytest.mark.parametrize("header", ["''", "' Name'", "'Thing '"])
def test_header_aliases_have_no_padding(tmp_path: Path, header: str) -> None:
    schema = SCHEMA.replace(
        "description: The thing's name.}", f"description: N., headers: [{header}]}}"
    )
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert (problem.code, problem.path) == ("schema.headers", "tables.things.fields.name.headers.0")


@pytest.mark.parametrize("extra", ["unique: true", "max_len: 10", "required: true"])
def test_derived_fields_take_no_write_time_properties(tmp_path: Path, extra: str) -> None:
    schema = SCHEMA + f"      band: {{type: text, derived: true, {extra}, description: B.}}\n"
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert problem.code == "schema.derived"
    assert problem.message.endswith(f"can't have {extra.split(':')[0]}")


@pytest.mark.parametrize("label", ["About", "lists", "ABOUT"])
def test_labels_must_not_name_the_exports_own_sheets(tmp_path: Path, label: str) -> None:
    schema = SCHEMA.replace("label: Things", f"label: {label}")
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert (problem.code, problem.path) == ("schema.label", "tables.things.label")
    assert "names a sheet the spreadsheet export writes itself" in problem.message


def test_derived_fields_may_have_headers(tmp_path: Path) -> None:
    schema = SCHEMA + "      band: {type: text, derived: true, headers: [Band], description: B.}\n"
    table = load_project(make_project(tmp_path, register=schema)).schema.tables["things"]
    assert table.export_header("band") == "Band"


def test_every_field_type_loads(tmp_path: Path) -> None:
    schema = SCHEMA + "".join(
        f"      f_{kind}: {{type: {kind}, description: A {kind} field{extra}}}\n"
        for kind, extra in [
            ("longtext", ", max_len: 300"),
            ("bool", ""),
            ("date", ", unique: true"),
            ("url", ""),
            ("enum", ", vocab: [a, b]"),
            ("multienum", ", vocab: [a, b]"),
            ("link", ", to: things"),
            ("multilink", ", to: things"),
        ]
    )
    fields = load_project(make_project(tmp_path, register=schema)).schema.tables["things"].fields
    assert len(fields) == 9


@pytest.mark.parametrize("fixture", INVALID, ids=lambda path: path.stem)
@pytest.mark.usefixtures("each_parser")
def test_invalid_fixture_reports_file_and_line(fixture: Path, tmp_path: Path) -> None:
    expect = EXPECT.fullmatch(fixture.read_text().splitlines()[0])
    assert expect, f"{fixture.name} has no '# expect:' line"
    if fixture.name.startswith("config_"):
        make_project(tmp_path, config=fixture.read_text())
        broken = tmp_path / "watchbook.yaml"
    else:
        make_project(tmp_path, register=fixture.read_text())
        broken = tmp_path / "schema" / "register.yaml"

    problems = problems_of(tmp_path)

    assert len(problems) == 1, problems
    assert problems[0].code in CODES
    [problem] = problems
    assert (problem.file, problem.line, problem.code) == (
        broken,
        int(expect["line"]),
        expect["code"],
    )
    text = f"{problem.path}: {problem.message}" if problem.path else problem.message
    assert text.startswith(expect["text"]), text


def test_problem_reads_as_file_line_path_message() -> None:
    problem = Problem("schema.vocab", "enum fields need a vocab", Path("s.yaml"), 7, "tables.t")
    assert str(problem) == "s.yaml:7: tables.t: enum fields need a vocab"


def test_every_problem_in_a_file_is_reported(tmp_path: Path) -> None:
    schema = SCHEMA.replace("type: text, required: true", "type: txt, colour: red")
    problems = problems_of(make_project(tmp_path, register=schema))
    assert sorted((p.code, p.path) for p in problems) == [
        ("schema.not_allowed", "tables.things.fields.name.type"),
        ("schema.unknown_key", "tables.things.fields.name.colour"),
    ]


def test_tables_can_link_across_schema_files(tmp_path: Path) -> None:
    other = (
        SCHEMA.replace("things", "tools").replace("Things", "Tools").replace("T{n:03}", "X{n:03}")
    )
    other += "      thing: {type: link, to: things, description: The thing it is for.}\n"
    project = load_project(make_project(tmp_path, a=SCHEMA, b=other))
    assert list(project.schema.tables) == ["things", "tools"]


def test_broken_link_is_reported_in_the_file_that_holds_it(tmp_path: Path) -> None:
    other = (
        SCHEMA.replace("things", "tools").replace("Things", "Tools").replace("T{n:03}", "X{n:03}")
    )
    other += (
        "      maker:\n        type: link\n        description: Who made it.\n        to: makers\n"
    )
    [problem] = problems_of(make_project(tmp_path, a=SCHEMA, b=other))
    assert (problem.file.name, problem.line, problem.code) == ("b.yaml", 13, "schema.to")


def test_table_defined_in_two_files_is_reported(tmp_path: Path) -> None:
    [problem] = problems_of(make_project(tmp_path, a=SCHEMA, b=SCHEMA))
    assert (problem.file.name, problem.line, problem.code) == (
        "b.yaml",
        3,
        "schema.duplicate_table",
    )
    assert problem.message == "table 'things' is already defined in schema/a.yaml"


def test_problems_in_several_files_are_all_reported(tmp_path: Path) -> None:
    broken = SCHEMA.replace("watchbook_schema: 1", "watchbook_schema: 2")
    problems = problems_of(make_project(tmp_path, a=broken, b=broken.replace("things", "tools")))
    assert sorted(p.file.name for p in problems) == ["a.yaml", "b.yaml"]


def test_tables_across_files_must_not_share_an_id_prefix_start(tmp_path: Path) -> None:
    other = (
        SCHEMA.replace("things", "tools").replace("Things", "Tools").replace("T{n:03}", "TL{n:03}")
    )
    [problem] = problems_of(make_project(tmp_path, a=SCHEMA, b=other))
    assert (problem.file.name, problem.line, problem.code) == ("b.yaml", 6, "schema.id_pattern")


def test_schema_glob_may_be_absolute(tmp_path: Path) -> None:
    config = CONFIG.replace("schema/*.yaml", str(tmp_path / "schema" / "*.yaml"))
    project = load_project(make_project(tmp_path, config=config))
    assert project.schema_files == (tmp_path / "schema" / "register.yaml",)


def test_a_file_matched_by_two_globs_loads_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = CONFIG + f"  - {tmp_path / 'schema' / '*.yaml'}\n"
    make_project(tmp_path, config=config)
    monkeypatch.chdir(tmp_path)
    project = load_project(".")
    assert project.schema_files == (tmp_path / "schema" / "register.yaml",)
    assert project.root == tmp_path


def test_globs_skip_folders_and_watchbook_yaml(tmp_path: Path) -> None:
    config = 'watchbook: 1\nname: things\nschema:\n  - "**/*.yaml"\n  - "schema/*"\n'
    make_project(tmp_path, config=config)
    (tmp_path / "schema" / "old.yaml").mkdir()
    project = load_project(tmp_path)
    assert project.schema_files == (tmp_path / "schema" / "register.yaml",)


def test_every_glob_must_match_a_file(tmp_path: Path) -> None:
    [problem] = problems_of(make_project(tmp_path, config=CONFIG + "  - shcema/*.yaml\n"))
    assert (problem.file.name, problem.line, problem.code, problem.path) == (
        "watchbook.yaml",
        5,
        "schema.no_files",
        "schema.1",
    )


def test_schema_files_follow_glob_order(tmp_path: Path) -> None:
    config = "watchbook: 1\nname: things\nschema:\n  - schema/b.yaml\n  - schema/*.yaml\n"
    other = (
        SCHEMA.replace("things", "tools").replace("Things", "Tools").replace("T{n:03}", "X{n:03}")
    )
    project = load_project(make_project(tmp_path, config=config, a=SCHEMA, b=other))
    assert [path.name for path in project.schema_files] == ["b.yaml", "a.yaml"]
    assert list(project.schema.tables) == ["tools", "things"]


def _not_utf8(root: Path) -> Path:
    path = root / "schema" / "register.yaml"
    path.write_bytes(b"watchbook_schema: 1\n# caf\xe9\n")
    return path


def _broken_link(root: Path) -> Path:
    path = root / "schema" / "broken.yaml"
    path.symlink_to(root / "nowhere.yaml")
    return path


def _config_is_a_folder(root: Path) -> Path:
    path = root / "watchbook.yaml"
    path.unlink()
    path.mkdir()
    return path


def _no_permission(root: Path) -> Path:
    if os.geteuid() == 0:
        pytest.skip("root can read any file")
    path = root / "schema" / "register.yaml"
    path.chmod(0)
    return path


@pytest.mark.parametrize(
    ("breakage", "reason"),
    [
        (_not_utf8, "it isn't UTF-8 text"),
        (_broken_link, "no such file or directory"),
        (_config_is_a_folder, "is a directory"),
        (_no_permission, "permission denied"),
    ],
    ids=["not_utf8", "broken_link", "config_is_a_folder", "no_permission"],
)
def test_unreadable_file_is_a_problem(
    tmp_path: Path, breakage: Callable[[Path], Path], reason: str
) -> None:
    make_project(tmp_path)
    broken = breakage(tmp_path)
    [problem] = problems_of(tmp_path)
    assert (problem.file, problem.line, problem.code) == (broken, 1, "schema.unreadable")
    assert problem.message == f"can't read the file: {reason}"


def test_unreadable_file_gives_a_json_envelope(tmp_path: Path) -> None:
    make_project(tmp_path)
    (tmp_path / "schema" / "old.yaml").symlink_to(tmp_path / "nowhere.yaml")
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert result.exit_code == Exit.VALIDATION_FAILED
    assert json.loads(result.output)["errors"][0]["code"] == "schema.unreadable"


@pytest.mark.usefixtures("each_parser")
def test_yaml_is_read_as_yaml_1_2(tmp_path: Path) -> None:
    schema = SCHEMA + (
        "      answer: {type: enum, vocab: [yes, no, On, off], description: A yes or no.}\n"
        "      on: {type: date, description: When it happened.}\n"
        "      day: {type: enum, vocab: [2026-11-19, 1:30], description: A day.}\n"
    )
    fields = load_project(make_project(tmp_path, register=schema)).schema.tables["things"].fields
    assert fields["answer"].vocab == ["yes", "no", "On", "off"]
    assert "on" in fields
    assert fields["day"].vocab == ["2026-11-19", "1:30"]


@pytest.mark.parametrize(
    ("store", "expected"),
    [
        ("sqlite:///data/watchbook.db", "sqlite:///{root}/data/watchbook.db"),
        (
            "sqlite+pysqlite:///../shared/w.db?timeout=5",
            "sqlite+pysqlite:///{parent}/shared/w.db?timeout=5",
        ),
        ("sqlite:////srv/watchbook.db", "sqlite:////srv/watchbook.db"),
        ("sqlite:///:memory:", "sqlite:///:memory:"),
        ("sqlite://", "sqlite://"),
        ("postgresql://db.example/watchbook", "postgresql://db.example/watchbook"),
    ],
)
def test_store_url_resolves_relative_sqlite_paths(
    tmp_path: Path, store: str, expected: str
) -> None:
    project = load_project(make_project(tmp_path, config=CONFIG + f"store: '{store}'\n"))
    assert project.store_url == expected.format(root=tmp_path, parent=tmp_path.parent)


def test_default_store_and_style_resolve_against_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(tmp_path, config=CONFIG + "style: docs/style.md\n")
    monkeypatch.chdir(tmp_path.parent)
    project = load_project(tmp_path.name)
    assert project.store_url == f"sqlite:///{tmp_path}/data/watchbook.db"
    assert project.style == tmp_path / "docs" / "style.md"


def test_style_is_optional(tmp_path: Path) -> None:
    assert load_project(make_project(tmp_path)).style is None


@pytest.mark.usefixtures("each_parser")
def test_a_number_key_and_a_text_key_are_different(tmp_path: Path) -> None:
    schema = SCHEMA + "      kind: {type: enum, vocab: [a], description: K., 1: x, '1': y}\n"
    codes = {p.code for p in problems_of(make_project(tmp_path, register=schema))}
    assert "schema.duplicate_key" not in codes


@pytest.mark.usefixtures("each_parser")
@pytest.mark.parametrize(
    ("name", "encode"),
    [
        ("bom", lambda text: "\ufeff" + text),
        ("crlf", lambda text: text.replace("\n", "\r\n")),
    ],
)
def test_bom_and_crlf_files_load(tmp_path: Path, name: str, encode: Callable[[str], str]) -> None:
    broken = SCHEMA.replace("name_field: name", "name_field: title")
    (tmp_path / "schema").mkdir()
    (tmp_path / "watchbook.yaml").write_text(CONFIG)
    (tmp_path / "schema" / "register.yaml").write_bytes(encode(broken).encode())
    [problem] = problems_of(tmp_path)
    assert (problem.code, problem.line) == ("schema.name_field", 7), name


@pytest.mark.usefixtures("each_parser")
def test_problem_after_a_merge_key_is_on_its_own_line(tmp_path: Path) -> None:
    schema = SCHEMA.replace("  things:", "  things: &base") + (
        '  tools:\n    <<: *base\n    label: Tools\n    id_pattern: "X{n:03}"\n    colour: red\n'
    )
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert (problem.code, problem.line, problem.path) == (
        "schema.unknown_key",
        14,
        "tables.tools.colour",
    )


@pytest.mark.usefixtures("each_parser")
def test_numbers_are_read_as_yaml_1_2(tmp_path: Path) -> None:
    config = CONFIG + "evidence:\n  timeout_seconds: .5\n  max_bytes: 010\n"
    evidence = load_project(make_project(tmp_path, config=config)).config.evidence
    assert (evidence.timeout_seconds, evidence.max_bytes) == (0.5, 10)


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("watchbook_schema: 1\n---\ntables: {}\n", 2),
        ("watchbook_schema: !!python/object/apply:os.system [echo hi]\n", 1),
        ("watchbook_schema: 1\ntables:\n  ? [a, b]\n  : x\n", 3),
        ("watchbook_schema: 1\n# \x00\n", 2),
        # libyaml counts bytes to the bad character: each é before it is two.
        ("# é é é\n" * 4 + "label: a\x07b\n" + "# é\n" * 5, 5),
        ("watchbook_schema: 1\ntables:\n  t:\n    label: !!int abc\n", 4),
        ("watchbook_schema: !!float x\n", 1),
        ("watchbook_schema: 1\nx: !!bool maybe\n", 2),
        ("watchbook_schema: 1\nx: !!null x\n", 2),
        ("watchbook_schema: 1\nx: !!timestamp 2026-11-19\n", 2),
        ("watchbook_schema: 1\nx: !!int " + "9" * 5000 + "\n", 2),
        ("watchbook_schema: 1\n!!int abc: x\n", 2),
        ("watchbook_schema: 1\n!!seq a: x\n", 2),
        ("watchbook_schema: 1\nx: !!int [1]\n", 2),
        ('watchbook_schema: 1\nx: !!bool "true\\n"\n', 2),
        ("watchbook_schema: 1\ntables: &a\n  t: *a\n", 3),
        ("watchbook_schema: 1\ntables: &a\n  <<: *a\n", 3),
        (
            "watchbook_schema: 1\na: &a [x, x, x, x, x, x, x, x, x, x]\n"
            + "".join(
                f"{n}: &{n} [{', '.join([f'*{p}'] * 10)}]\n"
                for p, n in zip("abcd", "bcde", strict=True)
            ),
            1,
        ),
        ("[" * 3000 + "]" * 3000 + "\n", 1),
    ],
    ids=[
        "two_documents",
        "python_tag",
        "list_as_key",
        "control_character",
        "control_character_after_accents",
        "bad_int_tag",
        "bad_float_tag",
        "bad_bool_tag",
        "bad_null_tag",
        "timestamp_tag",
        "too_many_digits",
        "bad_tag_on_a_key",
        "seq_tag_on_a_key",
        "int_tag_on_a_list",
        "bool_tag_with_a_newline",
        "alias_into_itself",
        "merge_into_itself",
        "billion_laughs",
        "nested_too_deeply",
    ],
)
@pytest.mark.usefixtures("each_parser")
def test_yaml_the_loader_refuses(tmp_path: Path, text: str, line: int) -> None:
    [problem] = problems_of(make_project(tmp_path, register=text))
    assert (problem.code, problem.line) == ("schema.yaml", line)
    assert "unicode string" not in problem.message


@pytest.mark.usefixtures("each_parser")
@pytest.mark.parametrize("key", ["1", "true", "0x1", ".nan", "1.5", "null", "~"])
def test_problems_under_a_number_key_are_on_its_line(tmp_path: Path, key: str) -> None:
    schema = f"watchbook_schema: 1\ntables:\n\n  {key}:\n    label: Things\n"
    problems = problems_of(make_project(tmp_path, register=schema))
    assert {p.line for p in problems} == {4}, problems


@pytest.mark.usefixtures("each_parser")
@pytest.mark.parametrize(
    ("first", "second"),
    [("true", "True"), ("1", "0x1"), ("1", "01"), ("null", "~"), (".nan", ".NaN")],
)
def test_keys_that_build_the_same_value_are_duplicates(
    tmp_path: Path, first: str, second: str
) -> None:
    schema = SCHEMA + f"{first}: a\n{second}: b\n"
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert (problem.code, problem.line, problem.message) == (
        "schema.duplicate_key",
        11,
        f"duplicate key {second!r}",
    )


@pytest.mark.usefixtures("each_parser")
def test_a_nan_key_and_the_text_nan_are_different(tmp_path: Path) -> None:
    schema = SCHEMA + ".nan: a\n'.nan': b\n"
    codes = {p.code for p in problems_of(make_project(tmp_path, register=schema))}
    assert "schema.duplicate_key" not in codes


@pytest.mark.usefixtures("each_parser")
def test_a_float_tag_reads_hex_and_octal(tmp_path: Path) -> None:
    config = CONFIG + "evidence:\n  timeout_seconds: !!float 0x10\n"
    assert load_project(make_project(tmp_path, config=config)).config.evidence.timeout_seconds == 16


def test_loads_without_libyaml() -> None:
    """PyYAML built without libyaml has no CSafeLoader; the loader must still import."""
    script = (
        "import sys; sys.modules['yaml._yaml'] = None\n"
        "from watchbook.schema import loader, load_project\n"
        "assert [c.__name__ for c in loader._LOADERS] == ['_PureLoader']\n"
        f"load_project({str(EXAMPLE)!r})\n"
    )
    subprocess.run([sys.executable, "-c", script], check=True)


@pytest.mark.parametrize(
    ("setting", "path"),
    [
        ("store: ''", "store"),
        ("rules: ''", "rules"),
        ("style: ' '", "style"),
        ("export: {default: ''}", "export.default"),
    ],
)
def test_settings_must_not_be_empty(tmp_path: Path, setting: str, path: str) -> None:
    [problem] = problems_of(make_project(tmp_path, config=CONFIG + setting + "\n"))
    assert (problem.code, problem.path) == ("schema.empty", path)


def test_a_banned_pattern_must_not_be_empty(tmp_path: Path) -> None:
    schema = SCHEMA + "lint:\n  banned:\n    - {pattern: '', message: Nothing.}\n"
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert (problem.code, problem.path) == ("schema.empty", "lint.banned.0.pattern")


def test_evidence_timeout_may_be_fractional(tmp_path: Path) -> None:
    config = CONFIG + "evidence:\n  timeout_seconds: 2.5\n"
    evidence = load_project(make_project(tmp_path, config=config)).config.evidence
    assert evidence.timeout_seconds == 2.5


def test_missing_config_raises_project_not_found(tmp_path: Path) -> None:
    with pytest.raises(ProjectNotFoundError):
        load_project(tmp_path)


RULES_WARNING = "the rules module isn't loaded until derived rules are supported"
DERIVED_WARNING = (
    "derived fields aren't computed until derived rules are supported, "
    "so export leaves them out: {fields}"
)
EXAMPLE_WARNINGS = [RULES_WARNING, DERIVED_WARNING.format(fields="frameworks.licence_class")]


def test_schema_check_passes_on_example() -> None:
    result = runner.invoke(app, ["schema", "check", "--project", str(EXAMPLE)])
    assert result.exit_code == 0, result.output
    assert result.stdout == "frameworks: schema OK, 3 tables in 1 schema file\n"
    # The example names a rules module and has a derived field: neither works yet.
    assert result.stderr == "".join(f"warning: {warning}\n" for warning in EXAMPLE_WARNINGS)


def test_schema_check_without_rules_or_derived_fields_has_no_warning(tmp_path: Path) -> None:
    make_project(tmp_path)
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert json.loads(data.stdout)["data"]["warnings"] == []


def test_a_rules_module_that_doesnt_exist_is_warned_not_refused(tmp_path: Path) -> None:
    make_project(tmp_path, CONFIG + "rules: no_such_module\n")
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["warnings"] == [RULES_WARNING]


def test_derived_fields_are_warned_with_or_without_a_rules_module(tmp_path: Path) -> None:
    schema = SCHEMA + (
        "      band: {type: text, derived: true, description: B.}\n"
        "      size: {type: text, derived: true, description: S.}\n"
    )
    make_project(tmp_path, register=schema)
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    expected = DERIVED_WARNING.format(fields="things.band, things.size")
    assert json.loads(result.stdout)["data"]["warnings"] == [expected]


def test_schema_check_json_on_example() -> None:
    result = runner.invoke(app, ["schema", "check", "--project", str(EXAMPLE), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "ok": True,
        "data": {
            "project": "frameworks",
            "schema_files": [str(EXAMPLE / "schema" / "register.yaml")],
            "tables": {"licences": 3, "frameworks": 11, "releases": 4},
            "warnings": EXAMPLE_WARNINGS,
        },
        "errors": [],
    }


def test_schema_check_fails_with_file_and_line(tmp_path: Path) -> None:
    make_project(tmp_path, register=SCHEMA.replace("name_field: name", "name_field: title"))
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path)])
    assert result.exit_code == Exit.VALIDATION_FAILED == 3
    file = tmp_path / "schema" / "register.yaml"
    assert result.stderr == (
        f"{file}:7: tables.things.name_field: name_field 'title' is not a field\n"
    )


def test_schema_check_json_failure(tmp_path: Path) -> None:
    make_project(tmp_path, register=SCHEMA.replace("name_field: name", "name_field: title"))
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert result.exit_code == Exit.VALIDATION_FAILED
    assert json.loads(result.output) == {
        "ok": False,
        "data": None,
        "errors": [
            {
                "code": "schema.name_field",
                "message": "name_field 'title' is not a field",
                "file": str(tmp_path / "schema" / "register.yaml"),
                "line": 7,
                "path": "tables.things.name_field",
            }
        ],
    }


def test_schema_check_without_project(tmp_path: Path) -> None:
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert result.exit_code == 1
    assert json.loads(result.output)["errors"][0]["code"] == "project.not_found"


def test_schema_show_table() -> None:
    result = runner.invoke(app, ["schema", "show", "releases", "-p", str(EXAMPLE)])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "releases (Releases): IDs R{n:04}, named by version",
        "Notable releases of the frameworks.",
        "  framework: link -> frameworks, required",
        "      The framework this release belongs to.",
        "  version: text, required",
        "      The version string exactly as published on PyPI.",
        "  date: date, required, checkable, headers=Released",
        "      Release date (UTC), from the PyPI JSON API or the project's release notes.",
        "  notes: text, max_len=120",
        "      What makes the release notable, in a few words.",
    ]


def test_schema_show_json() -> None:
    result = runner.invoke(app, ["schema", "show", "licences", "-p", str(EXAMPLE), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)["data"]
    assert (data["table"], data["id_pattern"], list(data["fields"])) == (
        "licences",
        "L{n:03}",
        ["name", "spdx_id", "permissive"],
    )


def test_schema_show_unknown_table() -> None:
    result = runner.invoke(app, ["schema", "show", "nope", "-p", str(EXAMPLE)])
    assert result.exit_code == 1
    assert result.stderr == "no table 'nope'; tables are: licences, frameworks, releases\n"


def test_text_given_a_number_says_to_quote_it(tmp_path: Path) -> None:
    schema = SCHEMA + "      size: {type: enum, vocab: [1.0, 2.0], description: The size.}\n"
    problems = problems_of(make_project(tmp_path, register=schema))
    assert {(p.code, p.message) for p in problems} == {
        ("schema.wrong_type", f"expected text, got {n}; put it in quotes to make it text")
        for n in ("1.0", "2.0")
    }


def test_infinity_is_out_of_range(tmp_path: Path) -> None:
    config = CONFIG + "evidence:\n  timeout_seconds: .inf\n"
    [problem] = problems_of(make_project(tmp_path, config=config))
    assert (problem.code, problem.message) == ("schema.out_of_range", "must be a finite number")


def test_error_codes_match_the_cli_doc() -> None:
    doc = (Path(__file__).parents[1] / "docs" / "cli.md").read_text()
    section = doc.split("## Error codes", 1)[1]
    documented = set(re.findall(r"^\| `([a-z_.]+)` \|", section, flags=re.M))
    assert documented == CODES


def test_usage_error_exits_2() -> None:
    result = runner.invoke(app, ["schema", "show", "--json"])
    assert result.exit_code == Exit.USAGE == 2


def test_json_keeps_unicode_readable(tmp_path: Path) -> None:
    make_project(tmp_path, config=CONFIG.replace("name: things", "name: 日本の登録簿"))
    result = runner.invoke(app, ["schema", "check", "-p", str(tmp_path), "--json"])
    assert '"project": "日本の登録簿"' in result.output


# The schema-file keys of a field, from docs/formats.md. `show --json` uses exactly
# these, so renaming a model attribute can't silently change the agent contract.
FORMAT_FIELD_KEYS = {
    "type",
    "description",
    "required",
    "unique",
    "vocab",
    "to",
    "max_len",
    "checkable",
    "derived",
    "headers",
}


def test_schema_show_json_uses_the_format_keys() -> None:
    seen: set[str] = set()
    for table in ("licences", "frameworks", "releases"):
        result = runner.invoke(app, ["schema", "show", table, "-p", str(EXAMPLE), "--json"])
        data = json.loads(result.output)["data"]
        assert set(data) == {"table", "label", "description", "id_pattern", "name_field", "fields"}
        for field in data["fields"].values():
            seen |= set(field)
    assert seen == FORMAT_FIELD_KEYS


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("required: true,", "requried: true,", "unknown key; did you mean 'required'?"),
        ("type: text,", "type: txt,", "did you mean 'text'? It must be one of 'text', 'longtext'"),
        (
            "name_field: name",
            "name_field: nmae",
            "name_field 'nmae' is not a field; did you mean 'name'?",
        ),
        (
            "label: Things",
            "label: Things\n    descripton: x",
            "unknown key; did you mean 'description'?",
        ),
    ],
)
def test_near_misses_are_suggested(tmp_path: Path, old: str, new: str, message: str) -> None:
    [problem] = problems_of(make_project(tmp_path, register=SCHEMA.replace(old, new)))
    assert problem.message.startswith(message), problem.message


def test_near_miss_in_the_config_is_suggested(tmp_path: Path) -> None:
    [problem] = problems_of(make_project(tmp_path, config=CONFIG + "evidence:\n  timeout: 5\n"))
    assert problem.message == "unknown key; did you mean 'timeout_seconds'?"


def test_near_miss_link_target_is_suggested(tmp_path: Path) -> None:
    schema = SCHEMA + "      other: {type: link, to: thing, description: Another thing.}\n"
    [problem] = problems_of(make_project(tmp_path, register=schema))
    assert problem.message.endswith("doesn't exist; did you mean 'things'?")


def test_schema_show_suggests_a_near_miss() -> None:
    result = runner.invoke(app, ["schema", "show", "release", "-p", str(EXAMPLE)])
    assert result.stderr.startswith("no table 'release'; did you mean 'releases'?")


@pytest.mark.usefixtures("each_parser")
@pytest.mark.parametrize(
    ("old", "new", "hint"),
    [
        ("    label: Things", "\tlabel: Things", "; indent with spaces, not tabs"),
        (
            "description: Things to test",
            "description: Note: things to test",
            "put the value in quotes",
        ),
    ],
    ids=["tab", "colon"],
)
def test_common_yaml_mistakes_get_a_hint(tmp_path: Path, old: str, new: str, hint: str) -> None:
    [problem] = problems_of(make_project(tmp_path, register=SCHEMA.replace(old, new)))
    assert problem.code == "schema.yaml"
    assert problem.message.endswith(hint), problem.message


def test_a_quoted_number_says_to_remove_the_quotes(tmp_path: Path) -> None:
    schema = SCHEMA.replace(
        "type: text, required: true", "type: text, max_len: '40', required: 'true'"
    )
    messages = sorted(p.message for p in problems_of(make_project(tmp_path, register=schema)))
    assert messages == [
        "expected a whole number, got '40'; remove the quotes",
        "expected true or false, got 'true'; remove the quotes",
    ]


@pytest.mark.parametrize("text", ["", "# only a comment\n"])
def test_an_empty_file_says_so(tmp_path: Path, text: str) -> None:
    [problem] = problems_of(make_project(tmp_path, register=text))
    assert (problem.code, problem.line, problem.message) == ("schema.empty", 1, "the file is empty")


def test_people_see_paths_relative_to_the_working_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(tmp_path, register=SCHEMA.replace("name_field: name", "name_field: title"))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["schema", "check"])
    assert (
        result.stderr
        == "schema/register.yaml:7: tables.things.name_field: name_field 'title' is not a field\n"
    )
    as_json = runner.invoke(app, ["schema", "check", "--json"])
    assert json.loads(as_json.output)["errors"][0]["file"] == str(
        tmp_path / "schema" / "register.yaml"
    )


def test_one_table_reads_as_singular(tmp_path: Path) -> None:
    result = runner.invoke(app, ["schema", "check", "-p", str(make_project(tmp_path))])
    assert result.output == "things: schema OK, 1 table in 1 schema file\n"


@pytest.mark.parametrize("name", MODELS)
def test_published_json_schema_is_current(name: str) -> None:
    assert (HERE / name).read_text(encoding="utf-8") == render(MODELS[name]), (
        "Regenerate with: uv run python -m watchbook.schema.jsonschema"
    )


def test_fixture_project_is_valid(tmp_path: Path) -> None:
    # Guards the invalid fixtures: each differs from this valid base in one way.
    assert load_project(make_project(tmp_path)).config.name == "things"


def test_example_copy_loads_from_any_folder(tmp_path: Path) -> None:
    shutil.copytree(EXAMPLE / "schema", tmp_path / "schema")
    shutil.copy(EXAMPLE / "watchbook.yaml", tmp_path)
    assert list(load_project(tmp_path).schema.tables) == ["licences", "frameworks", "releases"]


# Values a careless edit or an agent might leave in a schema.
MUTATION_VALUES = [
    "yes",
    "on",
    "1.0",
    "2",
    "null",
    "[]",
    "{}",
    '""',
    "true",
    "~",
    "f{n:03}",
    "F{n:010}",
    "[a, a]",
    "[a, 'b, c']",
    "!!python/name:os.system",
    "*nope",
    "日本",
    "- x",
    "{type: text}",
    "2026-11-19",
    "'Sheet:1'",
    "x" * 40,
]


def _mutate(text: str, rng: random.Random) -> str:
    lines = text.splitlines()
    for _ in range(rng.randint(1, 3)):
        i = rng.randrange(len(lines))
        match rng.randrange(5):
            case 0:
                del lines[i]
            case 1:
                lines.insert(i, lines[i])
            case 2 if ":" in lines[i]:
                lines[i] = f"{lines[i].split(':', 1)[0]}: {rng.choice(MUTATION_VALUES)}"
            case 3:
                lines[i] = " " * rng.choice([0, 1, 2, 4]) + lines[i].lstrip()
            case _:
                lines = lines[: rng.randrange(1, len(lines) + 1)]
        if not lines:
            break
    return "\n".join(lines) + "\n"


@pytest.mark.usefixtures("each_parser")
def test_mutated_schemas_only_ever_give_located_listed_problems(tmp_path: Path) -> None:
    """A seeded fuzz: 200 random edits of the example schema never crash the loader.

    Every failure is a SchemaError whose problems use listed codes and point at a
    line inside the file.
    """
    rng = random.Random(20261119)
    original = (EXAMPLE / "schema" / "register.yaml").read_text()
    for n in range(200):
        root = tmp_path / str(n)
        root.mkdir()
        mutated = _mutate(original, rng)
        make_project(root, register=mutated)
        try:
            load_project(root)
        except SchemaError as error:
            length = max(1, len(mutated.splitlines()))
            for problem in error.problems:
                assert problem.code in CODES, (problem, mutated)
                assert 1 <= problem.line <= length, (problem, mutated)


def test_the_alias_limit_counts_only_what_aliases_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(schema_loader, "MAX_ALIAS_VALUES", 20)
    (tmp_path / "plain").mkdir()
    (tmp_path / "aliased").mkdir()
    many = SCHEMA + "".join(f"      f{n}: {{type: text, description: F.}}\n" for n in range(30))
    assert load_project(make_project(tmp_path / "plain", register=many))  # 90+ values, no aliases
    aliased = (
        SCHEMA
        + "lint:\n  banned: &b [{pattern: x, message: y}]\n"
        + "".join(f"x{n}: *b\n" for n in range(10))
    )
    [problem] = problems_of(make_project(tmp_path / "aliased", register=aliased))
    assert problem.message == "invalid YAML: aliases add more than 20 values to the file"


def test_a_default_on_one_text_field_leaves_the_others_required() -> None:
    # pydantic before 2.12 copied store's default onto every field sharing the
    # Text alias, so descriptions silently stopped being required.
    from watchbook.schema.models import FieldSpec as Spec
    from watchbook.schema.models import ProjectConfig as Config
    from watchbook.schema.models import Table as TableModel

    assert Spec.model_fields["description"].is_required()
    assert TableModel.model_fields["description"].is_required()
    assert TableModel.model_fields["label"].is_required()
    assert Config.model_fields["name"].is_required()
