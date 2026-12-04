# 14. Exporter plug-ins

- Status: Proposed
- Date: 2026-12-03

## Context

The built-in export writes the register as the workbook people share (formats.md, Export). Some projects need other outputs: a workbook in a layout someone already designed, or a web page. That code is about one project's outputs, so it belongs in the project's own repository, not in the engine ([CONTRIBUTING.md](../../CONTRIBUTING.md)). The engine needs a way to run it.

The config already has `export.default`, defaulting to `xlsx`, the name of the built-in exporter.

## Decision

An exporter is any object with a method `export(project, store, out)`, or a module with a top-level `export` function of that shape, that writes the register to `out` and returns an `Exported`: the file or folder it wrote, the records it wrote per table, and warnings. `watchbook export` reports these in its `--json` output as it does for the built-in exporter.

- **What it gets.** The loaded project, so it can read the schema and config and find files beside `watchbook.yaml`, such as a template. The store as a read-only view: an object that offers only `get`, `list_records`, `search` and `dump`, so an exporter can't change the register, which only `apply_change` does ([ADR 5](0005-agents-propose-people-accept.md)). This guards against mistakes, not against code that sets out to get round it. And `out`, which the exporter takes as a file or a folder, as it needs. It runs with the project folder on Python's import path, so an exporter kept there can import its own modules.
- **Its name** is the name it is registered under, in one of two ways: `export.exporters` in `watchbook.yaml`, which maps a name to `module` or `module:attribute` (the module may be a file in the project folder), or an installed package's entry point in the group `watchbook.exporters`. The built-in workbook is the exporter `xlsx`, behind the same interface. `--exporter` chooses one, and `export.default` otherwise.
- **A name defined in more than one place is an error**, listing each place, rather than one place winning, so an installed package can't silently stand in for a project's exporter, or the reverse. Only the name being exported with is looked up, so a clash or a broken plug-in nobody uses doesn't stop an export.
- **No options.** Settings an exporter needs live in its own code. Options can be added when a project needs to run one exporter with different settings, passed only when given, so exporters written now keep working.
- **Failing loudly.** A name nothing defines, a name defined twice, code that won't load or isn't an exporter, and an exporter that fails each have their own error code ([cli.md](../cli.md)). An exporter may also report a target it can't write (`export.io`) and values it can't hold (`export.cell`), as the built-in one does; those are the only codes it reports itself, and any other is reported as `export.failed`.
- **What a failed export leaves.** The snapshot after an export ([ADR 3](0003-sqlite-sqlalchemy-store-interface.md)) runs only when the exporter succeeded. What is at `out` after a failure is the exporter's business: the engine never writes, moves or deletes anything there, since only the exporter knows what is safe to replace (a folder may hold other files). The built-in exporter, and the worked example in [exporters.md](../exporters.md), write in one step.

## Consequences

- A project adds an output with one Python file and one line in `watchbook.yaml`, or ships it in a package.
- Loading the config never runs project code: `watchbook schema check` checks a reference's form, and `watchbook export` imports it.
- Python keeps one module per name in a process, so a project's module can be hidden by one of the same name loaded first. That is refused with a message, rather than running the wrong code.
- Adding options, or anything else an exporter receives, later needs care so existing exporters keep working.
