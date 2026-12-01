"""Write frameworks.xlsx from records/*.yaml.

The workbook is the spreadsheet a team would start from, used by import tests.
It follows the spreadsheet rules in docs/formats.md: one sheet per table named
by its label, headers from the schema (read with the engine's loader), names in
link cells where the target's name field is unique, comma-separated multi-value
cells, and derived columns computed by rules.py. Rebuilding writes the same
workbook parts every time (no timestamps). Re-run after changing a record:

    uv run python examples/frameworks/build_xlsx.py
"""

import datetime
import importlib.util
import io
from pathlib import Path
from typing import Any

import yaml
from openpyxl import Workbook
from openpyxl.styles import Font

from watchbook.io.xlsx_export import reproducible
from watchbook.schema import FieldSpec, Schema, load_project

HERE = Path(__file__).parent
TABLE_ORDER = ["frameworks", "licences", "releases"]
FIXED_TIME = datetime.datetime(2026, 11, 17)


def load_rules() -> Any:
    spec = importlib.util.spec_from_file_location("example_rules", HERE / "rules.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Store:
    """The minimal read access the example rules need."""

    def __init__(self, by_id: dict[str, dict[str, Any]]) -> None:
        self.by_id = by_id

    def get(self, rid: str) -> dict[str, Any] | None:
        """Return the record with this ID, or None if there is none."""
        return self.by_id.get(rid)


def load() -> tuple[Schema, dict[str, list[dict[str, Any]]]]:
    schema = load_project(HERE).schema
    records = {
        table: yaml.safe_load((HERE / "records" / f"{table}.yaml").read_text())
        for table in schema.tables
    }
    return schema, records


def link_labels(schema: Schema, records: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
    """Map each ID to the text a link cell shows: its name if unique, else the ID."""
    labels: dict[str, str] = {}
    for table, spec in schema.tables.items():
        name_field = spec.name_field
        unique = spec.fields[name_field].unique
        for record in records[table]:
            labels[record["id"]] = str(record[name_field]) if unique else record["id"]
    return labels


def cell_value(field: FieldSpec, value: Any, labels: dict[str, str]) -> Any:
    if value is None:
        return None
    if field.type == "link":
        return labels[value]
    if field.type == "multilink":
        return ", ".join(labels[v] for v in value)
    if isinstance(value, list):
        return ", ".join(value)
    return value


def build(path: Path) -> None:
    schema, records = load()
    by_id = {record["id"]: record for rows in records.values() for record in rows}
    labels = link_labels(schema, records)
    rules = load_rules()
    store = Store(by_id)

    workbook = Workbook()
    for sheet in workbook.worksheets:
        workbook.remove(sheet)
    workbook.properties.creator = "watchbook example"
    workbook.properties.created = FIXED_TIME
    for table in TABLE_ORDER:
        spec = schema.tables[table]
        sheet = workbook.create_sheet(spec.label)
        sheet.append(["ID", *(spec.export_header(name) for name in spec.fields)])
        for record in records[table]:
            row: list[Any] = [record["id"]]
            for name, field in spec.fields.items():
                if field.derived:
                    value = rules.RULES[f"{table}.{name}"](record, store)
                else:
                    value = record.get(name)
                row.append(cell_value(field, value, labels))
            sheet.append(row)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for cells in sheet.iter_rows(min_row=2):
            for cell in cells:
                if isinstance(cell.value, datetime.date):
                    cell.number_format = "yyyy-mm-dd"
    buffer = io.BytesIO()
    workbook.save(buffer)
    path.write_bytes(reproducible(buffer.getvalue(), FIXED_TIME))


if __name__ == "__main__":
    build(HERE / "frameworks.xlsx")
