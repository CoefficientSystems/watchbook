# Exporters

An exporter writes the register out. Watchbook has one built in, `xlsx`, the workbook people share (its layout is in [formats.md](formats.md#export)). A project can add its own, for a workbook in a layout someone already designed, a web page, or anything else, as a plug-in written in Python. The reasons behind the design are in [ADR 14](adr/0014-exporter-plug-ins.md).

```sh
watchbook export register.xlsx                                # export.default, xlsx unless set
watchbook export summary.xlsx --exporter licence-summary      # a plug-in
```

## Writing one

An exporter is a module with a top-level `export` function, or any object with an `export` method, of this shape:

```python
from pathlib import Path

from watchbook.io.exporters import Exported, StoreReader
from watchbook.schema import Project


def export(project: Project, store: StoreReader, out: Path) -> Exported:
    ...
    return Exported(file=out, records={"frameworks": 8}, warnings=[])
```

- `project` is the loaded project: `project.schema` (the tables and fields), `project.config` (`watchbook.yaml`) and `project.root` (the folder holding it, so files beside it, such as a template, are `project.root / "template.xlsx"`).
- `store` reads the register, and only reads it: `get(rid)`, `list_records(table)` (live records; `include_retired=True` adds the rest), `search(text)` and `dump()` (everything, history and evidence included). Records change only through proposals a person accepts ([ADR 5](adr/0005-agents-propose-people-accept.md)), so an exporter that tries to write fails with `export.failed`. Records hold no derived values until derived rules are supported ([roadmap](../ROADMAP.md)).
- `out` is the path given on the command line, made absolute. It may not exist yet. Whether it is a file or a folder is up to the exporter: a web page exporter might write `out/index.html`.
- Return an `Exported`: the `file` (or folder) written, the number of `records` written per table, and `warnings`, one line each, about anything left out. `watchbook export --json` reports them in `data` ([cli.md](cli.md)), and prints the warnings on stderr otherwise.

When something goes wrong, raise:

- `ExportFailed("export.io", message)` for a target it can't write: a name it doesn't accept, a missing folder, a full disk, a missing template;
- `ExportInvalid(violations)` for values the output can't hold, each a `watchbook.core.Violation` with code `export.cell` and its record and field; the command exits with 4 and lists them all.

Those two codes are the only ones an exporter reports itself: an `ExportFailed` or a violation with any other code is reported as `export.failed`. So is anything else the exporter raises, naming the exporter, the error and the last line in your exporter's file it passed through (not a line inside a library it called), and so is returning anything that isn't an `Exported`.

The arguments are passed by position, so you can name them as you like. While `export` runs, the project folder is on Python's import path, so an exporter in the project folder can import its own modules, at the top of its file or inside `export`.

### What a failure leaves behind

Watchbook never writes, moves or deletes anything at `out` itself, since only the exporter knows what is safe to replace. So write in one step: write to a temporary file beside the target and rename it over the target, as the example below does, and a failure leaves the old output as it was. For a folder, write the new files into a fresh folder beside it and swap the two.

After an export that succeeds, Watchbook writes the snapshot, if `export.snapshot_after_export` is on ([formats.md](formats.md#snapshot)). After one that fails, it doesn't.

### Options

Exporters take no options from the command line or the config yet. Settings an exporter needs, such as a template's name, live in its code.

## Registering one

Give it a name in `watchbook.yaml`:

```yaml
export:
  default: xlsx                      # used when --exporter isn't given
  exporters:
    licence-summary: licence_summary            # a module with an export function
    site: my_package.site:page_exporter         # module:attribute, an object with an export method
```

A reference is `module` or `module:attribute`, the syntax of an entry point in `pyproject.toml`. The module may be a file in the project folder (`licence_summary.py` beside `watchbook.yaml`) or any installed module. Names are lowercase letters, digits, `-` and `_`, starting with a letter, and `xlsx` is taken. `watchbook schema check` checks names and references for form; whether the code imports is found when you export.

Or ship it in a package, with an entry point in the group `watchbook.exporters`:

```toml
[project.entry-points."watchbook.exporters"]
site = "my_package.site:page_exporter"
```

Once the package is installed, `watchbook export site/ --exporter site` finds it.

A name must be defined in one place only: the built-in `xlsx`, `export.exporters`, or one installed package. If the name you export with is defined in more than one, the export stops with `export.duplicate` and lists each place; give one another name in `watchbook.yaml`, or uninstall a package. Only the name you export with is looked up, so a clash between names you don't use doesn't matter.

Python keeps one module per name, so a project file with the name of a module already loaded (a standard module such as `site` or `json`, say) can't be imported. Watchbook stops with `export.plugin` rather than run the other module; rename the file.

## Worked example: filling a template

The example register ships an exporter that fills a workbook someone designed: [`template.xlsx`](../examples/frameworks/template.xlsx) has a title, a note and a styled header row on a sheet called "Licence summary", and the exporter adds one row per framework below them, with its licence and whether the licence is permissive. Everything the template holds stays as it was.

[`examples/frameworks/licence_summary.py`](../examples/frameworks/licence_summary.py), without its docstring:

```python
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
```

[`examples/frameworks/watchbook.yaml`](../examples/frameworks/watchbook.yaml) registers it:

```yaml
export:
  exporters:
    licence-summary: licence_summary
```

Try it on a copy of the example, so the example itself keeps no store:

```sh
cp -r examples/frameworks /tmp/frameworks
uv run watchbook import /tmp/frameworks/frameworks.xlsx -p /tmp/frameworks
uv run watchbook export /tmp/summary.xlsx --exporter licence-summary -p /tmp/frameworks
```

The same pattern fits any template: open it, find where the rows go, fill them from the store, and save to a temporary file before renaming it over the target. Keep a project's template and its exporter in that project's repository.

## Errors

| Code | What happened |
|------|---------------|
| `export.unknown` | No exporter has the name. The message lists the names there are. |
| `export.duplicate` | The name is defined in more than one place. |
| `export.plugin` | The code won't import, lacks the named attribute, is hidden by a module of the same name, or isn't an exporter (a class rather than an instance, or no `export` method). |
| `export.failed` | The exporter raised an error, tried to write to the store, reported a code other than `export.io` or `export.cell`, or returned something other than an `Exported`. |
| `export.io`, `export.cell` | The exporter couldn't write its target, or found values its output can't hold. |

All exit with 1, except `export.cell`, which exits with 4. [cli.md](cli.md#error-codes) has the full list.
