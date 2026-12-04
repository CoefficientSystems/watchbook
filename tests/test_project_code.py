"""Importing code that watchbook.yaml names, from the project folder (schema/project_code.py)."""

import sys
from pathlib import Path

import pytest

from watchbook.schema.project_code import (
    ModuleHidden,
    import_reference,
    is_reference,
    project_on_path,
)


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("exporters", True),
        ("exporters:summary", True),
        ("pkg.site:make.page", True),
        ("exporters/site.py", False),
        ("site page", False),
        ("site:", False),
        (":export", False),
        ("site::export", False),
        ("1site", False),
        ("site:export[extra]", False),
    ],
)
def test_is_reference(text: str, ok: bool) -> None:
    assert is_reference(text) is ok


def test_imports_a_module_and_an_attribute_from_the_project_folder(tmp_path: Path) -> None:
    (tmp_path / "wb_here.py").write_text("VALUE = {'answer': 42}\n")
    path_before = list(sys.path)

    module = import_reference(tmp_path, "wb_here")
    value = import_reference(tmp_path, "wb_here:VALUE")

    assert vars(module)["VALUE"] is value
    assert value == {"answer": 42}
    assert sys.path == path_before


def test_a_dotted_attribute_and_a_package(tmp_path: Path) -> None:
    package = tmp_path / "wb_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "site.py").write_text("class Holder:\n    name = 'inner'\n")

    assert import_reference(tmp_path, "wb_pkg.site:Holder.name") == "inner"


def test_an_installed_module_can_be_named(tmp_path: Path) -> None:
    assert import_reference(tmp_path, "json:dumps") is __import__("json").dumps


@pytest.mark.parametrize(
    ("files", "reference", "error", "message"),
    [
        ({}, "wb_missing", ModuleNotFoundError, "No module named 'wb_missing'"),
        ({"wb_raises.py": "raise ValueError('boom')"}, "wb_raises", ValueError, "boom"),
        ({"wb_syntax.py": "def ("}, "wb_syntax", SyntaxError, ""),
        ({"wb_noattr.py": "x = 1"}, "wb_noattr:y", AttributeError, "has no attribute 'y'"),
        ({"wb_deep.py": "x = 1"}, "wb_deep:x.y", AttributeError, "has no attribute 'y'"),
    ],
)
def test_failures_are_the_imports_own_and_restore_the_path(
    tmp_path: Path, files: dict[str, str], reference: str, error: type[Exception], message: str
) -> None:
    for name, source in files.items():
        (tmp_path / name).write_text(source)
    path_before = list(sys.path)

    with pytest.raises(error) as caught:
        import_reference(tmp_path, reference)

    assert message in str(caught.value)
    assert sys.path == path_before


def test_the_project_folder_is_on_the_path_only_inside_the_block(tmp_path: Path) -> None:
    (tmp_path / "wb_late.py").write_text("WORD = 'late'\n")
    path_before = list(sys.path)

    with project_on_path(tmp_path):
        assert sys.path[0] == str(tmp_path)
        assert __import__("wb_late").WORD == "late"

    assert sys.path == path_before


def test_a_project_file_hidden_by_a_module_already_loaded_is_refused(tmp_path: Path) -> None:
    # 'json' is loaded already, so 'import json' never reads the project's json.py.
    (tmp_path / "json.py").write_text("def export(project, store, out): ...\n")

    with pytest.raises(ModuleHidden, match="the project's 'json' is hidden by the module"):
        import_reference(tmp_path, "json:export")


def test_the_same_name_from_a_second_project_is_refused(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    for folder in (first, second):
        folder.mkdir()
        (folder / "wb_twice.py").write_text(f"WHERE = {folder.name!r}\n")
    assert import_reference(first, "wb_twice:WHERE") == "one"

    with pytest.raises(ModuleHidden, match="hidden by the module of the same name"):
        import_reference(second, "wb_twice:WHERE")
