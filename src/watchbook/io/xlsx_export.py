"""Write a register out as an XLSX workbook: ``watchbook export``.

The workbook is what people share, laid out as docs/formats.md ("Spreadsheets")
describes, so that importing it gives back the same records:

    About       the cover: project, Watchbook version, last change, record counts
    <label>     one sheet per table, in schema order: ID, then each field's column
    Lists       hidden; the values the enum and TRUE/FALSE dropdowns offer

Only live records are written: retired ones stay in the store and the snapshot.
A link cell holds the linked record's name when that names it on import, and
its ID otherwise. A link to a retired or missing record holds the ID, which
import keeps and flags, as lint flags it in the register. Derived fields aren't
written until derived rules are supported, and fields or tables the schema
doesn't name aren't either; each is a warning, so nothing is left out silently.
A value Excel can't hold stops the export, every one reported.

The same data gives the same workbook. openpyxl stamps the time it saves at, in
the workbook's properties and in every zip entry, so ``reproducible`` rewrites
both with the time the register last changed.
"""

import datetime
import io
import math
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from watchbook import __version__
from watchbook.core import Violation
from watchbook.core.validate import DAY
from watchbook.io.snapshot import replace_file
from watchbook.schema import FieldSpec, Project, Schema, Table
from watchbook.schema.codes import ErrorCode
from watchbook.schema.models import COVER_SHEET, ID_HEADER, LISTS_SHEET, WORKBOOK_CREATOR
from watchbook.store import Record, StoreReader, StoreState
from watchbook.store.interface import JSON

# Excel's limits: characters in one cell, and the last row of a sheet.
CELL_MAX = 32_767
LAST_ROW = 1_048_576
# Excel misdates the days before 1900-03-01 (it counts a 29 February 1900 that
# never was), so earlier dates are written as YYYY-MM-DD text, which import keeps.
EXCEL_FIRST_DATE = datetime.date(1900, 3, 1)
# Column widths in characters: the longest value, within these bounds.
WIDTH_MIN = 8
WIDTH_MAX = 60
# Header comment box size in points, grown by line for longer descriptions.
COMMENT_WIDTH = 320
COMMENT_LINE_CHARS = 50
COMMENT_LINE_HEIGHT = 15
COMMENT_MIN_HEIGHT = 60
# The time a workbook of a register with no history yet carries: zip's earliest.
NO_HISTORY = datetime.datetime(1980, 1, 1)

_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_MODIFIED = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")
_BOLD = Font(bold=True)
_WRAP = Alignment(wrap_text=True, vertical="top")

# A cell's record ID and field name.
type _Where = tuple[str, str]


class ExportFailed(Exception):
    """The workbook can't be written: ``export.io``."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        self.code = code
        super().__init__(message)


class ExportInvalid(Exception):
    """Values in the register that a workbook can't hold, each an ``export.cell`` violation."""

    def __init__(self, violations: list[Violation]) -> None:
        self.violations = violations
        super().__init__("\n".join(str(violation) for violation in violations))


@dataclass(frozen=True)
class Exported:
    """What an export wrote."""

    file: Path
    records: dict[str, int]
    """Live records written per table, in schema order."""
    warnings: list[str]
    """What was left out or won't import back as stored, one line each."""


def write_workbook(project: Project, store: StoreReader, path: Path) -> Exported:
    """Write ``store``'s live records to ``path`` as XLSX, replacing any file there in one step.

    Raises ExportFailed if ``path`` doesn't end in ``.xlsx`` or can't be written,
    and ExportInvalid listing every value a workbook can't hold, before writing.
    """
    path = path.absolute()
    if path.suffix.casefold() != ".xlsx":
        message = f"{path.name} doesn't end in .xlsx, so Excel won't open it; name it NAME.xlsx"
        raise ExportFailed("export.io", message)
    if not path.parent.is_dir():
        raise ExportFailed("export.io", f"can't write {path}: there is no folder {path.parent}")
    # Ceiling: dump() reads the whole store, claims' page text included, though
    # export needs only the records and the last event; fine while registers are
    # small. Upgrade path: a store read of the records and the last event.
    writer = _Writer(project.schema, store.dump())
    workbook = writer.build(project.config.name)
    if writer.problems:
        raise ExportInvalid(writer.problems)
    buffer = io.BytesIO()
    workbook.save(buffer)
    try:
        replace_file(path, reproducible(buffer.getvalue(), writer.changed))
    except OSError as error:
        raise ExportFailed("export.io", f"can't write {path}: {error}") from None
    return Exported(file=path, records=writer.counts, warnings=writer.warnings)


# This module is the built-in exporter, xlsx (ADR 14): a module with an export
# function is an exporter, so the built-in needs no wrapper of its own.
export = write_workbook


def reproducible(raw: bytes, modified: datetime.datetime) -> bytes:
    """``raw``, an XLSX file openpyxl saved, with its save time replaced by ``modified``.

    The parts are compressed, so the bytes can still differ between zlib builds;
    the same zlib gives the same bytes. Compare the unzipped parts to check that
    two workbooks match (docs/formats.md, Spreadsheets).
    """
    stamp = modified.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(raw)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "docProps/core.xml":
                data, count = _MODIFIED.subn(rb"\g<1>" + stamp + rb"\g<2>", data)
                if count != 1:
                    raise ExportFailed(
                        "export.io",
                        "the workbook openpyxl wrote has no single modified time in "
                        "docProps/core.xml, so it can't be made reproducible; "
                        "report this as a Watchbook bug",
                    )
            info = zipfile.ZipInfo(item.filename, date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = item.external_attr
            target.writestr(info, data)
    return out.getvalue()


class _Writer:
    """Builds the workbook for one register, collecting problems and warnings as it goes."""

    def __init__(self, schema: Schema, state: StoreState) -> None:
        self.schema = schema
        self.problems: list[Violation] = []
        self.warnings: list[str] = []
        self.live: dict[str, list[Record]] = {table: [] for table in schema.tables}
        self.retired: set[str] = set()
        others: set[str] = set()
        for record in state.records:
            if record.table not in self.live:
                others.add(record.table)
            elif record.retired_at is not None:
                self.retired.add(record.rid)
            else:
                self.live[record.table].append(record)
        for table in sorted(others):
            self.warnings.append(
                f"table {table!r} isn't in the schema, so its records aren't exported; "
                "they stay in the store and the snapshot"
            )
        for table, records in self.live.items():
            records.sort(key=lambda record, spec=schema.tables[table]: _id_order(spec, record.rid))
        self.counts = {table: len(records) for table, records in self.live.items()}
        self.ids = {table: {r.rid for r in records} for table, records in self.live.items()}
        self.holders = {table: self._holders(table) for table in schema.tables}
        self.names = {table: self._names(table) for table in schema.tables}
        last = state.events[-1] if state.events else None
        self.last_event = last.id if last else None
        self.changed = last.at.astimezone(datetime.UTC).replace(tzinfo=None) if last else NO_HISTORY
        self.lists: list[tuple[str, list[Any]]] = []
        """The Lists sheet's columns: a header, then the values a dropdown offers."""

    def build(self, project_name: str) -> Workbook:
        workbook = Workbook()
        workbook.remove(workbook.active)  # pyright: ignore[reportArgumentType]
        workbook.properties.creator = WORKBOOK_CREATOR  # import knows its own sheets by this
        workbook.properties.created = self.changed
        self._cover(workbook.create_sheet(COVER_SHEET), project_name)
        for table, spec in self.schema.tables.items():
            self._table(workbook.create_sheet(spec.label), table, spec)
        if self.lists:
            sheet = workbook.create_sheet(LISTS_SHEET)
            sheet.sheet_state = "hidden"
            for column, (header, values) in enumerate(self.lists, start=1):
                for row, value in enumerate([header, *values], start=1):
                    _put(sheet, row, column, value)
        return workbook

    # The cover sheet.

    def _cover(self, sheet: Worksheet, project_name: str) -> None:
        last_change = self.changed.date().isoformat() if self.last_event else "none yet"
        rows: list[list[Any]] = [
            ["Register", project_name],
            ["Exported by", f"Watchbook {__version__}"],
            ["Last change", last_change],
            ["Last history event", self.last_event if self.last_event else "none yet"],
            [],
            ["Table", "Records"],
            *([spec.label, self.counts[table]] for table, spec in self.schema.tables.items()),
            [],
            ["Retired records aren't included."],
        ]
        headings = [6]
        if derived := self._derived_columns():
            rows += [
                [],
                ["Derived columns aren't included until derived rules are supported."],
                ["Sheet", "Column"],
            ]
            headings.append(len(rows))
            rows += derived
        for row, values in enumerate(rows, start=1):
            for column, value in enumerate(values, start=1):
                _put(sheet, row, column, value)
        for cell in (*sheet["A"][:4], *(cell for row in headings for cell in sheet[row])):
            cell.font = _BOLD
        sheet.column_dimensions["A"].width = 20
        sheet.column_dimensions["B"].width = 40

    def _derived_columns(self) -> list[list[Any]]:
        """The derived columns left out, one row each: sheet, then header as the sheets name it.

        A row per column means no label or header can run into the next, and no cell
        grows with the schema.
        """
        return [
            [spec.label, spec.export_header(name)]
            for spec in self.schema.tables.values()
            for name, field in spec.fields.items()
            if field.derived
        ]

    # A table's sheet.

    def _table(self, sheet: Worksheet, table: str, spec: Table) -> None:
        stored = {name for name, field in spec.fields.items() if not field.derived}
        for name, field in spec.fields.items():
            if field.derived:
                self.warnings.append(
                    f"{table}.{name} is derived, so its column isn't exported until "
                    "derived rules are supported"
                )
        unknown = sorted(
            {key for record in self.live[table] for key in record.data} - set(spec.fields)
        )
        if unknown:
            listed = ", ".join(repr(name) for name in unknown)
            self.warnings.append(
                f"{table}: fields {listed} aren't in the schema, so they aren't exported; "
                "they stay in the store and the snapshot"
            )
        names = [name for name in spec.fields if name in stored]
        if len(self.live[table]) > LAST_ROW - 1:
            first = self.live[table][LAST_ROW - 1]
            self.problems.append(
                Violation(
                    "export.cell",
                    f"is record {LAST_ROW:,} in {spec.label}, and a sheet holds at most "
                    f"{LAST_ROW - 1:,} below its header",
                    first.rid,
                )
            )
            return
        example = f"{spec.id_prefix}{1:0{spec.id_width}}"
        for column, header in enumerate([ID_HEADER, *map(spec.export_header, names)], start=1):
            _put(sheet, 1, column, header)
        sheet.cell(1, 1).comment = _comment(f"The record's ID, such as {example}.")
        for column, name in enumerate(names, start=2):
            sheet.cell(1, column).comment = _comment(_describe(self.schema, spec, name))
        for cell in sheet[1]:
            cell.font = _BOLD
        widths = [len(ID_HEADER), *(len(spec.export_header(name)) for name in names)]
        for row, record in enumerate(self.live[table], start=2):
            _put(sheet, row, 1, record.rid)
            for column, name in enumerate(names, start=2):
                cell = sheet.cell(row, column)
                assert isinstance(cell, Cell)  # a new sheet has no merged cells
                self._fill(cell, record, name, spec.fields[name])
                widths[column - 1] = max(widths[column - 1], _width(cell.value))
        for column, width in enumerate(widths, start=1):
            letter = get_column_letter(column)
            sheet.column_dimensions[letter].width = min(max(width + 2, WIDTH_MIN), WIDTH_MAX)
        sheet.freeze_panes = "B2"
        for column, name in enumerate(names, start=2):
            if (values := _choices(spec.fields[name])) is not None:
                self._dropdown(sheet, column, f"{spec.label} {spec.export_header(name)}", values)

    def _dropdown(self, sheet: Worksheet, column: int, header: str, values: list[Any]) -> None:
        """Offer ``values`` in every cell of ``column`` below the header, read from Lists."""
        self.lists.append((header, values))
        source = get_column_letter(len(self.lists))
        validation = DataValidation(
            type="list",
            formula1=f"{quote_sheetname(LISTS_SHEET)}!${source}$2:${source}${len(values) + 1}",
            allow_blank=True,
            showErrorMessage=True,
            errorTitle="Not in the list",
            error="Choose a value from the list.",
        )
        letter = get_column_letter(column)
        validation.add(f"{letter}2:{letter}{LAST_ROW}")
        sheet.add_data_validation(validation)

    # Cells.

    def _fill(self, cell: Cell, record: Record, name: str, field: FieldSpec) -> None:
        value = record.data.get(name)
        where = (record.rid, name)
        if value is None or value == "" or value == []:
            return
        match field.type:
            case "bool":
                if not isinstance(value, bool):
                    self._wrong(where, value, "TRUE or FALSE")
                    return
                cell.value = value
            case "date":
                if not isinstance(value, str):
                    self._wrong(where, value, "a date")
                    return
                if (day := _excel_date(value)) is not None:
                    cell.value = day
                    cell.number_format = "yyyy-mm-dd"
                else:
                    self._text(cell, where, value)
            case "link":
                if not isinstance(value, str):
                    self._wrong(where, value, "a record ID")
                    return
                self._text(cell, where, self._link(where, field, value, many=False))
            case "multilink" | "multienum":
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    self._wrong(where, value, "a list of text")
                    return
                items: list[str] = value  # pyright: ignore[reportAssignmentType]
                if field.type == "multilink":
                    items = [self._link(where, field, item, many=True) for item in items]
                elif any(not item.strip() or "," in item for item in items):
                    self.warnings.append(
                        f"{_at(where)}: an item is empty or holds a comma, so the cell won't "
                        "import back as stored"
                    )
                self._text(cell, where, ", ".join(items))
            case _:
                if not isinstance(value, str):
                    self._wrong(where, value, "text")
                    return
                self._text(cell, where, value)
                if field.type == "longtext":
                    cell.alignment = _WRAP

    def _text(self, cell: Cell, where: _Where, text: str) -> None:
        """Write ``text`` as text, never a formula, or report why a cell can't hold it."""
        if len(text) > CELL_MAX:
            self._problem(where, f"{len(text)} characters is more than a cell holds ({CELL_MAX})")
            return
        if found := ILLEGAL_CHARACTERS_RE.search(text):
            self._problem(
                where, f"holds the control character {found.group()!r}, which a cell can't"
            )
            return
        cell.value = text
        # openpyxl reads text starting with "=" as a formula; it is the value itself.
        cell.data_type = "s"

    def _wrong(self, where: _Where, value: JSON, expected: str) -> None:
        self._problem(where, f"holds {value!r}, which isn't {expected}")

    def _problem(self, where: _Where, message: str) -> None:
        self.problems.append(Violation("export.cell", message, where[0], where[1]))

    # Links.

    def _holders(self, table: str) -> dict[str, list[str]]:
        """The live records holding each name, trimmed as import trims it.

        Empty unless the table's name field is unique: only then does import
        read a link cell as a name.
        """
        spec = self.schema.tables[table]
        holders: dict[str, list[str]] = {}
        if spec.fields[spec.name_field].unique:
            for record in self.live[table]:
                if isinstance(name := record.data.get(spec.name_field), str) and name.strip():
                    holders.setdefault(name.strip(), []).append(record.rid)
        return holders

    def _names(self, table: str) -> dict[str, str]:
        """Each live record's ID mapped to the name a link cell can use for it.

        Only names that come back as that record on import: unshared, not
        blank, and not another record's ID. A record with no usable name is
        linked by its ID.
        """
        ids = self.ids[table]
        return {
            rids[0]: name
            for name, rids in self.holders[table].items()
            if len(rids) == 1 and (name not in ids or name == rids[0])
        }

    def _link(self, where: _Where, field: FieldSpec, rid: str, *, many: bool) -> str:
        """What a link cell holds for ``rid``: its name if that names it on import, else its ID."""
        target = field.to or ""
        if rid not in self.ids.get(target, set()):
            state = "is retired" if rid in self.retired else "isn't in the register"
            named = self.holders[target].get(rid, [])
            if len(named) == 1:
                # Import reads the ID as that record's name: a link to the wrong record.
                outcome = f"import will read it as a link to {named[0]}, whose name it is"
            else:
                outcome = "import will flag it"
            self.warnings.append(
                f"{_at(where)}: links to {rid}, which {state}, so the cell holds the ID "
                f"and {outcome}"
            )
            return rid
        name = self.names[target].get(rid)
        if name is not None and not (many and "," in name):
            return name
        if any(other != rid for other in self.holders[target].get(rid, [])):
            self.warnings.append(
                f"{_at(where)}: {rid} is also another record's name, so the link won't import back"
            )
        return rid


def _put(sheet: Worksheet, row: int, column: int, value: str | int | bool | None) -> None:
    """Write a value from the schema, the config or an ID: text stays text, never a formula.

    Schema check refuses control characters in such text, so a cell can hold it.
    """
    cell = sheet.cell(row, column, value)
    if isinstance(value, str):
        cell.data_type = "s"


def _at(where: _Where) -> str:
    """``F001.summary``, as violations name their record and field."""
    return f"{where[0]}.{where[1]}"


def _id_order(spec: Table, rid: str) -> tuple[int, str]:
    """Sort by the number in the ID, so F1000 comes after F999."""
    digits = rid[len(spec.id_prefix) :]
    return (int(digits) if digits.isdigit() else -1, rid)


def _excel_date(text: str) -> datetime.date | None:
    """The date ``text`` holds as YYYY-MM-DD, if Excel shows it right; else None."""
    if not DAY.fullmatch(text):
        return None
    try:
        day = datetime.date.fromisoformat(text)
    except ValueError:
        return None
    return day if day >= EXCEL_FIRST_DATE else None


def _choices(field: FieldSpec) -> list[Any] | None:
    """The values a field's dropdown offers, or None if it has none.

    Multienum gets none: a dropdown holds one value, and its cells hold several.
    """
    if field.type == "enum":
        return list(field.vocab or [])
    if field.type == "bool":
        return [True, False]
    return None


def _describe(schema: Schema, spec: Table, name: str) -> str:
    """A field's header comment: its description, then what a cell may hold."""
    field = spec.fields[name]
    rules: list[str] = ["Required."] if field.required else []
    match field.type:
        case "bool":
            rules.append("TRUE or FALSE.")
        case "date":
            rules.append("A date, YYYY-MM-DD.")
        case "url":
            rules.append("An https:// URL.")
        case "enum":
            rules.append(f"One of: {', '.join(field.vocab or [])}.")
        case "multienum":
            rules.append(f"Any of: {', '.join(field.vocab or [])}, separated by commas.")
        case "link" | "multilink":
            target = schema.tables[field.to or ""]
            by = "name or ID" if target.fields[target.name_field].unique else "ID"
            if field.type == "link":
                rules.append(f"One record in {target.label}, by {by}.")
            else:
                rules.append(f"Records in {target.label}, by {by}, separated by commas.")
        case _:
            pass
    if field.max_len is not None:
        rules.append(f"At most {field.max_len} characters.")
    if field.unique:
        rules.append("No two records share a value.")
    return f"{field.description}\n\n{' '.join(rules)}" if rules else field.description


def _comment(text: str) -> Comment:
    lines = sum(max(1, math.ceil(len(line) / COMMENT_LINE_CHARS)) for line in text.splitlines())
    height = max(COMMENT_MIN_HEIGHT, lines * COMMENT_LINE_HEIGHT)
    return Comment(text, WORKBOOK_CREATOR, height=height, width=COMMENT_WIDTH)


def _width(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, datetime.date):
        return len("yyyy-mm-dd")
    return max((len(line) for line in str(value).splitlines()), default=0)
