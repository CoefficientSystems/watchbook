"""Exporter plug-ins: found by name, run with a read-only store, and failing loudly (ADR 14).

A test exporter is found both ways: by ``export.exporters`` in watchbook.yaml
and by an installed package's ``watchbook.exporters`` entry point. The package
is real as far as importlib.metadata can tell: a ``.dist-info`` folder with an
``entry_points.txt`` on ``sys.path``, so nothing is mocked and nothing is
fetched.
"""

import inspect
import json
import shutil
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest
from openpyxl import load_workbook
from typer.testing import CliRunner

from watchbook.cli import app
from watchbook.cli.output import Exit
from watchbook.io import xlsx_export
from watchbook.io.exporters import Exporter
from watchbook.schema import load_project, read_yaml
from watchbook.schema.codes import CODES
from watchbook.store import StoreReader, open_store
from watchbook.store.interface import StoreState
from watchbook.store.reader import ReadOnlyStore

runner = CliRunner()
EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"

# A plug-in that lists every record ID, to a file or, for 'folder', into OUT/index.html.
LISTING = """
from pathlib import Path

from watchbook.io.exporters import Exported


class Listing:
    def __init__(self, folder: bool = False) -> None:
        self.folder = folder

    def export(self, project, store, out: Path) -> Exported:
        rids = sorted(record.rid for table in project.schema.tables
                      for record in store.list_records(table))
        target = out
        if self.folder:
            out.mkdir(exist_ok=True)
            target = out / "index.html"
        target.write_text("\\n".join(rids) + "\\n")
        return Exported(file=target, records={"all": len(rids)}, warnings=["a warning"])


listing = Listing()
folder = Listing(folder=True)
"""


def copy_example(folder: Path) -> Path:
    """A copy of the example project with no store and no exporters of its own."""
    ignore = shutil.ignore_patterns("data", "fixtures", "*.xlsx", "__pycache__")
    shutil.copytree(EXAMPLE, folder, ignore=ignore)
    set_export(folder, exporters={})
    return folder


def seeded_example(folder: Path, *, without: tuple[str, str] | None = None) -> Path:
    """A seeded copy of the example project; ``without`` (ID, field) leaves one value out.

    The seed import keeps a record that breaks the schema (formats.md, Seed import),
    so a required value can be missing from a real register.
    """
    folder = copy_example(folder)
    project = load_project(folder)
    records = []
    for table, spec in project.schema.tables.items():
        for row in read_yaml(EXAMPLE / "records" / f"{table}.yaml").data:
            rid = row.pop("id")
            stored = {name: value for name, value in row.items() if not spec.fields[name].derived}
            if without is not None and without[0] == rid:
                del stored[without[1]]
            records.append((table, rid, stored))
    store = open_store(project, create=True)
    store.seed_records(records, actor="test")
    store.close()
    return folder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A seeded copy of the example project, with no exporters of its own."""
    return seeded_example(tmp_path / "frameworks")


def dump(root: Path) -> StoreState:
    store = open_store(load_project(root))
    try:
        return store.dump()
    finally:
        store.close()


def set_export(
    root: Path, *, exporters: dict[str, str], default: str = "xlsx", snapshot: bool = True
) -> None:
    """Rewrite the export section, the last in the example's watchbook.yaml."""
    config = root / "watchbook.yaml"
    head = config.read_text().split("\nexport:\n")[0]
    lines = [f"  default: {default}", f"  snapshot_after_export: {str(snapshot).lower()}"]
    if exporters:
        lines.append("  exporters:")
        lines += [f"    {name}: {reference}" for name, reference in exporters.items()]
    config.write_text(head + "\nexport:\n" + "\n".join(lines) + "\n")


def install(
    site: Path,
    monkeypatch: pytest.MonkeyPatch,
    package: str,
    entries: dict[str, str],
    modules: dict[str, str],
) -> None:
    """Install ``package`` into ``site`` as importlib.metadata sees it, with these entry points."""
    site.mkdir(exist_ok=True)
    # As a wheel names it: the name normalised with underscores, then the version.
    dist_info = site / f"{package.replace('-', '_')}-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {package}\nVersion: 1.0\n")
    listed = "".join(f"{name} = {value}\n" for name, value in entries.items())
    (dist_info / "entry_points.txt").write_text(f"[watchbook.exporters]\n{listed}")
    for name, source in modules.items():
        (site / f"{name}.py").write_text(dedent(source))
    monkeypatch.syspath_prepend(str(site))


def run_json(root: Path, *args: str) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(app, ["export", *args, "-p", str(root), "--json"])
    payload = json.loads(result.stdout)
    for error in payload["errors"]:
        assert error["code"] in CODES
    return result.exit_code, payload


def error_of(payload: dict[str, Any]) -> tuple[str, str]:
    [error] = payload["errors"]
    return error["code"], error["message"]


# Found both ways


def test_an_exporter_named_in_the_config_runs(root: Path, tmp_path: Path) -> None:
    (root / "wb_listing.py").write_text(LISTING)
    set_export(root, exporters={"listing": "wb_listing:listing"})
    out = tmp_path / "ids.txt"
    path_before = list(sys.path)

    code, payload = run_json(root, str(out), "--exporter", "listing")

    assert code == Exit.OK, payload
    assert payload["data"] == {
        "exporter": "listing",
        "file": str(out),
        "records": {"all": 22},
        "warnings": ["a warning"],
        "snapshot": str(root / "snapshot"),
    }
    assert out.read_text().splitlines()[:2] == ["F001", "F002"]
    assert (root / "snapshot" / "snapshot.yaml").is_file()
    assert sys.path == path_before


def test_an_exporter_from_an_installed_package_runs(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(
        tmp_path / "site",
        monkeypatch,
        "wb-listing-package",
        {"listing": "wb_pkg_listing:listing"},
        {"wb_pkg_listing": LISTING},
    )
    out = tmp_path / "ids.txt"

    code, payload = run_json(root, str(out), "--exporter", "listing")

    assert code == Exit.OK, payload
    assert (payload["data"]["exporter"], payload["data"]["records"]) == ("listing", {"all": 22})
    assert out.is_file()


def test_a_module_with_an_export_function_is_an_exporter(root: Path, tmp_path: Path) -> None:
    source = """
        from watchbook.io.exporters import Exported

        def export(project, store, out):
            out.write_text("hello")
            return Exported(file=out, records={}, warnings=[])
    """
    (root / "wb_module_exporter.py").write_text(dedent(source))
    set_export(root, exporters={"hello": "wb_module_exporter"})

    code, payload = run_json(root, str(tmp_path / "hello.txt"), "--exporter", "hello")

    assert code == Exit.OK, payload
    assert (tmp_path / "hello.txt").read_text() == "hello"


def test_a_folder_exporter_reports_what_it_wrote(root: Path, tmp_path: Path) -> None:
    (root / "wb_listing.py").write_text(LISTING)
    set_export(root, exporters={"page": "wb_listing:folder"})
    out = tmp_path / "site"

    code, payload = run_json(root, str(out), "--exporter", "page")

    assert code == Exit.OK, payload
    assert payload["data"]["file"] == str(out / "index.html")
    assert (out / "index.html").read_text().startswith("F001\n")


# Choosing the exporter


@pytest.mark.parametrize(
    ("default", "flag", "ran"),
    [
        ("listing", None, "listing"),  # export.default names a plug-in
        ("xlsx", "listing", "listing"),  # --exporter overrides the default
        ("listing", "xlsx", "xlsx"),  # ... either way
    ],
)
def test_export_default_and_the_flag(
    root: Path, tmp_path: Path, default: str, flag: str | None, ran: str
) -> None:
    (root / "wb_listing.py").write_text(LISTING)
    set_export(root, exporters={"listing": "wb_listing:listing"}, default=default)
    flags = ["--exporter", flag] if flag else []

    code, payload = run_json(root, str(tmp_path / "out.xlsx"), *flags)

    assert code == Exit.OK, payload
    assert payload["data"]["exporter"] == ran
    is_workbook = (tmp_path / "out.xlsx").read_bytes().startswith(b"PK")
    assert is_workbook == (ran == "xlsx")


def test_an_unknown_name_lists_the_names_there_are(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "wb_listing.py").write_text(LISTING)
    set_export(root, exporters={"listing": "wb_listing:listing"})
    install(tmp_path / "site", monkeypatch, "wb-page", {"wb-page": "wb_page:page"}, {})

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "listin")

    assert code == Exit.ERROR
    error, message = error_of(payload)
    assert error == "export.unknown"
    assert "no exporter 'listin'; did you mean 'listing'?" in message
    # The machine running the tests may have other plug-ins installed, so only
    # the names this test made are checked for.
    listed = message.split("exporters are: ")[1].split(". ")[0].split(", ")
    assert {"listing", "xlsx", "wb-page"} <= set(listed)
    assert listed == sorted(listed)
    assert not (tmp_path / "out").exists()


def test_an_unknown_default_is_found_before_the_store_is_opened(tmp_path: Path) -> None:
    folder = copy_example(tmp_path / "frameworks")  # no store at all
    set_export(folder, exporters={}, default="nowhere")

    code, payload = run_json(folder, str(tmp_path / "out"))

    assert (code, error_of(payload)[0]) == (Exit.ERROR, "export.unknown")


# Names defined twice


def test_a_name_in_the_config_and_a_package_is_a_duplicate(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "wb_listing.py").write_text(LISTING)
    set_export(root, exporters={"listing": "wb_listing:listing"})
    install(tmp_path / "site", monkeypatch, "wb-other", {"listing": "wb_other:listing"}, {})

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "listing")

    assert code == Exit.ERROR
    error, message = error_of(payload)
    assert error == "export.duplicate"
    assert "export.exporters in watchbook.yaml (wb_listing:listing)" in message
    assert "the package wb-other (wb_other:listing)" in message


def test_a_name_two_packages_register_is_a_duplicate(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path / "site", monkeypatch, "wb-one", {"page": "wb_one:page"}, {})
    install(tmp_path / "site", monkeypatch, "wb-two", {"page": "wb_two:page"}, {})

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "page")

    assert (code, error_of(payload)[0]) == (Exit.ERROR, "export.duplicate")


def test_a_package_registering_xlsx_stops_a_plain_export(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path / "site", monkeypatch, "wb-greedy", {"xlsx": "wb_greedy:xlsx"}, {})

    code, payload = run_json(root, str(tmp_path / "out.xlsx"))

    assert code == Exit.ERROR
    error, message = error_of(payload)
    assert error == "export.duplicate"
    assert "built in" in message
    assert not (tmp_path / "out.xlsx").exists()


def test_a_clash_on_another_name_doesnt_matter(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path / "site", monkeypatch, "wb-one", {"page": "wb_one:page"}, {})
    install(tmp_path / "site", monkeypatch, "wb-two", {"page": "wb_two:page"}, {})

    code, _ = run_json(root, str(tmp_path / "out.xlsx"))

    assert code == Exit.OK


# Plug-ins that can't be loaded, or aren't exporters


@pytest.mark.parametrize(
    ("source", "reference", "message"),
    [
        (None, "wb_absent:listing", "ModuleNotFoundError: No module named 'wb_absent'"),
        ("raise RuntimeError('broken on import')", "wb_bad", "RuntimeError: broken on import"),
        ("x = 1", "wb_bad:listing", "AttributeError: module 'wb_bad' has no attribute"),
        ("class Page:\n    def export(self, project, store, out): ...", "wb_bad:Page", "a class"),
        ("page = object()", "wb_bad:page", "has no export method"),
        ("class P:\n    export = 'text'\npage = P()", "wb_bad:page", "has no export method"),
    ],
)
def test_a_plugin_that_isnt_an_exporter(
    root: Path, tmp_path: Path, source: str | None, reference: str, message: str
) -> None:
    if source is not None:
        (root / "wb_bad.py").write_text(source)
    set_export(root, exporters={"bad": reference})

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "bad")

    assert code == Exit.ERROR
    error, text = error_of(payload)
    assert error == "export.plugin"
    assert text.startswith(f"exporter 'bad', export.exporters in watchbook.yaml ({reference})")
    assert message in text


def test_an_entry_point_that_wont_load(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path / "site", monkeypatch, "wb-broken", {"page": "wb_nowhere:page"}, {})

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "page")

    assert code == Exit.ERROR
    error, message = error_of(payload)
    assert error == "export.plugin"
    assert "the package wb-broken (wb_nowhere:page): ModuleNotFoundError" in message


# Exporters that fail


def failing(root: Path, body: str) -> None:
    source = f"""
        from watchbook.io.exporters import Exported, ExportFailed, ExportInvalid
        from watchbook.core import Violation
        from watchbook.store import StoreBusy

        def export(project, store, out):
            {body}
    """
    (root / "wb_failing.py").write_text(dedent(source))
    set_export(root, exporters={"failing": "wb_failing"})


@pytest.mark.parametrize(
    ("body", "exit_code", "code", "message"),
    [
        ("raise ValueError('no room')", Exit.ERROR, "export.failed", "ValueError: no room"),
        ("return None", Exit.ERROR, "export.failed", "returned NoneType, not an Exported"),
        ("return {'file': str(out)}", Exit.ERROR, "export.failed", "returned dict"),
        ("raise ExportFailed('export.io', 'no such folder')", Exit.ERROR, "export.io", "no such"),
        ("raise ExportFailed('made.up', 'mine')", Exit.ERROR, "export.failed", "mine"),
        ("raise StoreBusy('locked')", Exit.ERROR, "store.busy", "locked"),
        ("store.update_record", Exit.ERROR, "export.failed", "AttributeError"),
    ],
)
def test_a_failing_exporter_reports_a_code_and_writes_no_snapshot(
    root: Path, tmp_path: Path, body: str, exit_code: int, code: str, message: str
) -> None:
    failing(root, body + "\n            return Exported(file=out, records={}, warnings=[])")

    result_code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "failing")

    assert result_code == exit_code
    error, text = error_of(payload)
    assert error == code
    assert message in text
    assert not (root / "snapshot").exists()


def test_the_failure_says_where_in_the_plugin(root: Path, tmp_path: Path) -> None:
    failing(root, "raise ValueError('no room')")

    _, payload = run_json(root, str(tmp_path / "out"), "--exporter", "failing")

    assert error_of(payload)[1].endswith(f"(at {root / 'wb_failing.py'}:7)")


def test_an_exporter_cant_write_the_register(root: Path, tmp_path: Path) -> None:
    failing(root, "store.update_record('F001', {'name': 'Changed'}, expected_version=1)")
    before = dump(root)

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "failing")

    assert code == Exit.ERROR
    assert (
        "AttributeError: 'ReadOnlyStore' object has no attribute 'update_record'"
        in (error_of(payload)[1])
    )
    assert dump(root) == before


def test_an_exporter_can_report_values_it_cant_hold(root: Path, tmp_path: Path) -> None:
    failing(
        root,
        "raise ExportInvalid([Violation('export.cell', 'too long', 'F001', 'summary')])",
    )

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "failing")

    assert code == Exit.DATA_INVALID
    [error] = payload["errors"]
    assert (error["code"], error["rid"], error["field"]) == ("export.cell", "F001", "summary")


def test_for_people_a_failure_is_one_line_on_stderr(root: Path, tmp_path: Path) -> None:
    failing(root, "raise ValueError('no room')")

    args = ["export", str(tmp_path / "out"), "--exporter", "failing", "-p", str(root)]
    result = runner.invoke(app, args)

    assert result.exit_code == Exit.ERROR
    assert result.stderr.startswith("exporter 'failing' failed: ValueError: no room (at ")
    assert result.stdout == ""


# The protocol


def test_the_read_only_store_offers_exactly_the_readers_methods() -> None:
    def methods(cls: type) -> set[str]:
        return {name for name, _ in inspect.getmembers(cls) if not name.startswith("_")}

    assert (
        methods(ReadOnlyStore)
        == methods(StoreReader)
        == {
            "get",
            "list_records",
            "search",
            "dump",
        }
    )


def test_the_built_in_xlsx_is_an_exporter() -> None:
    built_in: Exporter = xlsx_export  # pyright checks the module against the protocol here
    assert built_in.export is xlsx_export.write_workbook


# The worked example in docs/exporters.md


@pytest.fixture
def example(root: Path) -> Path:
    set_export(root, exporters={"licence-summary": "licence_summary"})
    shutil.copy(EXAMPLE / "template.xlsx", root / "template.xlsx")  # copy_example skips *.xlsx
    return root


def test_the_example_fills_its_template(example: Path, tmp_path: Path) -> None:
    out = tmp_path / "summary.xlsx"

    code, payload = run_json(example, str(out), "--exporter", "licence-summary")

    assert code == Exit.OK, payload
    assert payload["data"]["records"] == {"frameworks": 8}
    sheet = load_workbook(out)["Licence summary"]
    template = load_workbook(EXAMPLE / "template.xlsx")["Licence summary"]
    assert [[cell.value for cell in row] for row in sheet.iter_rows(max_row=3)] == [
        [cell.value for cell in row] for row in template.iter_rows(max_row=3)
    ]
    assert sheet["A1"].font.bold and sheet["A3"].fill.start_color.rgb == "00DDE4EE"
    assert "A1:C1" in {str(merged) for merged in sheet.merged_cells.ranges}
    licence = 'BSD 3-Clause "New" or "Revised" License'
    assert [cell.value for cell in sheet[4]] == ["Django", licence, "yes"]
    assert sheet.max_row == 3 + 8


def test_the_example_without_its_template_writes_nothing(example: Path, tmp_path: Path) -> None:
    (example / "template.xlsx").unlink()
    out = tmp_path / "summary.xlsx"

    code, payload = run_json(example, str(out), "--exporter", "licence-summary")

    assert code == Exit.ERROR
    error, message = error_of(payload)
    assert (error, message) == ("export.io", f"there is no template at {example / 'template.xlsx'}")
    assert not out.exists()
    assert [path.name for path in tmp_path.iterdir()] == ["frameworks"]


def test_the_example_project_registers_the_example() -> None:
    assert load_project(EXAMPLE).config.export.exporters == {"licence-summary": "licence_summary"}


def test_the_docs_show_the_examples_code() -> None:
    docs = (EXAMPLE.parents[1] / "docs" / "exporters.md").read_text()
    shown = docs.split("without its docstring:\n\n```python\n")[1].split("\n```")[0]
    assert shown in (EXAMPLE / "licence_summary.py").read_text(), (
        "docs/exporters.md shows licence_summary.py out of date: copy the code from its imports on"
    )


# Found in review


def test_an_exporter_can_import_its_own_modules_while_it_runs(root: Path, tmp_path: Path) -> None:
    (root / "wb_sibling_helper.py").write_text("WORD = 'from a sibling'\n")
    source = """
        from watchbook.io.exporters import Exported

        def export(project, store, out):
            import wb_sibling_helper  # imported only now, not when the exporter loaded

            out.write_text(wb_sibling_helper.WORD)
            return Exported(file=out, records={}, warnings=[])
    """
    (root / "wb_sibling_exporter.py").write_text(dedent(source))
    set_export(root, exporters={"sibling": "wb_sibling_exporter"})
    path_before = list(sys.path)

    code, payload = run_json(root, str(tmp_path / "out.txt"), "--exporter", "sibling")

    assert code == Exit.OK, payload
    assert (tmp_path / "out.txt").read_text() == "from a sibling"
    assert sys.path == path_before


@pytest.mark.parametrize(
    "raised",
    [
        "ExportFailed('schema.invalid', 'a code from another command')",
        "ExportInvalid([Violation('record.lint', 'a lint code', 'F001', 'summary')])",
    ],
)
def test_an_exporter_may_report_only_the_export_codes(
    root: Path, tmp_path: Path, raised: str
) -> None:
    failing(root, f"raise {raised}")

    code, payload = run_json(root, str(tmp_path / "out"), "--exporter", "failing")

    assert code == Exit.ERROR
    error, message = error_of(payload)
    assert error == "export.failed"
    assert "only export.io and export.cell" in message


def test_a_failure_inside_a_library_points_at_the_plugins_own_line(
    root: Path, tmp_path: Path
) -> None:
    failing(root, "import json; json.loads('not json')")

    _, payload = run_json(root, str(tmp_path / "out"), "--exporter", "failing")

    error, message = error_of(payload)
    assert error == "export.failed"
    assert "JSONDecodeError" in message
    # The plug-in's own line, never json's, whose line changes between Python versions.
    assert message.endswith(f"(at {root / 'wb_failing.py'}:7)")


def test_the_example_warns_about_a_framework_with_no_licence(tmp_path: Path) -> None:
    folder = seeded_example(tmp_path / "frameworks", without=("F001", "licence"))
    set_export(folder, exporters={"licence-summary": "licence_summary"})
    shutil.copy(EXAMPLE / "template.xlsx", folder / "template.xlsx")
    out = tmp_path / "summary.xlsx"

    code, payload = run_json(folder, str(out), "--exporter", "licence-summary")

    assert code == Exit.OK, payload
    assert payload["data"]["warnings"] == ["F001 has no licence"]
    assert [cell.value for cell in load_workbook(out)["Licence summary"][4]] == [
        "Django",
        None,
        None,
    ]
