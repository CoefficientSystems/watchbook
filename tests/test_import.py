"""The XLSX seed import (WB-17): reading a workbook into seed records.

The example workbook must import to exactly the example's records, and a messy
workbook must give a clear report: what didn't map, and every problem at once
with its sheet, row and header. Workbooks are built here with openpyxl, so no
binary fixture hides what a test is about.
"""

import datetime
import getpass
import json
import re
import shutil
import time
import zipfile
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font
from typer.testing import CliRunner, Result

from watchbook.cli import app, importer
from watchbook.cli.output import Exit
from watchbook.io.xlsx_import import (
    Column,
    ImportFailed,
    ImportInvalid,
    WorkbookImport,
    check_records,
    read_workbook,
)
from watchbook.schema import Project, load_project, read_yaml
from watchbook.schema.codes import CODES
from watchbook.store import RegisterNotEmpty, StoreError, open_store
from watchbook.store.sql import SqlStore

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
PROJECT = load_project(EXAMPLE)

Rows = Sequence[Sequence[Any]]

LICENCES: Rows = [
    ["ID", "Licence", "SPDX ID", "Permissive"],
    ["L001", "MIT License", "MIT", True],
    ["L002", "Apache License 2.0", "Apache-2.0", True],
]
FRAMEWORKS: Rows = [
    ["ID", "Framework", "Licence", "Built on", "Tags", "First PyPI release"],
    ["F001", "FastAPI", "MIT License", "Starlette", "api, async", datetime.datetime(2018, 12, 8)],
    ["F002", "Starlette", "L002", None, "async", "2018-06-25"],
]


def build(path: Path, sheets: dict[str, Rows], merged: dict[str, list[str]] | None = None) -> Path:
    """Write a workbook with one sheet per entry, rows as given."""
    workbook = Workbook()
    workbook.remove(workbook.active)  # pyright: ignore[reportArgumentType]
    for title, rows in sheets.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(list(row))
        for cells in (merged or {}).get(title, []):
            sheet.merge_cells(cells)
    workbook.save(path)
    return path


def read(path: Path, project: Project = PROJECT, **options: Any) -> WorkbookImport:
    return read_workbook(project, path, **options)


def problems(path: Path, project: Project = PROJECT, **options: Any) -> set[tuple[str, int, str]]:
    with pytest.raises(ImportInvalid) as caught:
        read(path, project, **options)
    for problem in caught.value.problems:
        assert problem.file == path.absolute()
        assert problem.message
    return {(p.code, p.line, p.path) for p in caught.value.problems}


def data(result: WorkbookImport) -> dict[str, dict[str, Any]]:
    return {rid: values for _, rid, values in result.records}


# The example


def test_the_example_workbook_imports_to_the_example_records() -> None:
    result = read(EXAMPLE / "frameworks.xlsx")

    expected: dict[str, dict[str, Any]] = {}
    for table in PROJECT.schema.tables:
        for row in read_yaml(EXAMPLE / "records" / f"{table}.yaml").data:
            # The YAML 1.2 core schema reads dates as text, as the store keeps them.
            expected[row.pop("id")] = row
    assert data(result) == expected
    assert result.counts == {"licences": 4, "frameworks": 8, "releases": 10}
    assert [table for table, _, _ in result.records] == sorted(
        (t for t, _, _ in result.records), key=list(PROJECT.schema.tables).index
    )
    assert result.skipped_columns == [Column("Frameworks", "E", "Licence class", "derived")]
    assert (result.unmapped_sheets, result.missing_tables) == ([], [])
    assert result.trimmed_cells == 0


# Finding sheets, headers and columns


def test_columns_map_by_header_text_wherever_they_are(tmp_path: Path) -> None:
    path = build(
        tmp_path / "messy.xlsx",
        {
            "licences": [
                ["Exported from the old tracker"],
                [],
                ["spdx id", "Notes to self", "id", "LICENCE", None, "Permissive"],
                ["MIT", "check this", " L001", "MIT License  ", None, True],
                [],
                ["Apache-2.0", None, "L002", "Apache License 2.0", "stray", False],
            ],
            "FRAMEWORKS": [
                [],
                [],
                ["Framework name", "ID", "licence"],
                ["Flask", "F001", "L002"],
            ],
            "Scratch": [["anything"]],
        },
        merged={"licences": ["A1:C1"]},
    )

    result = read(path, header_row=3)

    assert data(result) == {
        "L001": {"spdx_id": "MIT", "name": "MIT License", "permissive": True},
        "L002": {"spdx_id": "Apache-2.0", "name": "Apache License 2.0", "permissive": False},
        "F001": {"name": "Flask", "licence": "L002"},
    }
    assert result.sheets == {"licences": "licences", "frameworks": "FRAMEWORKS"}
    assert result.missing_tables == ["releases"]
    assert result.unmapped_sheets == ["Scratch"]
    assert result.skipped_columns == [
        Column("licences", "B", "Notes to self", "unmapped"),
        Column("licences", "E", "", "unmapped"),
    ]
    assert result.trimmed_cells == 2


def test_a_sheet_stretched_to_the_last_column_reads_quickly(tmp_path: Path) -> None:
    # One styled, empty cell in column XFD makes the sheet 16384 columns wide.
    # Visiting every position created a cell at each: 10 rows took over 30 s.
    rows = [LICENCES[0], *[[f"L{n:03}", f"Licence {n}", f"X{n}", True] for n in range(1, 301)]]
    path = build(tmp_path / "w.xlsx", {"Licences": rows})
    workbook = load_workbook(path)
    sheet = workbook["Licences"]
    sheet["XFD1"].font = Font(bold=True)
    sheet["XFD5"] = "stray"
    workbook.save(path)

    started = time.perf_counter()
    result = read(path)

    assert time.perf_counter() - started < 10
    assert len(result.records) == 300
    # The stray value under a blank header is still reported, at the last column.
    assert result.skipped_columns == [Column("Licences", "XFD", "", "unmapped")]


@pytest.mark.parametrize(
    ("creator", "unmapped"),
    [
        ("Watchbook", ["Notes"]),
        ("someone", ["about", "LISTS", "Notes"]),
        (None, ["about", "LISTS", "Notes"]),
    ],
)
def test_the_exports_own_sheets_are_unmapped_only_in_other_workbooks(
    tmp_path: Path, creator: str | None, unmapped: list[str]
) -> None:
    sheets = {"about": [["Project", "x"]], "Licences": LICENCES, "LISTS": [["a"]], "Notes": [[]]}
    path = build(tmp_path / "w.xlsx", sheets)
    workbook = load_workbook(path)
    workbook.properties.creator = creator
    workbook.save(path)

    assert read(path).unmapped_sheets == unmapped


def test_a_named_sheet_replaces_the_label(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": LICENCES, "licences 2026": LICENCES[:2]})

    result = read(path, sheets={"licences": "LICENCES 2026"})

    assert result.sheets == {"licences": "licences 2026"}
    assert result.unmapped_sheets == ["Licences"]
    assert list(data(result)) == ["L001"]


@pytest.mark.parametrize(
    ("sheets", "code", "message"),
    [
        ({"licence": "Licences"}, "schema.unknown_table", "did you mean 'licences'"),
        ({"licences": "Licenses"}, "import.sheet", "no sheet named 'Licenses'"),
        ({"frameworks": "Licences"}, "import.sheet", "both be read from the sheet 'Licences'"),
    ],
    ids=["unknown table", "missing sheet", "two tables on one sheet"],
)
def test_a_wrong_sheet_option_is_refused(
    tmp_path: Path, sheets: dict[str, str], code: str, message: str
) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": LICENCES})

    with pytest.raises(ImportFailed, match=message) as caught:
        read(path, sheets=sheets)

    assert caught.value.code == code
    assert not isinstance(caught.value, ImportInvalid)


@pytest.mark.parametrize("content", [None, b"not a workbook", b"PK\x03\x04 broken zip"])
def test_a_file_that_isnt_xlsx_is_refused(tmp_path: Path, content: bytes | None) -> None:
    path = tmp_path / "w.xlsx"
    if content is not None:
        path.write_bytes(content)

    with pytest.raises(ImportFailed, match="can't read") as caught:
        read(path)

    assert caught.value.code == "import.unreadable"


def damaged(path: Path) -> Path:
    """A copy of the example workbook whose first sheet's XML is cut short."""
    with zipfile.ZipFile(EXAMPLE / "frameworks.xlsx") as source, zipfile.ZipFile(path, "w") as copy:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                content = content[: len(content) // 2]
            copy.writestr(item, content)
    return path


def test_a_damaged_sheet_inside_the_zip_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ImportFailed, match="can't read") as caught:
        read(damaged(tmp_path / "w.xlsx"))

    assert caught.value.code == "import.unreadable"


def with_chart(path: Path, title: str) -> Path:
    """A workbook with a Licences sheet and a chart sheet named ``title``."""
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Licences"
    for row in LICENCES:
        sheet.append(list(row))
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=4, min_row=1, max_row=3))
    workbook.create_chartsheet(title).add_chart(chart)
    workbook.save(path)
    return path


def test_a_chart_sheet_named_with_sheet_is_refused(tmp_path: Path) -> None:
    path = with_chart(tmp_path / "w.xlsx", "Summary")

    with pytest.raises(ImportFailed, match="'Summary' is a chart sheet") as caught:
        read(path, sheets={"frameworks": "Summary"})

    assert caught.value.code == "import.sheet"


def test_a_chart_sheet_is_named_as_one_when_nothing_else_matches(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Scratch"
    sheet.append(["a"])
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=1, min_row=1, max_row=1))
    workbook.create_chartsheet("Licences").add_chart(chart)
    workbook.save(tmp_path / "w.xlsx")

    with pytest.raises(ImportFailed) as caught:
        read(tmp_path / "w.xlsx")

    message = str(caught.value)
    assert "it has 'Scratch' ('Licences' is a chart sheet, with no rows)" in message
    assert "'Licences' is a chart sheet" in message


def test_a_chart_sheet_with_a_tables_label_counts_as_no_sheet(tmp_path: Path) -> None:
    # As for any table without a sheet: it gets no records, and the import goes on.
    result = read(with_chart(tmp_path / "w.xlsx", "Frameworks"))

    assert list(data(result)) == ["L001", "L002"]
    assert "frameworks" in result.missing_tables
    assert result.unmapped_sheets == ["Frameworks"]


def test_a_chart_sheet_no_table_reads_is_left_alone(tmp_path: Path) -> None:
    result = read(with_chart(tmp_path / "w.xlsx", "Chart"))

    assert list(data(result)) == ["L001", "L002"]
    assert result.unmapped_sheets == ["Chart"]


def test_a_missing_id_column_suggests_the_header_meant(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": [["IDs", "Licence"], ["L001", "MIT"]]})

    with pytest.raises(ImportInvalid, match="no column has the header 'ID'; did you mean 'IDs'"):
        read(path)


def test_a_missing_id_column_lists_the_headers_when_none_is_close(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": [["Key", "Licence"], ["L001", "MIT"]]})

    with pytest.raises(ImportInvalid, match="the headers in row 1 are 'Key', 'Licence'"):
        read(path)


def test_header_problems_are_reported_per_sheet(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [["Licence", "SPDX ID"], ["MIT License", "MIT"]],
            "Frameworks": [
                ["ID", "Framework", "Framework name", "id"],
                ["F001", "Flask", "Flask", "F009"],
            ],
            "Releases": [[], ["R0001"]],
        },
    )

    assert problems(path) == {
        ("import.header", 1, "Licences"),
        ("import.header", 1, "Frameworks.Framework name"),
        ("import.header", 1, "Frameworks.id"),
        ("import.header", 1, "Releases"),
    }


def test_a_workbook_with_no_records_is_refused(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": [LICENCES[0], [], [None, "  "]]})

    assert problems(path) == {("import.empty", 1, "")}


def test_an_empty_workbook_is_reported_at_its_header_row(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": [[], [], LICENCES[0]]})

    assert problems(path, header_row=3) == {("import.empty", 3, "")}


def test_a_workbook_with_no_sheet_named_after_a_table_says_so(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licence list": LICENCES})

    with pytest.raises(ImportFailed) as caught:
        read(path)

    assert caught.value.code == "import.sheet"
    message = str(caught.value)
    assert "it has 'Licence list'" in message
    assert "'Licences', 'Frameworks', 'Releases'" in message
    assert "--sheet TABLE=SHEET" in message


# Cells


def test_cells_convert_only_when_nothing_is_lost(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [
                ["ID", "Licence", "SPDX ID", "Permissive"],
                ["L001", "MIT License", "MIT", True],
                ["L002", 2.0, "Apache-2.0", "Yes"],
                ["L003", "=B2", "#N/A", 1],
            ],
            "Releases": [
                ["ID", "Framework", "Version", "Released", "Notes"],
                ["R0001", "F001", 6.1, datetime.datetime(2025, 12, 3, 14, 30), "fine"],
                ["R0002", "F001", "6.10", datetime.date(2025, 12, 3), None],
            ],
            "Frameworks": [
                ["ID", "Framework", "Tags", "Built on"],
                ["F001", "Django", "api,,async", "F001,"],
            ],
        },
    )

    assert problems(path) == {
        ("import.cell", 3, "Licences.Licence"),  # a number in a text field
        ("import.cell", 3, "Licences.Permissive"),  # "Yes" in a TRUE/FALSE field
        ("import.cell", 4, "Licences.Licence"),  # a formula
        ("import.cell", 4, "Licences.SPDX ID"),  # an Excel error
        ("import.cell", 4, "Licences.Permissive"),  # 1 isn't TRUE
        ("import.cell", 2, "Releases.Version"),  # 6.1 may have been 6.10
        ("import.cell", 2, "Releases.Released"),  # a date with a time
        ("import.cell", 2, "Frameworks.Tags"),  # an empty item
        ("import.cell", 2, "Frameworks.Built on"),
    }


def test_dates_and_lists_take_the_stored_shape(tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Licences": LICENCES, "Frameworks": FRAMEWORKS})

    result = read(path)

    assert data(result)["F001"] == {
        "name": "FastAPI",
        "licence": "L001",
        "built_on": ["F002"],
        "tags": ["api", "async"],
        "first_pypi_release": "2018-12-08",
    }
    # Text in a date field is kept as written; check_records flags a form that isn't a day.
    assert data(result)["F002"]["first_pypi_release"] == "2018-06-25"
    assert "built_on" not in data(result)["F002"]


def test_cell_problems_say_how_to_fix_them(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [["ID", "Licence", "Permissive"], ["L001", 6.1, "TRUE"]],
            "Releases": [["ID", "Framework", "Released"], ["R0001", "F001", 45994]],
            "Frameworks": [["ID", "Framework"], ["F001", "Django"]],
        },
    )

    with pytest.raises(ImportInvalid) as caught:
        read(path)

    found = {p.path: p.message for p in caught.value.problems}
    assert found == {
        "Licences.Licence": "expected text, found the number 6.1; "
        "format the column as text and type the value again",
        "Licences.Permissive": "expected TRUE or FALSE, found the text 'TRUE'; "
        "enter TRUE or FALSE as a value, not as text",
        "Releases.Released": "expected a date, found the number 45994; format the column as a date",
    }


def test_a_time_in_a_date_column_says_it_is_a_time(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Releases": [["ID", "Framework", "Released"], ["R0001", "F001", datetime.time(10, 0)]],
            "Frameworks": [["ID", "Framework"], ["F001", "Django"]],
        },
    )

    with pytest.raises(ImportInvalid, match="found the time 10:00:00; enter the day, not a time"):
        read(path)


def test_the_workbook_is_only_loaded_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A normal load holds every cell: about 140 MB at 20,000 rows, only to list merges.
    from watchbook.io import xlsx_import

    loads: list[bool] = []
    real = xlsx_import.load_workbook

    def spy(path: Path, **options: Any) -> Any:
        loads.append(options.get("read_only", False))
        return real(path, **options)

    monkeypatch.setattr(xlsx_import, "load_workbook", spy)
    rows = [*LICENCES, ["L003", "MIT No Attribution", "MIT-0", None]]
    path = build(tmp_path / "w.xlsx", {"Licences": rows}, merged={"Licences": ["D3:D4"]})

    assert problems(path) == {("import.cell", 3, "Licences.Permissive")}
    assert loads == [True]


def test_merged_ranges_are_found_in_the_right_sheet(tmp_path: Path) -> None:
    # Sheets are reordered after they are made, so a sheet's file name no longer
    # follows its position: the ranges must come from the workbook's own index.
    path = build(
        tmp_path / "w.xlsx",
        {
            "Scratch": [["a", "b"], ["c", "d"]],
            "Licences": [*LICENCES, ["L003", "MIT No Attribution", "MIT-0", None]],
        },
        merged={"Scratch": ["A1:B2"], "Licences": ["C3:C4"]},
    )
    workbook = load_workbook(path)
    workbook.move_sheet("Licences", offset=-1)
    workbook.save(path)

    assert problems(path) == {("import.cell", 3, "Licences.SPDX ID")}


def rewritten(source: Path, path: Path, change: Any) -> Path:
    """A copy of ``source`` with each zip part passed through ``change(name, bytes)``.

    ``change`` returns the new bytes, None to drop the part, or a (name, bytes)
    pair to move it.
    """
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(path, "w") as copy:
        for item in original.infolist():
            out = change(item.filename, original.read(item.filename))
            if out is None:
                continue
            name, content = out if isinstance(out, tuple) else (item.filename, out)
            copy.writestr(name, content, compress_type=zipfile.ZIP_DEFLATED)
    return path


def with_notes(tmp_path: Path) -> Path:
    return build(tmp_path / "base.xlsx", {"Licences": LICENCES, "Notes": [["a"]]})


@pytest.mark.filterwarnings("ignore:File contains an invalid specification")
def test_a_broken_entry_for_a_sheet_nobody_reads_is_ignored(tmp_path: Path) -> None:
    # openpyxl skips a <sheet> with no r:id; so does the import, unless it reads it.
    def drop_notes_rid(name: str, content: bytes) -> bytes:
        if name == "xl/workbook.xml":
            content = re.sub(rb'(<sheet [^>]*name="Notes"[^>]*?) r:id="[^"]*"', rb"\1", content)
        return content

    path = rewritten(with_notes(tmp_path), tmp_path / "w.xlsx", drop_notes_rid)

    assert list(data(read(path))) == ["L001", "L002"]


def test_the_workbook_part_is_found_without_an_office_document_relationship(
    tmp_path: Path,
) -> None:
    # openpyxl finds the workbook through [Content_Types].xml as well.
    def drop_office_document(name: str, content: bytes) -> bytes:
        if name == "_rels/.rels":
            content = re.sub(rb"<Relationship [^>]*officeDocument[^>]*/>", b"", content)
        return content

    path = rewritten(with_notes(tmp_path), tmp_path / "w.xlsx", drop_office_document)

    assert list(data(read(path))) == ["L001", "L002"]


def test_a_workbook_part_outside_xl_is_followed(tmp_path: Path) -> None:
    # Relationship targets may be relative, with "..", from wherever the workbook is.
    def move_workbook(name: str, content: bytes) -> Any:
        for old, new in [
            (b"/xl/workbook.xml", b"/book/workbook.xml"),
            (b"xl/workbook.xml", b"book/workbook.xml"),
        ]:
            content = content.replace(old, new)
        if name == "xl/workbook.xml":
            return "book/workbook.xml", content
        if name == "xl/_rels/workbook.xml.rels":
            content = re.sub(rb'Target="/?(?:xl/)?([^"]+)"', rb'Target="../xl/\1"', content)
            return "book/_rels/workbook.xml.rels", content
        return content

    rows = [*LICENCES, ["L003", "MIT No Attribution", "MIT-0", None]]
    base = build(tmp_path / "base.xlsx", {"Licences": rows}, merged={"Licences": ["D3:D4"]})
    path = rewritten(base, tmp_path / "w.xlsx", move_workbook)

    assert problems(path) == {("import.cell", 3, "Licences.Permissive")}


def test_a_damaged_compressed_part_is_unreadable(tmp_path: Path) -> None:
    base = build(tmp_path / "base.xlsx", {"Licences": LICENCES})
    # Rewrite the sheet as raw bytes that don't inflate, keeping its zip entry valid.
    with zipfile.ZipFile(base) as original, zipfile.ZipFile(tmp_path / "w.xlsx", "w") as copy:
        for item in original.infolist():
            content = original.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                info = zipfile.ZipInfo(item.filename)
                info.compress_type = zipfile.ZIP_DEFLATED
                copy.writestr(info, content)
            else:
                copy.writestr(item, content)
    damaged = bytearray((tmp_path / "w.xlsx").read_bytes())
    start = damaged.find(b"xl/worksheets/sheet1.xml") + len(b"xl/worksheets/sheet1.xml")
    damaged[start + 20 : start + 40] = b"\xff" * 20
    (tmp_path / "w.xlsx").write_bytes(bytes(damaged))

    with pytest.raises(ImportFailed) as caught:
        read(tmp_path / "w.xlsx")

    assert caught.value.code == "import.unreadable"


def test_merged_cells_in_columns_the_import_reads_are_refused(tmp_path: Path) -> None:
    rows = [*LICENCES, ["L003", "MIT No Attribution", "MIT-0", None]]
    path = build(tmp_path / "w.xlsx", {"Licences": rows}, merged={"Licences": ["D3:D4"]})

    assert problems(path) == {("import.cell", 3, "Licences.Permissive")}


def test_merged_cells_in_skipped_columns_are_skipped_with_them(tmp_path: Path) -> None:
    rows = [
        [*LICENCES[0], "Notes", None],
        [*LICENCES[1], "check this", None],
        [*LICENCES[2], None, None],
    ]
    merged = {"Licences": ["E2:F2"]}

    result = read(build(tmp_path / "ok.xlsx", {"Licences": rows}, merged=merged))

    assert list(data(result)) == ["L001", "L002"]
    # A merge that reaches into a column the import reads is still refused.
    reaching = {"Licences": ["D2:E2"]}
    assert problems(build(tmp_path / "bad.xlsx", {"Licences": rows}, merged=reaching)) == {
        ("import.cell", 2, "Licences.Permissive")
    }


# IDs


def test_bad_ids_are_reported_at_their_rows(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [*LICENCES, ["L001", "Again", "X", True]],
            "Frameworks": [
                ["ID", "Framework"],
                [None, "No ID"],
                ["F1", "Too short"],
                ["L009", "Wrong table"],
                [7, "A number"],
                ["=A2", "A formula"],
                ["F001", "Fine"],
            ],
        },
    )

    assert problems(path) == {
        ("import.id", 4, "Licences.ID"),
        ("import.id", 2, "Frameworks.ID"),
        ("import.id", 3, "Frameworks.ID"),
        ("import.id", 4, "Frameworks.ID"),
        ("import.id", 5, "Frameworks.ID"),
        ("import.id", 6, "Frameworks.ID"),
    }
    with pytest.raises(ImportInvalid, match="'L001' is already used at Licences row 2"):
        read(path)


# Links


def test_links_resolve_by_id_or_unique_name_in_any_order(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Frameworks": [
                ["ID", "Framework", "Licence", "Built on"],
                ["F001", "FastAPI", "MIT License", "Starlette, F001"],
                ["F002", "Starlette", "L002", None],
            ],
            "Licences": LICENCES,
        },
    )

    assert data(read(path))["F001"] == {
        "name": "FastAPI",
        "licence": "L001",
        "built_on": ["F002", "F001"],
    }


def flagged(result: WorkbookImport, project: Project = PROJECT) -> set[tuple[str, int, str]]:
    """What validation flags in an import, as (code, row, path), seeded as the CLI seeds."""
    with closing(SqlStore("sqlite://")) as store, store.transaction():
        store.seed_records(result.records, actor="test")
        return {
            (f.violation.code, f.line, f.path) for f in check_records(project.schema, result, store)
        }


def flag_messages(
    result: WorkbookImport, project: Project = PROJECT
) -> dict[tuple[str, int, str], list[str]]:
    """What validation flags, as (code, row, path) -> its messages in order."""
    found: dict[tuple[str, int, str], list[str]] = {}
    with closing(SqlStore("sqlite://")) as store, store.transaction():
        store.seed_records(result.records, actor="test")
        for flag in check_records(project.schema, result, store):
            key = (flag.violation.code, flag.line, flag.path)
            found.setdefault(key, []).append(flag.violation.message)
    return found


def test_an_id_that_is_also_another_records_name_is_refused(tmp_path: Path) -> None:
    # Kept as written, 'L001' would pass as L001's ID: a silent choice nothing could flag.
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [*LICENCES, ["L003", "L001", "Odd", True]],
            "Frameworks": [["ID", "Framework", "Licence"], ["F001", "Flask", "L001"]],
        },
    )

    with pytest.raises(ImportInvalid) as caught:
        read(path)

    [problem] = caught.value.problems
    assert (problem.code, problem.line, problem.path) == ("import.link", 2, "Frameworks.Licence")
    assert "ID of one record in Licences and the name of another (L003)" in problem.message


def test_a_clash_names_only_the_other_records(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [
                ["ID", "Licence", "SPDX ID", "Permissive"],
                ["L001", "L001", "A", True],
                ["L002", "L001", "B", True],
            ],
            "Frameworks": [["ID", "Framework", "Licence"], ["F001", "Django", "L001"]],
        },
    )

    with pytest.raises(ImportInvalid, match=r"the name of another \(L002\); write the ID"):
        read(path)


def test_links_that_match_no_record_are_imported_and_flagged(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": LICENCES,
            "Frameworks": [
                ["ID", "Framework", "Licence", "Built on"],
                ["F001", "Django", "MIT Licence", None],
                ["F002", "Flask", "L001", "Django, Djangoo"],
                ["F003", "Bottle", "L404", None],
            ],
        },
    )

    result = read(path)

    assert data(result)["F001"]["licence"] == "MIT Licence"
    assert data(result)["F002"]["built_on"] == ["F001", "Djangoo"]
    assert data(result)["F003"]["licence"] == "L404"
    links = {key: notes for key, notes in flag_messages(result).items() if key[0] == "record.link"}
    assert links == {
        ("record.link", 2, "Frameworks.Licence"): [
            "no record in Licences has the ID or name 'MIT Licence'; did you mean 'MIT License'?"
        ],
        ("record.link", 3, "Frameworks.Built on"): [
            "no record in Frameworks has the ID or name 'Djangoo'; did you mean 'Django'?"
        ],
        ("record.link", 4, "Frameworks.Licence"): [
            "no record in Licences has the ID or name 'L404'"
        ],
    }


def test_each_unresolved_value_in_a_cell_gets_its_own_note(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Frameworks": [
                ["ID", "Framework", "Built on"],
                ["F001", "Django", "Flsk, F001, Djangoo"],
                ["F002", "Flask", None],
                # A malformed value first, then a well-formed ID with no record, and back.
                ["F003", "Bottle", "Flsk, F999"],
                ["F004", "Falcon", "F999, Flsk"],
            ],
        },
    )

    found = flag_messages(read(path))

    flsk = "no record in Frameworks has the ID or name 'Flsk'; did you mean 'Flask'?"
    f999 = "no record in Frameworks has the ID or name 'F999'"
    assert found[("record.link", 2, "Frameworks.Built on")] == [
        flsk,
        "no record in Frameworks has the ID or name 'Djangoo'; did you mean 'Django'?",
    ]
    assert found[("record.link", 4, "Frameworks.Built on")] == [flsk, f999]
    assert found[("record.link", 5, "Frameworks.Built on")] == [f999, flsk]


def test_a_name_two_records_share_is_imported_and_flagged(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [*LICENCES, ["L003", "MIT License", "MIT-0", True]],
            "Frameworks": [["ID", "Framework", "Licence"], ["F001", "Flask", "MIT License"]],
        },
    )

    result = read(path)

    assert data(result)["F001"]["licence"] == "MIT License"
    assert {
        ("record.link", 2, "Frameworks.Licence"),
        ("record.unique", 2, "Licences.Licence"),
        ("record.unique", 4, "Licences.Licence"),
    } <= flagged(result)
    assert flag_messages(result)[("record.link", 2, "Frameworks.Licence")] == [
        "2 records in Licences are named 'MIT License' (L001, L003); write the ID instead"
    ]


def test_links_by_name_are_flagged_when_the_name_field_isnt_unique(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    shutil.copytree(EXAMPLE, folder, ignore=shutil.ignore_patterns("data", "fixtures", "*.xlsx"))
    schema_file = folder / "schema" / "register.yaml"
    schema = yaml.safe_load(schema_file.read_text())
    schema["tables"]["frameworks"]["fields"]["name"]["unique"] = False
    schema_file.write_text(yaml.safe_dump(schema, sort_keys=False))
    project = load_project(folder)
    path = build(
        tmp_path / "w.xlsx",
        {
            "Frameworks": [["ID", "Framework"], ["F001", "Django"]],
            "Releases": [["ID", "Framework"], ["R0001", "F001"], ["R0002", "Django"]],
        },
    )

    result = read(path, project)

    assert data(result)["R0002"]["framework"] == "Django"
    assert flag_messages(result, project)[("record.link", 3, "Releases.Framework")] == [
        "no record in Frameworks has the ID 'Django'; names aren't accepted, since its 'name' "
        "isn't unique"
    ]


# Values that convert but break the schema


def test_values_that_break_the_schema_are_flagged_at_their_cells(tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {
            "Licences": [
                ["ID", "Licence", "SPDX ID", "Permissive"],
                ["L001", "MIT License", "MIT", True],
                ["L002", "Two\nlines", "**X**", None],
            ],
            "Frameworks": [
                ["ID", "Framework", "Licence", "Status", "First PyPI release", "Repository"],
                ["F001", "Django", "L001", "alive", "next spring", "http://example.org"],
            ],
        },
    )

    found = flagged(read(path))

    assert {
        ("record.line_break", 3, "Licences.Licence"),
        ("record.lint", 3, "Licences.SPDX ID"),
        ("record.required", 3, "Licences.Permissive"),
        ("record.vocab", 2, "Frameworks.Status"),
        ("record.date", 2, "Frameworks.First PyPI release"),
        ("record.url", 2, "Frameworks.Repository"),
        # A required field with no column in the sheet is placed at the sheet.
        ("record.required", 2, "Frameworks"),
    } <= found


def test_the_example_workbook_has_nothing_to_flag() -> None:
    assert flagged(read(EXAMPLE / "frameworks.xlsx")) == set()


# The command


runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the example project with no store, run by a known OS user."""
    folder = tmp_path / "project"
    shutil.copytree(EXAMPLE, folder, ignore=shutil.ignore_patterns("data", "fixtures"))
    monkeypatch.setattr(getpass, "getuser", lambda: "tester")
    return folder


def run(project: Path, *args: str) -> Result:
    return runner.invoke(app, ["import", *args, "-p", str(project)])


def run_json(project: Path, *args: str) -> tuple[int, dict[str, Any]]:
    result = run(project, *args, "--json")
    payload = json.loads(result.stdout)
    for error in payload["errors"]:
        assert error["code"] in CODES
    return result.exit_code, payload


def store_file(project: Path) -> Path:
    return project / "data" / "watchbook.db"


def test_import_seeds_the_register_as_one_event(project: Path) -> None:
    code, payload = run_json(project, str(project / "frameworks.xlsx"))

    assert code == Exit.OK
    assert payload["ok"] is True
    assert payload["data"]["records"] == {"licences": 4, "frameworks": 8, "releases": 10}
    assert payload["data"]["dry_run"] is False
    assert payload["data"]["skipped_columns"] == [
        {"sheet": "Frameworks", "column": "E", "header": "Licence class", "reason": "derived"}
    ]
    store = open_store(load_project(project))
    try:
        [event] = store.list_events()
        assert (event.op, event.actor) == ("seed", "tester")
        django = store.get("F001")
        assert django is not None
        assert django.data["first_pypi_release"] == "2010-05-17"
    finally:
        store.close()


def test_the_seed_names_the_configured_reviewer(project: Path) -> None:
    config = project / "watchbook.yaml"
    config.write_text(config.read_text().replace("reviewer: null", "reviewer: Chen"))

    assert run(project, str(project / "frameworks.xlsx")).exit_code == Exit.OK

    store = open_store(load_project(project))
    assert [e.actor for e in store.list_events()] == ["Chen"]
    store.close()


def test_without_a_reviewer_nothing_is_written(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_user() -> str:
        raise OSError("no user")

    monkeypatch.setattr(getpass, "getuser", no_user)

    code, payload = run_json(project, str(project / "frameworks.xlsx"))

    assert code == Exit.ERROR
    assert [e["code"] for e in payload["errors"]] == ["project.no_reviewer"]
    assert not store_file(project).exists()


def test_a_dry_run_reports_without_making_a_store(project: Path) -> None:
    result = run(project, str(project / "frameworks.xlsx"), "--dry-run")

    assert result.exit_code == Exit.OK
    assert result.stdout.splitlines() == [
        "Would import 22 records from frameworks.xlsx: licences 4, frameworks 8, releases 10",
        "Skipped column Frameworks!E ('Licence class'): derived, so computed on read",
    ]
    assert not store_file(project).exists()


def test_a_second_import_is_refused_and_points_at_replace(project: Path) -> None:
    workbook = str(project / "frameworks.xlsx")
    assert run(project, workbook).exit_code == Exit.OK

    code, payload = run_json(project, workbook)

    assert code == Exit.ERROR
    [error] = payload["errors"]
    assert error["code"] == "store.not_empty"
    assert "--replace" in error["message"]


def test_replace_swaps_a_seed_nobody_has_built_on(project: Path, tmp_path: Path) -> None:
    assert run(project, str(project / "frameworks.xlsx")).exit_code == Exit.OK
    smaller = build(tmp_path / "w.xlsx", {"Licences": LICENCES})

    code, payload = run_json(project, str(smaller), "--replace")

    assert code == Exit.OK
    assert payload["data"]["records"] == {"licences": 2}
    store = open_store(load_project(project))
    assert [r.rid for r in store.list_records("licences")] == ["L001", "L002"]
    assert store.list_records("frameworks") == []
    assert len(store.list_events()) == 1
    store.close()


def test_replace_is_refused_once_the_seed_has_been_built_on(project: Path) -> None:
    workbook = str(project / "frameworks.xlsx")
    assert run(project, workbook).exit_code == Exit.OK
    store = open_store(load_project(project))
    licence = store.get("L001")
    assert licence is not None
    store.update_record(
        "L001", {**licence.data, "permissive": False}, expected_version=1, actor="x"
    )
    store.close()

    code, payload = run_json(project, workbook, "--replace")

    assert code == Exit.ERROR
    [error] = payload["errors"]
    assert error["code"] == "store.not_empty"
    assert "--replace" not in error["message"]


def test_replace_on_an_empty_register_just_seeds(project: Path) -> None:
    assert run(project, str(project / "frameworks.xlsx"), "--replace").exit_code == Exit.OK


def test_problems_exit_4_with_their_rows_and_write_nothing(project: Path, tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {"Licences": [*LICENCES, ["L003", 2.0, "X", True], ["L001", "Again", "Y", True]]},
    )

    code, payload = run_json(project, str(path))

    assert code == Exit.DATA_INVALID
    assert [(e["code"], e["file"], e["line"], e["path"]) for e in payload["errors"]] == [
        ("import.cell", str(path), 4, "Licences.Licence"),
        ("import.id", str(path), 5, "Licences.ID"),
    ]
    assert not store_file(project).exists()


def test_problems_read_as_file_row_path_for_people(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "w.xlsx", {"Licences": [*LICENCES, ["L003", 2.0, "X", True]]})

    result = run(project, "w.xlsx")

    assert result.exit_code == Exit.DATA_INVALID
    assert result.stderr.startswith("w.xlsx:4: Licences.Licence: expected text, found the number")


def test_the_report_lists_what_didnt_map(project: Path, tmp_path: Path) -> None:
    path = build(
        tmp_path / "w.xlsx",
        {"Licences": [[*LICENCES[0], "Notes"], [*LICENCES[1], " x "]], "Scratch": [["a"]]},
    )

    result = run(project, str(path), "--dry-run")

    assert result.exit_code == Exit.OK
    assert result.stdout.splitlines() == [
        "Would import 1 record from w.xlsx: licences 1",
        "Skipped column Licences!E ('Notes'): no field",
        "Ignored sheet 'Scratch': no table reads it",
        "No sheet for table frameworks: it gets no records",
        "No sheet for table releases: it gets no records",
    ]


def test_sheet_and_header_row_options(project: Path, tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", {"Old licences": [[], *LICENCES]})

    code, payload = run_json(
        project, str(path), "--sheet", "licences=old licences", "--header-row", "2", "--dry-run"
    )

    assert code == Exit.OK
    assert payload["data"]["sheets"] == {"licences": "Old licences"}


@pytest.mark.parametrize(
    "args",
    [
        ["--sheet", "licences"],
        ["--sheet", "=Licences"],
        ["--sheet", "licences=A", "--sheet", "licences=B"],
        ["--header-row", "0"],
    ],
)
def test_malformed_options_are_usage_errors(project: Path, args: list[str]) -> None:
    result = run(project, str(project / "frameworks.xlsx"), *args)

    assert result.exit_code == Exit.USAGE


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["missing.xlsx"], "import.unreadable"),
        (["frameworks.xlsx", "--sheet", "licences=Nope"], "import.sheet"),
        (["frameworks.xlsx", "--sheet", "licence=Licences"], "schema.unknown_table"),
        (["frameworks.xlsx", "--sheet", "licences=Frameworks"], "import.sheet"),
    ],
)
def test_a_workbook_that_cant_be_read_exits_1(project: Path, args: list[str], code: str) -> None:
    exit_code, payload = run_json(project, str(project / args[0]), *args[1:])

    assert exit_code == Exit.ERROR
    assert [e["code"] for e in payload["errors"]] == [code]
    assert not store_file(project).exists()


def test_help_describes_every_key_of_the_json_data(project: Path) -> None:
    _, payload = run_json(project, str(project / "frameworks.xlsx"), "--dry-run")
    help_text = " ".join(runner.invoke(app, ["import", "--help"]).output.split())

    missing = [key for key in payload["data"] if key not in help_text]
    assert missing == [], f"describe these in import_command's docstring: {missing}"
    for key in payload["data"]["skipped_columns"][0]:
        assert key in help_text
    for key in ("code", "message", "rid", "field", "severity", "value", "file", "line", "path"):
        assert key in help_text, f"describe lint's {key!r} in import_command's docstring"


FLAWED: dict[str, Rows] = {
    "Licences": [*LICENCES, ["L003", "No **Markdown**", "X", True]],
    "Frameworks": [
        ["ID", "Framework", "Licence", "Status"],
        ["F001", "Django", "L001", "alive"],
        # A valid-looking ID with no record: the one lookup the two stores could answer differently.
        ["F002", "Flask", "L404", "active"],
    ],
}


def test_flagged_values_are_imported_and_reported(project: Path, tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", FLAWED)

    code, payload = run_json(project, str(path))

    assert code == Exit.OK
    assert payload["ok"] is True
    assert payload["data"]["records"] == {"licences": 3, "frameworks": 2}
    vocab = next(item for item in payload["data"]["lint"] if item["code"] == "record.vocab")
    assert vocab == {
        "code": "record.vocab",
        "message": "'alive' isn't in the vocab; did you mean 'active'?",
        "rid": "F001",
        "field": "status",
        "severity": "error",
        "value": None,
        "file": str(path),
        "line": 2,
        "path": "Frameworks.Status",
    }
    store = open_store(load_project(project))
    framework = store.get("F001")
    store.close()
    assert framework is not None
    assert framework.data["status"] == "alive"


def test_a_dry_run_flags_the_same_values_without_a_store(project: Path, tmp_path: Path) -> None:
    path = build(tmp_path / "w.xlsx", FLAWED)

    _, dry = run_json(project, str(path), "--dry-run")
    assert not store_file(project).exists()
    _, real = run_json(project, str(path))

    assert dry["data"]["lint"] == real["data"]["lint"] != []
    links = [item for item in dry["data"]["lint"] if item["code"] == "record.link"]
    assert [item["rid"] for item in links] == ["F002"]


def test_flags_read_as_cell_lines_and_warnings_dont_count(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "w.xlsx", FLAWED)

    result = run(project, "w.xlsx", "--dry-run")

    assert result.exit_code == Exit.OK
    lines = result.stderr.splitlines()
    assert "w.xlsx:4: Licences.Licence: warning: No Markdown in cells" in lines
    assert any(line.startswith("w.xlsx:2: Frameworks.Status: 'alive'") for line in lines)
    # Every flag but the lint warning is an error, and only errors are counted.
    errors = [line for line in lines if "warning:" not in line]
    assert result.stdout.splitlines()[-1] == (
        f"Flagged {len(errors)} values that the schema doesn't accept, listed above; flagged "
        "values would be imported as they are. Fix them as you would after watchbook lint."
    )


def test_a_damaged_workbook_is_reported_in_the_json_envelope(project: Path) -> None:
    code, payload = run_json(project, str(damaged(project / "damaged.xlsx")))

    assert code == Exit.ERROR
    assert [error["code"] for error in payload["errors"]] == ["import.unreadable"]


def test_a_dry_run_refuses_a_register_with_records(project: Path) -> None:
    workbook = str(project / "frameworks.xlsx")
    assert run(project, workbook).exit_code == Exit.OK

    code, payload = run_json(project, workbook, "--dry-run")

    assert code == Exit.ERROR
    [error] = payload["errors"]
    assert error["code"] == "store.not_empty"
    assert "--replace" in error["message"]


def test_a_dry_run_with_replace_says_what_it_cant_check(project: Path) -> None:
    workbook = str(project / "frameworks.xlsx")
    assert run(project, workbook).exit_code == Exit.OK

    result = run(project, workbook, "--dry-run", "--replace")

    assert result.exit_code == Exit.OK
    assert (
        "Not checked: whether the register's seed can be replaced; the import checks it"
        in result.stdout.splitlines()
    )


def test_a_dry_run_needs_someone_to_name_too(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_user() -> str:
        raise OSError("no user")

    monkeypatch.setattr(getpass, "getuser", no_user)

    code, payload = run_json(project, str(project / "frameworks.xlsx"), "--dry-run")

    assert code == Exit.ERROR
    assert [error["code"] for error in payload["errors"]] == ["project.no_reviewer"]
    assert not store_file(project).exists()


def _fail_the_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise StoreError("the disk is full")

    monkeypatch.setattr(SqlStore, "_seed", refuse)


def test_a_failed_first_seed_leaves_an_empty_store_to_import_into(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The store is left as watchbook init leaves it: empty, and ready to seed.
    workbook = str(project / "frameworks.xlsx")
    with monkeypatch.context() as patched:
        _fail_the_seed(patched)
        code, payload = run_json(project, workbook)
    assert code == Exit.ERROR
    assert [error["code"] for error in payload["errors"]] == ["store.error"]

    assert run(project, workbook).exit_code == Exit.OK


def test_an_import_that_fails_never_deletes_a_store_another_has_seeded(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Import B finds no store; meanwhile import A creates one and commits its seed;
    # then B's own seed is refused. A's register must still be there.
    loaded = load_project(project)
    workbook = read_workbook(loaded, project / "frameworks.xlsx")
    real_open = importer.open_store
    seeded_by_a = []

    def a_seeds_first(project: Project, **options: Any) -> Any:
        if not seeded_by_a:
            seeded_by_a.append(True)
            importer._seed(project, workbook, replace=False)
        return real_open(project, **options)

    monkeypatch.setattr(importer, "open_store", a_seeds_first)
    with pytest.raises(RegisterNotEmpty):
        importer._seed(loaded, workbook, replace=False)

    store = open_store(loaded)
    assert len(store.list_records("frameworks")) == 8
    store.close()


def test_a_failed_seed_leaves_a_store_that_was_there(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbook = str(project / "frameworks.xlsx")
    assert run(project, workbook).exit_code == Exit.OK
    _fail_the_seed(monkeypatch)

    code, _ = run_json(project, workbook, "--replace")

    assert code == Exit.ERROR
    store = open_store(load_project(project))
    assert len(store.list_records("frameworks")) == 8
    store.close()
