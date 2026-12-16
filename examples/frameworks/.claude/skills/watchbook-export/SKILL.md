---
name: watchbook-export
description: Use when producing outputs from a Watchbook register, such as the workbook people share, or when backing it up with a snapshot or rebuilding it from one. Checks the register with lint, exports, snapshots and restores; never changes records.
---

# Watchbook export

An export is what people outside Watchbook read: by default an XLSX workbook. A snapshot is the register's backup: its full state as YAML, history and evidence included, made to be committed to git. You produce both from the register as it is; you never change what's in it.

## Check first

Run `watchbook lint -p DIR --json` before exporting. It checks every live record against the schema; problems exit with 3, and `record.lint` warnings (`lint.banned` matches) don't fail. Show the person what lint found and export only on their yes: an export writes records as they are, problems included.

Also say what an export leaves out, so nobody is surprised:

- Only accepted values. Pending proposals aren't in it; `watchbook proposals -p DIR` lists them, and the person decides them in `watchbook review`.
- Retired records. They stay in the store and the snapshot.
- Derived fields, until derived rules are supported.

## Exporting

```sh
watchbook export OUT.xlsx -p DIR --json                     # export.default: the workbook unless set
watchbook export OUT --exporter NAME -p DIR --json          # a named exporter
```

- The workbook (`xlsx`) needs a name ending in `.xlsx`, in a folder that exists. It has a cover sheet (`About`), one sheet per table and a hidden sheet of dropdown values (`Lists`).
- Export replaces whatever is at `OUT`. If something is there that isn't an earlier export (a workbook export has an `About` sheet), ask before writing over it, and offer another name.
- Other exporters are plug-ins, named in `export.exporters` in `watchbook.yaml` or installed as packages; an unknown name is refused (`export.unknown`) and the message lists the names there are. Whether `OUT` is a file or a folder is up to the exporter.
- `data` holds the `exporter` that ran, the `file` it wrote, the `records` per table, `warnings` and `snapshot`. Report the counts and every warning: a warning says what was left out or won't come back as stored if the workbook is imported, such as a link to a retired record.
- When `export.snapshot_after_export` is on (the default), a snapshot is written to `snapshot/` after the export, and `data.snapshot` names it, so an export is also a backup. If that fails, the command fails, although the export was written. Run `watchbook snapshot` yourself only when that setting is off, or to back up without exporting.

**Edits to an exported workbook don't flow back.** Import only seeds an empty register. If someone has corrected the workbook, each correction goes into the register as a proposal, with `watchbook-research`.

A new kind of output is a plug-in: Python code in the project, with a top-level `export(project, store, out)` that reads the register and returns what it wrote. Write or enable one only when the person asks for it, since `watchbook export` runs that code.

## Snapshots

```sh
watchbook snapshot -p DIR --json            # to snapshot/ in the project folder
watchbook snapshot FOLDER -p DIR --json     # elsewhere
```

- The same state always gives the same files, so a snapshot committed to git shows each change as a small diff. Suggest committing it; leave the commit to the person.
- The folder belongs to Watchbook: writing replaces its files. A folder that isn't empty and has no `snapshot.yaml` is refused (`snapshot.not_a_snapshot`), so name an empty or new folder, or an earlier snapshot.
- Data the schema no longer names, left behind by a schema change, is kept, with a warning. Report it.
- The snapshot is the backup. Don't copy the store's database file by hand, and don't keep the store in a synced or network folder: share exports and snapshots instead.

## Restoring

`watchbook restore FOLDER -p DIR --json` rebuilds a store from a snapshot, history and evidence included.

- The store must be missing or empty; otherwise it's refused (`store.not_empty`). Never delete or empty a store to make room: it holds the register. If the person asks to restore into a register that has a store, tell them it would be refused and offer a fresh project instead: a new folder beside the project, with copies of `watchbook.yaml`, `schema/` and any file `watchbook.yaml` names (such as `rules` or `style`), but no store. Tell them where it is, and leave removing it, or the old store, to them.
- To show that a backup works, restore it into a fresh project, snapshot that project to another new folder, and compare the two snapshot folders (`diff -r`): the same state gives the same files.
- The whole snapshot is checked before anything is written. Problems exit with 4, each with its file and line; report them and stop. Don't edit snapshot files to get past a check.
- Records that break the schema as it stands now are restored as they were and listed in `data.lint`. Report them; they're fixed with proposals.

## Never

- Change records, proposals or the store, or accept or reject anything.
- Delete or empty a store, a snapshot folder, or a file the person didn't name.
- Edit snapshot files, or a workbook, to change what the register holds.
- Commit or push: suggest it, and leave it to the person.
