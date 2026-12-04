"""An exporter plug-in that fills an existing template: the worked example in docs/exporters.md.

``template.xlsx`` is a workbook someone designed: a title, a note and a styled
header row on a sheet called "Licence summary". This exporter keeps all of that
and fills one row per live framework below the header, with its licence's name
and whether the licence is permissive. ``watchbook.yaml`` registers it:

    export:
      exporters:
        licence-summary: licence_summary

so ``watchbook export summary.xlsx --exporter licence-summary`` runs it. A module
with a top-level ``export`` function is an exporter, so this file is all there
is to it. Rebuild the template with ``uv run python examples/frameworks/build_xlsx.py``.
"""

import os
import secrets
from pathlib import Path

from openpyxl import load_workbook

from watchbook.io.exporters import Exported, ExportFailed, StoreReader
from watchbook.schema import Project

TEMPLATE = "template.xlsx"
SHEET = "Licence summary"
FIRST_ROW = 4  # the template's rows 1 to 3 are its title, note and header


def export(project: Project, store: StoreReader, out: Path) -> Exported:
    if out.suffix.casefold() != ".xlsx":
        raise ExportFailed("export.io", f"{out.name} doesn't end in .xlsx")
    template = project.root / TEMPLATE
    if not template.is_file():
        raise ExportFailed("export.io", f"there is no template at {template}")
    workbook = load_workbook(template)
    sheet = workbook[SHEET]

    warnings: list[str] = []
    frameworks = sorted(store.list_records("frameworks"), key=lambda record: record.rid)
    for row, framework in enumerate(frameworks, start=FIRST_ROW):
        sheet.cell(row, 1, str(framework.data.get("name", framework.rid)))
        # A register can hold a value that breaks the schema (import keeps it and
        # flags it), so a required licence may be missing: warn, don't crash.
        licence_id = framework.data.get("licence")
        if not isinstance(licence_id, str):
            warnings.append(f"{framework.rid} has no licence")
            continue
        licence = store.get(licence_id)
        if licence is None:
            warnings.append(f"{framework.rid}.licence names {licence_id}, which doesn't exist")
            sheet.cell(row, 2, licence_id)
        else:
            sheet.cell(row, 2, str(licence.data.get("name", licence_id)))
            permissive = licence.data.get("permissive")
            if isinstance(permissive, bool):
                sheet.cell(row, 3, "yes" if permissive else "no")

    # Write beside the target, then rename over it: a failure leaves the old
    # file as it was, never half a workbook (Watchbook never touches out itself).
    temporary = out.with_name(f".{out.name}.{secrets.token_hex(8)}")
    try:
        workbook.save(temporary)
        os.replace(temporary, out)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise ExportFailed("export.io", f"can't write {out}: {error}") from None
    return Exported(file=out, records={"frameworks": len(frameworks)}, warnings=warnings)
