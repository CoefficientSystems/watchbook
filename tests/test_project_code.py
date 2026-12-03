"""Importing code that watchbook.yaml names, from the project folder (schema/project_code.py)."""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from watchbook.schema.project_code import ProjectCodeError, import_reference, is_reference


@pytest.fixture(autouse=True)
def forget_project_modules(tmp_path: Path) -> Iterator[None]:
    """Drop modules imported from this test's folder: Python keeps one module per name."""
    yield
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if file and Path(file).is_relative_to(tmp_path):
            del sys.modules[name]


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
    ("files", "reference", "message"),
    [
        ({}, "wb_missing", "can't import 'wb_missing': ModuleNotFoundError"),
        ({"wb_raises.py": "raise ValueError('boom')"}, "wb_raises", "ValueError: boom"),
        ({"wb_syntax.py": "def ("}, "wb_syntax", "can't import 'wb_syntax': SyntaxError"),
        ({"wb_noattr.py": "x = 1"}, "wb_noattr:y", "'wb_noattr' has no 'y'"),
        ({"wb_deep.py": "x = 1"}, "wb_deep:x.y", "'wb_deep' has no 'x.y'"),
    ],
)
def test_failures_say_what_and_restore_the_path(
    tmp_path: Path, files: dict[str, str], reference: str, message: str
) -> None:
    for name, source in files.items():
        (tmp_path / name).write_text(source)
    path_before = list(sys.path)

    with pytest.raises(ProjectCodeError) as caught:
        import_reference(tmp_path, reference)

    assert message in str(caught.value)
    assert sys.path == path_before


def test_a_project_file_hidden_by_a_module_already_loaded_is_refused(tmp_path: Path) -> None:
    # 'json' is loaded already, so 'import json' never reads the project's json.py.
    (tmp_path / "json.py").write_text("def export(project, store, out): ...\n")

    with pytest.raises(ProjectCodeError, match="the project's 'json' is hidden by the module"):
        import_reference(tmp_path, "json:export")


def test_the_same_name_from_a_second_project_is_refused(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    for folder in (first, second):
        folder.mkdir()
        (folder / "wb_twice.py").write_text(f"WHERE = {folder.name!r}\n")
    assert import_reference(first, "wb_twice:WHERE") == "one"

    with pytest.raises(ProjectCodeError, match="hidden by the module of the same name"):
        import_reference(second, "wb_twice:WHERE")
