"""Read a spreadsheet into seed records: the first half of ``watchbook import``.

Each table is read from one sheet, found by its label or named with ``sheets``.
Headers map to fields by text (``Table.field_for_header``), never by column
letter, and the ID column is found by its ``ID`` header. Cells are converted to
the store's shape only where nothing is lost: an Excel date at midnight becomes
``YYYY-MM-DD``, text is trimmed and multi-value cells are split on commas.
Anything that would need a guess, such as a number in a text field, is a
problem naming its cell. Link cells may hold an ID or a unique name, and are
resolved to IDs against the records being imported; a link that matches no
record is kept as written, for validation to flag.

Every problem in the workbook is reported at once, and none is skipped: the
seed runs once, so a row left out could never be seeded later. Columns, sheets
and tables that don't map are reported rather than refused.

Values that convert but break the schema (vocab, required, unique, max_len,
URLs, links) are imported and flagged: ``check_records`` runs record validation
(watchbook.core) over the imported records and places each violation at its
row and column. The CLI seeds what ``read_workbook`` returns and calls
``check_records`` in the same transaction; nothing here writes to a store.
"""

import dataclasses
import datetime
import posixpath
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from xml.etree import ElementTree

from openpyxl import Workbook, load_workbook
from openpyxl.cell.read_only import EMPTY_CELL
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from openpyxl.worksheet.cell_range import CellRange

from watchbook.core import RecordReader, Violation, validate_records
from watchbook.schema import FieldSpec, Problem, Project, Schema, Table
from watchbook.schema.codes import ErrorCode
from watchbook.schema.models import (
    ID_HEADER,
    WORKBOOK_CREATOR,
    did_you_mean,
    is_reserved_sheet,
)
from watchbook.store.interface import JSON

# The row the headers are on when the caller doesn't say (docs/formats.md, Spreadsheets).
DEFAULT_HEADER_ROW = 1

type SeedRecord = tuple[str, str, dict[str, JSON]]
type SkipReason = Literal["unmapped", "derived"]


class ImportFailed(Exception):
    """The workbook, or a sheet in it, can't be read at all: a problem that isn't at a cell."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        self.code = code
        super().__init__(message)


class ImportInvalid(Exception):
    """The workbook's contents can't be imported. Holds every problem, each at its row."""

    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__("\n".join(str(problem) for problem in problems))


@dataclass(frozen=True)
class Column:
    """A column the import skipped, for the report."""

    sheet: str
    column: str
    """Its letter, such as ``F``."""
    header: str
    """As written; empty for a column with data but no header."""
    reason: SkipReason
    """``unmapped``: its header names no field. ``derived``: it holds a derived
    field, which is computed on read and never imported."""


@dataclass(frozen=True)
class WorkbookImport:
    """What a workbook holds, ready to seed, and what didn't map."""

    file: Path
    records: list[SeedRecord]
    """``(table, ID, data)`` in schema table order, then row order."""
    sheets: dict[str, str]
    """The sheet each table was read from."""
    missing_tables: list[str]
    """Tables with no sheet: they get no records."""
    unmapped_sheets: list[str]
    """Sheets no table was read from."""
    skipped_columns: list[Column]
    """Columns not imported, each with its reason, in sheet and column order."""
    trimmed_cells: int
    """Cells whose text had spaces at either end, removed on import."""
    rows: dict[str, tuple[str, int]]
    """Each record's sheet and row, to place what validation finds."""
    headers: dict[str, dict[str, str]]
    """Each table's field names to their column headers, as written."""
    link_notes: dict[tuple[int, str, str], str]
    """Why a link value didn't resolve, by (row, ``Sheet.Header``, the value):
    what record validation can't know when it flags the value."""

    @property
    def counts(self) -> dict[str, int]:
        """The number of records per table, in schema order."""
        counts: dict[str, int] = {}
        for table, _, _ in self.records:
            counts[table] = counts.get(table, 0) + 1
        return counts


def read_workbook(
    project: Project,
    path: Path,
    *,
    sheets: Mapping[str, str] | None = None,
    header_row: int = DEFAULT_HEADER_ROW,
) -> WorkbookImport:
    """Read ``path`` into seed records for ``project``'s schema.

    ``sheets`` maps a table name to the sheet to read it from, in place of the
    sheet named by its label. Raises ImportFailed if the file or a named sheet
    can't be read, and ImportInvalid listing every problem in the contents.
    """
    if header_row < 1:
        raise ValueError("header_row counts from 1")
    path = path.absolute()
    workbook = open_workbook(path)
    try:
        return _Reader(project.schema, path, header_row).read(workbook, sheets or {})
    finally:
        workbook.close()


def _merged_ranges(path: Path, titles: Iterable[str]) -> dict[str, list[CellRange]]:
    """The merged ranges of the sheets named ``titles``, read from the workbook's XML.

    Rows come from a read-only load, which doesn't report merges, and a normal
    load holds every cell (about 140 MB at 20,000 rows) just to list them. So
    each sheet's file is found through the workbook's own index, its package and
    workbook relationships (part of the XLSX format), and streamed for its
    <mergeCell ref="..."> entries alone.
    """
    wanted = list(titles)
    try:
        with zipfile.ZipFile(path) as archive:
            files = _sheet_files(archive, wanted)
            return {title: _merges_in(archive, files[title]) for title in wanted}
    except (OSError, zipfile.BadZipFile, zlib.error, KeyError, ValueError, SyntaxError) as error:
        raise ImportFailed("import.unreadable", f"can't read {path} as XLSX: {error}") from None


def _sheet_files(archive: zipfile.ZipFile, titles: list[str]) -> dict[str, str]:
    """The file in the archive of each sheet named in ``titles``.

    Only those sheets are looked up, so a broken entry for a sheet the import
    doesn't read is ignored, as openpyxl ignores it. Raises KeyError for a
    sheet the workbook's index doesn't lead to.
    """
    book = _workbook_part(archive)
    folder = posixpath.dirname(book)
    rels = _xml(archive, posixpath.join(folder, "_rels", posixpath.basename(book) + ".rels"))
    targets = {
        rel.get("Id"): _target(folder, rel.get("Target", ""))
        for rel in _named(rels, "Relationship")
    }
    found: dict[str, str] = {}
    for sheet in _named(_xml(archive, book), "sheet"):
        if (name := sheet.get("name", "")) not in titles:
            continue
        rid = next((value for key, value in sheet.attrib.items() if key.endswith("}id")), None)
        if rid in targets:
            found[name] = targets[rid]
    missing = [title for title in titles if title not in found]
    if missing:
        raise KeyError(f"the workbook's index doesn't lead to the sheet {missing[0]!r}")
    return found


def _workbook_part(archive: zipfile.ZipFile) -> str:
    """The workbook part: the package's officeDocument relationship, else the part
    [Content_Types].xml calls a workbook, which is how openpyxl finds it too."""
    if "_rels/.rels" in archive.namelist():
        for rel in _named(_xml(archive, "_rels/.rels"), "Relationship"):
            if rel.get("Type", "").endswith("/officeDocument"):
                return _target("", rel.get("Target", ""))
    for part in _named(_xml(archive, "[Content_Types].xml"), "Override"):
        kind = part.get("ContentType", "")
        if "sheet" in kind and kind.endswith(".main+xml"):
            return _target("", part.get("PartName", ""))
    raise KeyError("the package names no workbook part")


def _merges_in(archive: zipfile.ZipFile, member: str) -> list[CellRange]:
    """The merged ranges in one sheet's XML, streamed so its rows are never held."""
    ranges: list[CellRange] = []
    rows: ElementTree.Element | None = None
    with archive.open(member) as stream:
        for event, element in ElementTree.iterparse(stream, events=("start", "end")):
            name = _local(element.tag)
            if event == "start":
                if name == "sheetData":
                    rows = element
                continue
            if name == "row" and rows is not None:
                rows.remove(element)  # done with it: the parser would otherwise keep it
            elif name == "mergeCell" and (ref := element.get("ref")):
                ranges.append(CellRange(ref))
            elif name == "mergeCells":
                break  # a sheet has one <mergeCells>, and nothing after it is needed
    return ranges


def _xml(archive: zipfile.ZipFile, member: str) -> ElementTree.Element:
    return ElementTree.fromstring(archive.read(member))


def _named(root: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    """Every element called ``name``, whatever its namespace."""
    return [element for element in root.iter() if _local(element.tag) == name]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _target(folder: str, target: str) -> str:
    """A relationship's target as a path in the archive: absolute, or from ``folder``."""
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(folder, target))


def open_workbook(path: Path) -> Workbook:
    """Open an XLSX file to read, or raise ImportFailed with `import.unreadable`."""
    # Read-only: a normal load creates a cell for every position visited, so one
    # styled cell in the last column makes reading a few rows take minutes.
    # Formulas are read as formulas, not their cached values, so they can be refused:
    # a file saved by a script has no cached value, and the cell would read as empty.
    try:
        return load_workbook(path, read_only=True, data_only=False)
    # SyntaxError: a damaged part inside the zip. xml.etree's ParseError and lxml's
    # XMLSyntaxError, whichever parser openpyxl uses, both subclass it.
    except (
        OSError,
        zipfile.BadZipFile,
        zlib.error,  # a damaged compressed part
        InvalidFileException,
        KeyError,
        ValueError,
        SyntaxError,
    ) as error:
        raise ImportFailed("import.unreadable", f"can't read {path} as XLSX: {error}") from None


class _Cell(Protocol):
    """What the reader uses of a cell: openpyxl's read-only cells give both."""

    @property
    def value(self) -> Any: ...

    @property
    def data_type(self) -> str: ...


@dataclass
class _Sheet:
    """One table's sheet, mapped: which column holds the ID and which hold fields."""

    table: str
    title: str
    id_column: int | None = None
    fields: dict[int, str] = field(default_factory=dict)
    """Column number (from 1) to field name, for stored fields only."""
    headers: dict[int, str] = field(default_factory=dict)
    """Column number to its header text, as written."""
    skipped: list[tuple[int, Column]] = field(default_factory=list)
    """The sheet's skipped columns, by column number, reported in column order."""


@dataclass
class _Link:
    """A link cell's text, to resolve once every sheet is read."""

    record: dict[str, JSON]
    field: str
    tokens: list[str]
    many: bool
    to: str
    line: int
    path: str


class _Reader:
    def __init__(self, schema: Schema, path: Path, header_row: int) -> None:
        self.schema = schema
        self.path = path
        self.header_row = header_row
        self.merged: dict[str, list[CellRange]] = {}
        self.problems: list[Problem] = []
        self.skipped: list[Column] = []
        self.trimmed = 0
        self.links: list[_Link] = []
        # ID -> (sheet, row) where it was first seen, for duplicate IDs and the report.
        self.seen: dict[str, tuple[str, int]] = {}
        # Table -> field -> the header of its column.
        self.headers: dict[str, dict[str, str]] = {}
        self.link_notes: dict[tuple[int, str, str], str] = {}

    def problem(self, code: ErrorCode, message: str, line: int, path: str) -> None:
        self.problems.append(
            Problem(code=code, message=message, file=self.path, line=line, path=path)
        )

    def read(self, workbook: Workbook, overrides: Mapping[str, str]) -> WorkbookImport:
        chosen = self.choose_sheets(workbook, overrides)
        self.merged = _merged_ranges(self.path, chosen.values())
        records: list[SeedRecord] = []
        for table, sheet_name in chosen.items():
            sheet = cast(ReadOnlyWorksheet, workbook[sheet_name])
            # Rows as long as their own cells, not padded to the sheet's widest row.
            sheet.reset_dimensions()
            records.extend(self.read_sheet(table, sheet_name, sheet.iter_rows()))
        self.resolve_links(records)
        if not records and not self.problems:
            message = f"no row below the header row (row {self.header_row}) maps to a record"
            self.problem("import.empty", message, self.header_row, "")
        if self.problems:
            raise ImportInvalid(self.problems)
        used = set(chosen.values())
        # The export's own sheets are expected in a workbook it wrote, so they aren't
        # reported there; in anyone else's workbook they are sheets like any other.
        if workbook.properties.creator == WORKBOOK_CREATOR:
            used |= {name for name in workbook.sheetnames if is_reserved_sheet(name)}
        return WorkbookImport(
            file=self.path,
            records=records,
            sheets=chosen,
            missing_tables=[table for table in self.schema.tables if table not in chosen],
            unmapped_sheets=[name for name in workbook.sheetnames if name not in used],
            skipped_columns=self.skipped,
            trimmed_cells=self.trimmed,
            rows={rid: self.seen[rid] for _, rid, _ in records},
            headers=self.headers,
            link_notes=self.link_notes,
        )

    def choose_sheets(self, workbook: Workbook, overrides: Mapping[str, str]) -> dict[str, str]:
        """Each table's sheet: the one named for it, else the one named by its label.

        Sheet names are matched ignoring case, as Excel does.
        """
        by_folded = {name.casefold(): name for name in workbook.sheetnames}
        # A chart sheet has no rows. Matched by a label it counts as no sheet, as for
        # any table without one; named with --sheet it is refused.
        charts = {chart.title for chart in workbook.chartsheets}
        for table, sheet in overrides.items():
            if table not in self.schema.tables:
                message = f"no table named {table!r}" + did_you_mean(table, self.schema.tables)
                raise ImportFailed("schema.unknown_table", message)
            if (name := by_folded.get(sheet.casefold())) is None:
                message = f"{self.path} has no sheet named {sheet!r}" + did_you_mean(
                    sheet, workbook.sheetnames
                )
                raise ImportFailed("import.sheet", message)
            if name in charts:
                message = (
                    f"{name!r} is a chart sheet, which has no rows to read as "
                    f"{self.schema.tables[table].label}; name another with --sheet {table}=SHEET"
                )
                raise ImportFailed("import.sheet", message)
        chosen: dict[str, str] = {}
        for table, spec in self.schema.tables.items():
            wanted = overrides.get(table, spec.label)
            if (name := by_folded.get(wanted.casefold())) is not None and name not in charts:
                chosen[table] = name
        readers: dict[str, list[str]] = {}
        for table, name in chosen.items():
            readers.setdefault(name, []).append(table)
        for name, tables in readers.items():
            if len(tables) > 1:
                message = (
                    f"the tables {' and '.join(tables)} would both be read from the sheet "
                    f"{name!r}; name a different sheet for one with --sheet"
                )
                raise ImportFailed("import.sheet", message)
        if not chosen:
            found = ", ".join(repr(sheet.title) for sheet in workbook.worksheets)
            labels = ", ".join(repr(spec.label) for spec in self.schema.tables.values())
            folded = {spec.label.casefold() for spec in self.schema.tables.values()}
            named = [repr(chart) for chart in sorted(charts) if chart.casefold() in folded]
            note = f" ({', '.join(named)} is a chart sheet, with no rows)" if named else ""
            message = (
                f"no sheet in {self.path.name} is named after a table: it has {found}{note}, "
                f"and the tables' labels are {labels}; name a sheet with --sheet TABLE=SHEET"
            )
            raise ImportFailed("import.sheet", message)
        return chosen

    def read_sheet(
        self, table: str, title: str, rows: Iterable[Sequence[_Cell]]
    ) -> list[SeedRecord]:
        """Read one table's records from its sheet's rows, streamed once from the top."""
        stream: Iterator[Sequence[_Cell]] = iter(rows)
        header: Sequence[_Cell] = ()
        for number, cells in enumerate(stream, start=1):
            if number == self.header_row:
                header = cells
                break
        mapped = self.map_headers(table, title, header)
        if mapped is None:
            return []
        assert mapped.id_column is not None
        self.refuse_merged_cells(mapped)
        spec = self.schema.tables[table]
        columns = [mapped.id_column, *mapped.fields]
        records: list[SeedRecord] = []
        # Columns with data below a blank header: reported, so no data is lost unseen.
        unheaded: set[int] = set()
        for row, cells in enumerate(stream, start=self.header_row + 1):
            unheaded.update(
                number
                for number, cell in enumerate(cells, start=1)
                if number not in mapped.headers and not _blank(cell.value)
            )
            at = {n: cells[n - 1] if n <= len(cells) else EMPTY_CELL for n in columns}
            if all(_blank(cell.value) for cell in at.values()):
                continue
            rid = self.read_id(mapped, at[mapped.id_column], row)
            data: dict[str, JSON] = {}
            for number, name in mapped.fields.items():
                where = f"{title}.{mapped.headers[number]}"
                self.read_cell(spec, name, at[number], data, row, where)
            if rid is not None:
                records.append((table, rid, data))
        mapped.skipped += [
            (number, Column(title, get_column_letter(number), "", "unmapped"))
            for number in unheaded
        ]
        self.skipped += [column for _, column in sorted(mapped.skipped, key=lambda item: item[0])]
        return records

    def map_headers(self, table: str, title: str, header: Sequence[_Cell]) -> _Sheet | None:
        """Map the header row to the ID column and fields, or None if it can't be."""
        spec = self.schema.tables[table]
        mapped = _Sheet(table, title)
        row = self.header_row
        by_field: dict[str, int] = {}
        for number, cell in enumerate(header, start=1):
            value = cell.value
            text = "" if value is None else str(value).strip()
            letter = get_column_letter(number)
            if not text:
                continue  # a column with data but no header is found as the rows are read
            mapped.headers[number] = text
            if text.casefold() == ID_HEADER.casefold():
                if mapped.id_column is not None:
                    first = get_column_letter(mapped.id_column)
                    message = f"column {letter} is a second ID column (the first is {first})"
                    self.problem("import.header", message, row, f"{title}.{text}")
                mapped.id_column = mapped.id_column or number
                continue
            name = spec.field_for_header(text)
            if name is None:
                mapped.skipped.append((number, Column(title, letter, text, "unmapped")))
                continue
            if spec.fields[name].derived:
                mapped.skipped.append((number, Column(title, letter, text, "derived")))
                continue
            if (other := by_field.get(name)) is not None:
                message = (
                    f"columns {get_column_letter(other)} ({mapped.headers[other]!r}) and "
                    f"{letter} ({text!r}) both name the field {name!r}; keep one"
                )
                self.problem("import.header", message, row, f"{title}.{text}")
                continue
            by_field[name] = number
            mapped.fields[number] = name
            self.headers.setdefault(table, {})[name] = text
        if not mapped.headers:
            self.problem("import.header", f"row {row} has no headers", row, title)
            return None
        if mapped.id_column is None:
            headers = list(mapped.headers.values())
            hint = did_you_mean(ID_HEADER, headers) or (
                f"; the headers in row {row} are {', '.join(repr(h) for h in headers)}"
            )
            message = f"no column has the header {ID_HEADER!r}{hint}"
            self.problem("import.header", message, row, title)
            return None
        return mapped

    def refuse_merged_cells(self, mapped: _Sheet) -> None:
        # openpyxl gives a merged range's value to its top-left cell only, so the
        # other cells would import as empty without anyone knowing. That matters
        # only in the columns the import reads: merges elsewhere are skipped with
        # their columns.
        title = mapped.title
        read = {mapped.id_column, *mapped.fields}
        for merged in self.merged.get(title, []):
            if merged.max_row <= self.header_row:
                continue  # above the data, such as a title
            touched = [n for n in range(merged.min_col, merged.max_col + 1) if n in read]
            if not touched:
                continue
            header = mapped.headers[touched[0]]
            message = f"cells {merged.coord} are merged; unmerge them and fill each cell"
            line = max(merged.min_row, self.header_row + 1)
            self.problem("import.cell", message, line, f"{title}.{header}")

    def read_id(self, mapped: _Sheet, cell: _Cell, row: int) -> str | None:
        assert mapped.id_column is not None
        title = mapped.title
        where = f"{title}.{mapped.headers[mapped.id_column]}"
        spec = self.schema.tables[mapped.table]
        example = f"{spec.id_prefix}{1:0{spec.id_width}}"
        if (complaint := _cell_complaint(cell)) is not None:
            self.problem("import.id", f"the ID {complaint}", row, where)
            return None
        value = cell.value
        if _blank(value):
            self.problem("import.id", "the row has data but no ID", row, where)
            return None
        if not isinstance(value, str):
            message = f"the ID is {_describe(value)}; IDs are text like {example!r}"
            self.problem("import.id", message, row, where)
            return None
        rid = self.trim(value)
        # Checked here, not flagged: an ID is permanent, so a bad one can't be fixed later.
        belongs = self.schema.table_for_id(rid)
        if belongs is None:
            message = f"{rid!r} isn't an ID in {spec.label}; IDs there look like {example!r}"
            self.problem("import.id", message, row, where)
            return None
        if belongs != mapped.table:
            message = (
                f"{rid!r} is an ID in {self.schema.tables[belongs].label}, not in {spec.label}"
            )
            self.problem("import.id", message, row, where)
            return None
        if (first := self.seen.get(rid)) is not None:
            message = f"the ID {rid!r} is already used at {first[0]} row {first[1]}"
            self.problem("import.id", message, row, where)
            return None
        self.seen[rid] = (title, row)
        return rid

    def read_cell(
        self,
        spec: Table,
        name: str,
        cell: _Cell,
        data: dict[str, JSON],
        row: int,
        where: str,
    ) -> None:
        """Convert one cell into ``data[name]``, leave it out if empty, or report it."""
        field_spec = spec.fields[name]
        if (complaint := _cell_complaint(cell)) is not None:
            self.problem("import.cell", f"the cell {complaint}", row, where)
            return
        value = cell.value
        if _blank(value):
            if isinstance(value, str):
                self.trimmed += 1  # only spaces: read as empty
            return
        kind = field_spec.type
        if kind == "bool":
            if isinstance(value, bool):
                data[name] = value
            else:
                message = f"expected TRUE or FALSE, found {_describe(value)}"
                if isinstance(value, str):
                    message += "; enter TRUE or FALSE as a value, not as text"
                self.problem("import.cell", message, row, where)
            return
        if kind == "date" and isinstance(value, datetime.datetime | datetime.date):
            if isinstance(value, datetime.datetime) and value.time() != datetime.time():
                message = f"the date {value.isoformat(sep=' ')} has a time; dates are whole days"
                self.problem("import.cell", message, row, where)
                return
            data[name] = value.strftime("%Y-%m-%d")
            return
        if not isinstance(value, str):
            if kind == "date" and isinstance(value, datetime.time):
                message = f"expected a date, found the time {value}; enter the day, not a time"
            elif kind == "date":
                message = f"expected a date, found {_describe(value)}; format the column as a date"
            else:
                # Excel keeps a number a number until it is typed again as text.
                message = (
                    f"expected text, found {_describe(value)}; "
                    "format the column as text and type the value again"
                )
            self.problem("import.cell", message, row, where)
            return
        if kind in ("multienum", "multilink"):
            items = self.split(value, row, where)
            if items is None:
                return
            if kind == "multienum":
                data[name] = list(items)
            else:
                self.links.append(_Link(data, name, items, True, _to(field_spec), row, where))
            return
        text = self.trim(value)
        if kind == "link":
            self.links.append(_Link(data, name, [text], False, _to(field_spec), row, where))
        else:
            # text, longtext, url, enum, and a date written as text: kept as written.
            # check_records flags it if it breaks the field (vocab, max_len, https, date form).
            data[name] = text

    def split(self, value: str, row: int, where: str) -> list[str] | None:
        """A multi-value cell's items, trimmed, or None if one is empty."""
        items = [part.strip() for part in value.split(",")]
        if any(not item for item in items):
            message = f"{value!r} has an empty item between commas"
            self.problem("import.cell", message, row, where)
            return None
        # Spaces around the commas are the separator ("api, async"); only spaces
        # at either end of the cell count as trimmed.
        self.trim(value)
        return items

    def trim(self, value: str) -> str:
        text = value.strip()
        if text != value:
            self.trimmed += 1
        return text

    def resolve_links(self, records: list[SeedRecord]) -> None:
        """Turn every link cell's ID or unique name into the linked record's ID.

        A link that matches no single record is kept as written, and record
        validation flags it (check_records). The one problem here is a link that
        is one record's ID and another's name: kept as written it would pass as
        the ID, so the import would silently choose for the person.
        """
        ids: dict[str, set[str]] = {}
        names: dict[str, dict[str, list[str]]] = {}
        for table, rid, data in records:
            ids.setdefault(table, set()).add(rid)
            spec = self.schema.tables[table]
            if spec.fields[spec.name_field].unique and isinstance(
                name := data.get(spec.name_field), str
            ):
                names.setdefault(table, {}).setdefault(name, []).append(rid)
        for link in self.links:
            target = self.schema.tables[link.to]
            known, named = ids.get(link.to, set()), names.get(link.to, {})
            resolved: list[str] = []
            for token in link.tokens:
                value, clash, note = _resolve(token, target, known, named)
                if clash:
                    self.problem("import.link", clash, link.line, link.path)
                    continue
                resolved.append(value)
                if note:
                    self.link_notes[link.line, link.path, token] = note
            if len(resolved) == len(link.tokens):
                link.record[link.field] = resolved if link.many else resolved[0]


def _resolve(
    token: str, target: Table, ids: set[str], names: dict[str, list[str]]
) -> tuple[str, str, str]:
    """What to store for a link cell's token, the clash that stops it, and why it didn't resolve.

    ``ids`` are the target table's IDs; ``names`` its records by name, filled
    only when its name field is unique. A token that names exactly one record
    becomes its ID. One that names none, or several, is kept as written for
    record validation to flag, with a note saying why. One that is a record's
    ID and another's name is a clash: neither reading can be flagged later, so
    the person must choose.
    """
    by_name = names.get(token, [])
    if token in ids:
        others = [rid for rid in by_name if rid != token]
        if not others:
            return token, "", ""
        message = (
            f"{token!r} is the ID of one record in {target.label} and the name of "
            f"another ({', '.join(others)}); write the ID you mean"
        )
        return token, message, ""
    if len(by_name) == 1:
        return by_name[0], "", ""
    if by_name:
        note = (
            f"{len(by_name)} records in {target.label} are named {token!r} "
            f"({', '.join(by_name)}); write the ID instead"
        )
    elif target.fields[target.name_field].unique:
        note = f"no record in {target.label} has the ID or name {token!r}" + did_you_mean(
            token, [*ids, *names]
        )
    else:
        note = (
            f"no record in {target.label} has the ID {token!r}; names aren't accepted, since "
            f"its {target.name_field!r} isn't unique" + did_you_mean(token, ids)
        )
    return token, "", note


@dataclass(frozen=True)
class Flag:
    """A value imported although it breaks the schema, placed in the workbook."""

    violation: Violation
    line: int
    """The record's row."""
    path: str
    """``Sheet.Header`` of the field's column, or the sheet when the field has none."""


def check_records(schema: Schema, result: WorkbookImport, records: RecordReader) -> list[Flag]:
    """Validate the imported records against the schema, and place each violation.

    ``records`` must hold the imported records (the store just seeded, inside
    the seeding transaction), so links between them resolve. Lint warnings are
    included with severity ``warning``; ``watchbook.core.errors`` leaves them out.
    """
    batches: dict[str, list[tuple[str, dict[str, JSON]]]] = {}
    for table, rid, data in result.records:
        batches.setdefault(table, []).append((rid, data))
    flags: list[Flag] = []
    for table, batch in batches.items():
        for violation in validate_records(schema, table, batch, records):
            sheet, row = result.rows[violation.rid]
            header = result.headers.get(table, {}).get(violation.field or "")
            path = f"{sheet}.{header}" if header else sheet
            # A link flag names the value at fault; the import knows why that value
            # didn't resolve, which validation can't, so its note replaces the message.
            if violation.code == "record.link" and violation.value is not None:
                note = result.link_notes.get((row, path, violation.value))
                if note:
                    violation = dataclasses.replace(violation, message=note)
            flags.append(Flag(violation, row, path))
    return flags


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _cell_complaint(cell: _Cell) -> str | None:
    """Why a cell can't be read as data at all, or None."""
    if cell.data_type == "f":
        return "holds a formula; paste it as values"
    if cell.data_type == "e":
        return f"holds the Excel error {cell.value}"
    return None


def _describe(value: object) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return f"the number {value}"
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return f"the date or time {value}"
    if isinstance(value, str):
        return f"the text {value!r}"
    return f"a {type(value).__name__}"


def _to(spec: FieldSpec) -> str:
    assert spec.to is not None  # the schema loader requires `to` on links
    return spec.to
