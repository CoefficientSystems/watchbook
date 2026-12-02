"""Draft a schema from a spreadsheet: ``watchbook init --from-xlsx``.

Each sheet becomes a table, named by its sheet, and each header in row 1 a
field, so ``watchbook import`` reads the same workbook back. The column headed
``ID`` gives the table's ``id_pattern``. Types are guessed from the cells: all
booleans make ``bool``, all dates ``date``, all ``https://`` text ``url``, text
naming records in a sheet (by ID or by its name column) ``link`` or
``multilink``, a few repeated values ``enum`` or ``multienum``, and anything
else ``text`` or ``longtext``. A guess is only a draft: the setup skill
refines it with the user.
"""

import datetime
import re
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from string import ascii_uppercase
from typing import Any, ClassVar, cast

import yaml
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from watchbook.io.xlsx_import import ImportFailed, open_workbook
from watchbook.schema.loader import use_core_schema
from watchbook.schema.models import ID_HEADER, default_header, is_reserved_sheet

# A column with at most this many distinct values, some of them repeated, is an enum.
VOCAB_MAX = 12
# Text longer than this, or over several lines, is longtext.
TEXT_MAX = 120
# The width of a generated id_pattern, for a sheet with no IDs to read it from.
ID_WIDTH = 3

ID = re.compile(r"([A-Z]+)([0-9]+)")
NOT_NAME = re.compile(r"[^a-z0-9]+")


@dataclass
class _Column:
    header: str
    name: str
    cells: list[object]  # one per row, None where blank

    @property
    def values(self) -> list[object]:
        return [cell for cell in self.cells if cell is not None]


@dataclass
class _Sheet:
    label: str
    name: str
    ids: list[str]
    columns: list[_Column]
    prefix: str = ""
    width: int = ID_WIDTH
    name_column: _Column | None = None
    keys: set[str] = field(default_factory=set[str])  # what a link cell may name


def draft_schema(path: Path) -> str:
    """The text of a draft schema file for the workbook at ``path``.

    Raises ImportFailed if the file can't be read, or no sheet has headers.
    """
    workbook = open_workbook(path)
    try:
        charts = {chart.title for chart in workbook.chartsheets}
        sheets: list[_Sheet] = []
        for title in workbook.sheetnames:
            if title in charts or is_reserved_sheet(title):
                continue
            taken = {sheet.name for sheet in sheets}
            sheet = _read(cast(ReadOnlyWorksheet, workbook[title]), taken)
            if sheet is not None:
                sheets.append(sheet)
    finally:
        workbook.close()
    if not sheets:
        raise ImportFailed("import.sheet", f"no sheet in {path.name} has headers in row 1")

    _set_prefixes(sheets)
    for sheet in sheets:
        sheet.name_column = next((c for c in sheet.columns if _names_records(c)), None)
        sheet.keys = set(sheet.ids)
        if sheet.name_column is not None:
            sheet.keys |= {str(value) for value in sheet.name_column.values}

    tables = {sheet.name: _table(sheet, sheets) for sheet in sheets}
    return (
        f"# A draft schema, format 1, read from {path.name}. The types are guesses from\n"
        "# the cells, so check every table and field, and write their descriptions.\n"
        "# Every key is described in Watchbook's docs/formats.md.\n"
        + _dump({"watchbook_schema": 1})
        + "\n"
        + _dump({"tables": tables})
    )


def _read(worksheet: ReadOnlyWorksheet, taken: set[str]) -> _Sheet | None:
    rows = worksheet.iter_rows(values_only=True)
    header = [_text(cell) for cell in next(rows, ())]
    body = [[_cell(cell) for cell in row] for row in rows]
    body = [row for row in body if any(cell is not None for cell in row)]

    def column(index: int) -> list[object]:
        return [row[index] if index < len(row) else None for row in body]

    folded = {text.casefold() for text in header if text}
    seen: set[str] = set()
    names = {"id"}  # a snapshot can't write a field named id
    ids: list[str] | None = None
    columns: list[_Column] = []
    for index, text in enumerate(header):
        if not text or text.casefold() in seen:
            continue  # import would refuse a second column with this header
        seen.add(text.casefold())
        if text.casefold() == ID_HEADER.casefold():
            ids = [str(cell) for cell in column(index) if cell is not None]
            continue

        def clashes(name: str, text: str = text) -> bool:
            own = default_header(name).casefold()
            return name in names or (own in folded and own != text.casefold())

        name = _unique(_snake(text, "field"), clashes)
        names.add(name)
        columns.append(_Column(text, name, column(index)))
    if not columns:
        return None
    label = worksheet.title
    return _Sheet(label, _unique(_snake(label, "table"), taken.__contains__), ids or [], columns)


def _text(cell: object) -> str:
    return "" if cell is None else str(cell).strip()


def _cell(cell: object) -> object:
    if isinstance(cell, str):
        return cell.strip() or None
    return cell


def _snake(text: str, fallback: str) -> str:
    name = NOT_NAME.sub("_", text.lower()).strip("_")
    if not name[:1].isascii() or not name[:1].isalpha():
        name = f"{fallback}_{name}".rstrip("_")
    return name


def _unique(name: str, taken: Any) -> str:
    candidate, n = name, 1
    while taken(candidate):
        n += 1
        candidate = f"{name}_{n}"
    return candidate


def _set_prefixes(sheets: list[_Sheet]) -> None:
    """Give each sheet an ID prefix that no other's starts with, read from its IDs if it can."""
    used: list[str] = []

    def free(prefix: str) -> bool:
        return not any(p.startswith(prefix) or prefix.startswith(p) for p in used)

    for sheet in sheets:
        found = [ID.fullmatch(i) for i in sheet.ids]
        prefixes = {m.group(1) for m in found if m}
        if sheet.ids and all(found) and len(prefixes) == 1 and free(prefix := prefixes.pop()):
            sheet.prefix = prefix
            sheet.width = min(len(m.group(2)) for m in found if m)
            used.append(prefix)
    for sheet in sheets:
        if sheet.prefix:
            continue
        # The name's own letters first, then any letter, then any pair: once T is
        # taken nothing starting with T is free, so a longer prefix can't help.
        letters = re.sub("[^A-Z]", "", sheet.name.upper())
        pairs = (a + b for a in ascii_uppercase for b in ascii_uppercase)
        candidates = chain(letters, ascii_uppercase, pairs)
        sheet.prefix = next(c for c in candidates if free(c))
        used.append(sheet.prefix)


def _names_records(column: _Column) -> bool:
    """Whether a column could be a sheet's name_field: distinct text in every row."""
    values = column.values
    return (
        bool(values)
        and len(values) == len(column.cells)
        and all(isinstance(v, str) and "\n" not in v for v in values)
        and len(set(values)) == len(values)
    )


def _table(sheet: _Sheet, sheets: list[_Sheet]) -> dict[str, Any]:
    fields = {column.name: _field(column, sheet, sheets) for column in sheet.columns}
    name_field = sheet.name_column.name if sheet.name_column else sheet.columns[0].name
    return {
        "label": sheet.label,
        "description": f"Drafted from the sheet {sheet.label}. Say what each record is.",
        "id_pattern": f"{sheet.prefix}{{n:0{sheet.width}}}",
        "name_field": name_field,
        "fields": fields,
    }


def _field(column: _Column, sheet: _Sheet, sheets: list[_Sheet]) -> dict[str, Any]:
    values = column.values
    spec: dict[str, Any] = _type(column, sheet, sheets)
    if values and len(values) == len(column.cells):
        spec["required"] = True
    if spec["type"] in ("text", "url") and len(values) > 1 and len(set(values)) == len(values):
        spec["unique"] = True
    spec["description"] = f"Drafted from the column {column.header}. Say what it holds."
    if default_header(column.name).casefold() != column.header.casefold():
        spec["headers"] = [column.header]
    return spec


def _type(column: _Column, sheet: _Sheet, sheets: list[_Sheet]) -> dict[str, Any]:
    values = column.values
    if not values:
        return {"type": "text"}
    if all(isinstance(v, bool) for v in values):
        return {"type": "bool"}
    if all(_is_date(v) for v in values):
        return {"type": "date"}
    if not all(isinstance(v, str) for v in values):
        return {"type": "text"}  # numbers: import wants text, so format the column as text
    texts = cast(list[str], values)
    if all(t.startswith("https://") for t in texts):
        return {"type": "url"}
    if column is not sheet.name_column:
        for other in sheets:
            if other.keys and all(t in other.keys for t in texts):
                return {"type": "link", "to": other.name}
            items = _items(texts)
            if any("," in t for t in texts) and other.keys and all(i in other.keys for i in items):
                return {"type": "multilink", "to": other.name}
    if any("\n" in t for t in texts):
        return {"type": "longtext"}
    if any("," in t for t in texts):
        if _few(items := _items(texts)) and all(items):
            return {"type": "multienum", "vocab": list(dict.fromkeys(items))}
    elif _few(texts):
        return {"type": "enum", "vocab": list(dict.fromkeys(texts))}
    return {"type": "longtext" if any(len(t) > TEXT_MAX for t in texts) else "text"}


def _is_date(value: object) -> bool:
    if isinstance(value, datetime.datetime):
        return value.time() == datetime.time()
    return isinstance(value, datetime.date)


def _items(texts: list[str]) -> list[str]:
    return [item.strip() for text in texts for item in text.split(",")]


def _few(values: list[str]) -> bool:
    """Whether values look like picks from a list: a few, some repeated, each short."""
    distinct = set(values)
    return (
        len(distinct) <= VOCAB_MAX
        and len(values) > len(distinct)
        and all(len(v) <= TEXT_MAX for v in distinct)
    )


class _Dumper(yaml.SafeDumper):
    """Writes YAML that the core-schema reader reads back as the same values."""

    yaml_implicit_resolvers: ClassVar[dict[Any, Any]] = {}


use_core_schema(_Dumper)


def _represent_list(dumper: yaml.SafeDumper, value: list[Any]) -> yaml.Node:
    # On one line, as in the example register: vocab: [active, archived].
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=True)


def _represent_dict(dumper: yaml.SafeDumper, value: dict[str, Any]) -> yaml.Node:
    return dumper.represent_mapping("tag:yaml.org,2002:map", value, flow_style=False)


_Dumper.add_representer(list, _represent_list)
_Dumper.add_representer(dict, _represent_dict)


def _dump(value: object) -> str:
    return yaml.dump(value, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=float("inf"))
