# Formats: project config and schema, version 1

This is the specification for the two files a project gives Watchbook: `watchbook.yaml` (config format 1) and the schema YAML (`watchbook_schema: 1`). The worked example is [examples/frameworks/](../examples/frameworks/). The reasons behind the shapes are in [docs/adr/](adr/README.md).

Both formats are public contracts from the first release. Keys not listed here are errors, so a typo fails loudly instead of being ignored. This document is the authoritative description of both formats; the JSON Schemas shipped in the package (`watchbook-config-1.json`, `watchbook-schema-1.json`) are generated from the code as editor aids and describe only the shape. How the CLI reports problems in these files is in [docs/cli.md](cli.md).

### Reading YAML

Both files are read with the YAML 1.2 core schema, not YAML 1.1. Only `true` and `false` are booleans, so `yes`, `no`, `on` and `off` are text, and an unquoted date such as `2026-11-19` is text too. Values are never converted from one type to another: a number where text is expected is an error, so quote it, and a format version must be the whole number `1`, not `1.0` or `true`. Text that people or agents read (the project `name`, `review.reviewer`, table labels and descriptions, field descriptions and lint messages) and the settings that name something (`store`, `rules`, `style` and `export.default`) must not be empty or only spaces. That text, and every `vocab` value and header alias, must not hold a control character other than tab, line feed and carriage return (XML, and so spreadsheets and web pages, can't hold them).

Tags are limited to the core schema's `!!str`, `!!int`, `!!float`, `!!bool`, `!!null`, `!!seq` and `!!map`, and a tagged value must have that type's form (`!!int abc` is an error). Anchors, aliases and merge keys (`<<: *base`) work, but an alias can't point into the value that holds it, and aliases may add at most 100000 values to a file once expanded (a large file without aliases is fine). Keys are compared as the values they make, so `1` and `0x1`, or `true` and `True`, are the same key and an error if both appear in one mapping; a key a merge brings in may be overridden.

### Checking your files

`watchbook schema check` loads both files and reports every problem it finds with its file and line; `watchbook schema show TABLE` prints one table as the engine reads it. Both take `--json`. [docs/cli.md](cli.md) lists every error code and exit code.

For autocomplete and inline errors in an editor, point the YAML language server at the JSON Schemas shipped in the package (`watchbook/schema/watchbook-config-1.json` and `watchbook-schema-1.json`) with a first line such as `# yaml-language-server: $schema=<path to the file>`. They describe the shape only; `schema check` applies every rule.

## Project config: `watchbook.yaml`

Lives at the root of the project. Every relative path in it is resolved against the folder that contains `watchbook.yaml`, not the current working directory.

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `watchbook` | int | required | Config format version. Must be `1`. |
| `name` | string | required | Short name of the register. |
| `store` | URL | `sqlite:///data/watchbook.db` | SQLAlchemy URL of the store. A relative SQLite path is relative to the folder holding this file. Only `watchbook init`, the seed import and `watchbook restore` create the store; every other command reports a missing one rather than making an empty register. How the engine uses the store is in [store.md](store.md). |
| `schema` | list of globs | required | Schema files. Tables from all matching files are merged; a table defined twice is an error. Every glob must match at least one file. `watchbook.yaml` itself is never read as a schema file, even if a glob matches it. |
| `rules` | module name | none | Python module holding the project's derived-field rules, importable from the project root. Until derived rules are supported (they are on the [roadmap](../ROADMAP.md)), the module isn't loaded and export leaves derived columns out, with a warning; `schema check` warns about both. |
| `style` | path | none | Style guide shown to agents by the skills. Not parsed. |
| `evidence.timeout_seconds` | number | `20` | The longest one page may take to fetch for the quote check, start to finish, however slowly it arrives; a slower page gives `fetch_failed`. |
| `evidence.max_bytes` | int | `5000000` | Bodies larger than this give `fetch_failed`. |
| `evidence.batch_seconds` | number | `60` | The longest one `propose` or `evidence recheck` call spends fetching pages (in parallel). A page not fetched by then gives `pending`, which `watchbook evidence recheck` finishes. |
| `evidence.allow_hosts` | list of strings | `[]` | Internal hosts the quote check may fetch, which it otherwise refuses ([ADR 12](adr/0012-fetcher-network-policy.md)): a host name (`wiki.example.org`), a domain and its subdomains (`.example.org`), or an IP address or network (`10.20.0.0/16`). An IPv4 network also allows the IPv6 forms of its addresses (such as `::ffff:10.20.0.5`). No scheme, port or path. |
| `review.reviewer` | string | the OS user name | Name recorded on accepted and rejected proposals. |
| `review.spot_check_rate` | number, 0 to 1 | `0.1` | Share of bulk-accept-eligible proposals held back for one-by-one review. |
| `export.default` | string | `xlsx` | The exporter `watchbook export` runs when `--exporter` isn't given: `xlsx`, the built-in workbook, or the name of a plug-in ([exporters.md](exporters.md)). |
| `export.exporters` | mapping | `{}` | Plug-in exporters by name, each `module` or `module:attribute` (the module may be a file in the project folder). A name is lowercase letters, digits, `-` and `_`, starting with a letter, and may not be `xlsx`. Only the form is checked here: the code is imported when an export uses it. |
| `export.snapshot_after_export` | bool | `true` | Write the YAML snapshot to `snapshot/` after each export that succeeds, whichever exporter ran (see [Snapshot](#snapshot)). |

A SQLite file store runs in WAL mode, so `<name>.db-wal` and `<name>.db-shm` sit beside the database file. To copy the database by hand, close Watchbook first or copy all three files. The YAML snapshot is the intended backup ([ADR 3](adr/0003-sqlite-sqlalchemy-store-interface.md)). Keep the store on a local disk: WAL needs every process to share memory on one machine, so a network drive (SMB, NFS) or a folder that a sync service copies (Dropbox, iCloud, OneDrive) can corrupt it. Share the register through its exports and snapshot instead.

## Schema

```yaml
watchbook_schema: 1
tables:
  <table name>:
    label: <human name, also the spreadsheet sheet name>
    description: <one sentence>
    id_pattern: "<prefix>{n:0<width>}"
    name_field: <field whose value names a record>
    fields:
      <field name>: {type: ..., ...}
lint:
  banned:
    - {pattern: <regular expression>, message: <text>}
```

### Tables

| Key | Required | Meaning |
|-----|----------|---------|
| `label` | yes | Human name; used as the sheet name in spreadsheets, so it must be a valid sheet name: at most 31 characters, none of `[ ] : * ? / \`, and not starting or ending with `'`. No two tables may share a label, ignoring case, and none may be `About` or `Lists`, which the export writes itself (see [Spreadsheets](#spreadsheets)). |
| `description` | yes | What the table holds. Shown to agents. |
| `id_pattern` | yes | `P{n:0W}`: a prefix of capital letters `A` to `Z`, then a number zero-padded to *at least* W digits, where W is 1 or more (`F{n:03}` gives `F001`, ..., `F999`, `F1000`). |
| `name_field` | yes | The field that names a record in spreadsheets and the UI. |
| `fields` | yes | The fields, in display order. |

Table names are lower_snake_case: a lowercase letter, then lowercase letters, digits and underscores.

Tables appear in the order they are found: schema files in the order of the globs in `watchbook.yaml`, files matched by one glob in sorted order, and tables in the order they are written in each file. A file matched by more than one glob is read once, where it first appears. This order is used wherever tables are listed.

Record IDs are unique across the whole register. No table's prefix may be a prefix of another table's (`F` and `FR` together are an error), so an ID alone always identifies its table.

### Fields

Every field has a `type` and a `description`. The description is shown to agents, so write it for them. Field names are lower_snake_case, like table names.

| Type | Value | Extra keys |
|------|-------|------------|
| `text` | one line of text | `max_len` (a write longer than this is rejected) |
| `longtext` | text that may run to a paragraph | `max_len` (a write longer than this is rejected) |
| `bool` | `true` or `false` | |
| `date` | an ISO date, `YYYY-MM-DD` (day precision) | |
| `url` | an `https://` URL | |
| `enum` | one value from `vocab` | `vocab` (required) |
| `multienum` | a list of values from `vocab` | `vocab` (required; no value may contain a comma, since multi-value cells are comma-separated) |
| `link` | the ID of a record in table `to` | `to` (required) |
| `multilink` | a list of IDs of records in table `to` | `to` (required) |

Properties for any type:

| Key | Default | Meaning |
|-----|---------|---------|
| `required` | `false` | A record must have a value. |
| `unique` | `false` | No two records in the table share a value. Missing values are not compared. Not allowed on `bool`, `multienum` or `multilink`. |
| `checkable` | `false` | The field only changes with a source URL and a verbatim quote, which the quote check verifies. |
| `derived` | `false` | Once derived rules are supported ([roadmap](../ROADMAP.md)), the value will be computed on read by the project rule registered for `<table>.<field>`; until then nothing computes it, and export leaves derived columns out, with a warning. Derived fields are never stored, proposed or imported, so a derived field can't also be `required`, `checkable` or `unique`, or have a `max_len`. It may have `headers`, which name its column once export writes derived columns. |
| `headers` | none | Extra spreadsheet header names accepted on import (see below). None may be empty or start or end with a space. |

The values in a `vocab` must be distinct. `vocab`, `to` and `max_len` are allowed only on the types listed above.

A link must resolve to an existing record in its `to` table that isn't retired. Back-links are derived on read and never stored.

### Lint

`lint.banned` lists regular expressions (Python syntax) that no text value may match (a pattern can't be empty, since that would match everything), each with the message shown when one does. Lint applies to every write, applies to `text` and `longtext` values, and only warns: a match is shown to the reviewer and never blocks the write. When the schema is split across files, their `lint.banned` lists are combined.

## Spreadsheets

Each table is one sheet, named by its `label`. The first row holds headers, and the column headed `ID` holds each record's ID. Export writes the `ID` column first; import finds it by its header, wherever it is, and can read the headers from a later row. The sheets `About` and `Lists` belong to the export (its cover sheet and the values its dropdowns offer). The export sets the workbook's creator to `Watchbook`, and in a workbook with that creator import doesn't report those two sheets as unmapped; in any other workbook they are reported like any sheet no table is read from.

- **Headers.** A field's default header is its name with underscores turned into spaces and the first letter capitalised (`first_pypi_release` becomes `First pypi release`). Export writes the first entry of `headers` if there is one, otherwise the default. Import matches headers without regard to case, accepting the default and every entry in `headers`. Within one table, no two fields may accept the same header (ignoring case), and none may be `ID`.
- **Multi-value cells** (multienum, multilink) are comma-separated.
- **Link cells.** Export writes the linked record's `name_field` value when that field is `unique` in its table, otherwise its ID. It also writes the ID when the name wouldn't name that record on import: a name two records share, a name that is another record's ID, or a name with a comma in a multilink cell. Import accepts either a unique name or an ID.
- **Derived columns** are ignored on import. Until derived rules are supported, export leaves them out, with a warning; once they are, export will write them with their computed values.

## Export

`watchbook export OUT.xlsx` ([cli.md](cli.md)) runs the built-in exporter, `xlsx`, unless `export.default` or `--exporter` names another (other exporters are plug-ins, described in [exporters.md](exporters.md)). It writes the register as the workbook people share, replacing any file at `OUT.xlsx` in one step:

- **`About`**, the cover sheet: the register's name, the Watchbook version that wrote it, the date of the last change and the ID of the last history event, and the number of records in each table. Until derived rules are supported, it ends by listing the derived columns left out, one row each, with its sheet in the first column and its header in the second.
- **One sheet per table**, in schema order, named by its label, with the `ID` column first and then each field in schema order. Rows are in the order of the number in their ID (`F999` before `F1000`). The header row and the `ID` column are frozen, and each header has a comment holding the field's description and what a cell may hold.
- **`Lists`**, a hidden sheet holding the values the dropdowns offer: every `enum` column offers its `vocab` and every `bool` column `TRUE` and `FALSE`. A `multienum` cell holds several values, which a dropdown can't, so its header comment lists them instead.

Only live records are written; retired ones stay in the store and the snapshot. A link to a retired record, or to one that doesn't exist, is written as the ID with a warning: no sheet holds that record, and importing the workbook keeps the ID and flags it, as `watchbook lint` flags it in the register. If a live record in the linked table is named that ID, import reads the cell as a link to that record instead, and the warning names it. Text is always written as text, so a value starting with `=` is never a formula. A date is written as an Excel date, except one before 1900-03-01 (which Excel misdates) or one that isn't a real date, which stays text. Fields and tables the schema doesn't name are left out, with a warning each.

A value a cell can't hold (more than 32,767 characters, a control character, or a value of the wrong kind for its field), or a table with more live records than a sheet holds (1,048,575 below the header), stops the export: every one is reported with its record and field, and nothing is written.

The same data gives the same workbook: the times inside it are the time of the register's last change, not the time of the export. Its parts are compressed, so two exports match byte for byte only when the same zlib wrote them; compare the unzipped parts to check that two workbooks hold the same.

## Seed import

The first import of a spreadsheet into an empty register writes records directly and is logged as one seed event. Seeded values carry no claim and show as "no claim yet" until a proposal with evidence is accepted for them. A later import is refused once the register has records (`store.not_empty`), unless `--replace` can still replace the seed ([ADR 9](adr/0009-replace-an-unused-seed.md)); new data comes in as proposals. See [ADR 5](adr/0005-agents-propose-people-accept.md).

`watchbook import FILE.xlsx` ([cli.md](cli.md)) reads each table from the sheet named by its label, ignoring case, or from the sheet `--sheet TABLE=SHEET` names. Headers are read from row 1, or the row `--header-row` gives, and matched to fields as described in [Spreadsheets](#spreadsheets). Rows above the header row are ignored, and so are rows with every mapped cell empty. A table with no sheet gets no records, and a chart sheet named like a table counts as no sheet (a chart sheet named with `--sheet` is refused); but a workbook in which no sheet is named after any table is refused, with the sheets it has and the labels expected.

Cells become stored values only where nothing is lost:

| Field type | A cell may hold |
|------------|-----------------|
| `text`, `longtext`, `url`, `enum` | text |
| `bool` | Excel's `TRUE` or `FALSE` |
| `date` | an Excel date with no time of day, stored as `YYYY-MM-DD`, or text |
| `multienum` | text, split on commas |
| `link`, `multilink` | the ID of a record in the workbook, or the value of its `name_field` when that field is `unique`; a multilink holds several, split on commas |

Spaces at either end of a text value or a list item are removed, and the report counts the cells this changed; a cell holding only spaces is empty. Empty cells are left out of the record. Anything else is a problem rather than a guess: a number in a text field (format the column as text and type the value again, or `6.10` arrives as `6.1`), a number in a date field (format the column as a date), a date with a time of day, text in a `bool` field, an empty item between commas, a formula (paste it as values), an Excel error such as `#N/A`, or a merged cell in a column import reads (the ID column or a field's column), since only the first cell of a merged range holds its value. Each ID must fit its table's `id_pattern` and appear once in the workbook. A link cell names a record by its ID, or by its `name_field` value when that is `unique`. A value that names no single record (no record, or a name two records share) is kept as written and flagged, as below. A value that is one record's ID and another's name is refused, since kept as written it would pass as the ID.

Import reports every problem in the workbook at once, with its sheet, row and header, and writes nothing unless the whole workbook imports, because the seed runs once and a row left out could never be seeded later. Columns whose header names no field, sheets no table is read from and tables with no sheet are reported but don't stop the import; derived columns are skipped too. A skipped column's cells are never read, so merged cells in it don't matter.

Values that convert but break the schema (a value outside its `vocab`, a missing `required` value, a repeated `unique` one, text over `max_len`, a URL that isn't `https://`, a date that isn't a real day, a link to no record) are imported as they are and flagged: import runs the same record validation as `watchbook lint`, in the same transaction as the seed, and reports each problem at its row and column. Lint warnings are reported too, and never count as problems. `--dry-run` reports the same flags without writing, and refuses a register that already has records, as the import would. Fix flagged values with proposals, as after `watchbook lint`.

A seed nobody has built on can be replaced with `watchbook import --replace` ([ADR 9](adr/0009-replace-an-unused-seed.md)): while the register's history is only its seed event, and it has no proposals, reviews, sources or claims, the seed is removed and the workbook seeded in its place.

## Snapshot

`watchbook snapshot` writes the register's full state to a folder as YAML (`watchbook_snapshot: 1`), and `watchbook restore` rebuilds a store from it ([ADR 3](adr/0003-sqlite-sqlalchemy-store-interface.md), [ADR 8](adr/0008-store-guarantees.md)). It is the register's backup and its readable history in git. The same state always gives the same bytes, so a change to one field shows as one changed line in its record file, plus new lines at the end of `history.yaml`.

```
snapshot/
  snapshot.yaml           watchbook_snapshot: 1
  records/<table>.yaml    one file per table
  history.yaml            every event, by ID
  proposals.yaml          every proposal, by ID
  reviews.yaml            every review, by ID
  sources.yaml            every source, by ID
  claims.yaml             every claim, by ID
  page_texts.yaml         the page text that claims and pending proposals cite, by ID (optional)
  candidates.yaml         every candidate in the inbox, by ID (optional)
```

`page_texts.yaml` holds only the page text that a claim, or a pending proposal, cites in its quote check ([ADR 13](adr/0013-page-text-in-the-snapshot.md)). Text that only rejected, superseded or stale proposals cite stays in the store but isn't written, so after a restore their quote checks name text that is no longer there. The folder belongs to Watchbook. Writing a snapshot replaces each of these files and removes a `records/*.yaml` file whose table has no records any more; other files are left alone. A folder that isn't empty and has no `snapshot.yaml` is refused, and so is a snapshot in a newer format. The default folder is `snapshot/` beside `watchbook.yaml`.

### Record files

Each file is a list of the table's records, retired ones included, sorted by ID. A record is its `id` followed by its stored field values in schema order (a record with a field named `id` can't be written, and the snapshot stops with `store.error`); derived fields are never stored, so they never appear. Fields the schema doesn't name (left behind by a schema change, [ADR 2](adr/0002-yaml-schema-generic-store.md)) come after the schema's fields in name order, and a table the schema doesn't name gets its own file; both are written with a warning, so nothing is lost. A retired record has a `# retired YYYY-MM-DD` comment above it, for people; restore ignores comments.

A record file holds no version or times. Restore rebuilds them from the history: each record event carries the `version` it gave the record, its creation time is its `create` event's (or the seed event's), and its last event gives its version and update time.

### Other files

Each is a list of rows sorted by `id`, one mapping per row, with keys in the order the store defines them. A key whose value is null is left out. Times are UTC to the microsecond, such as `2026-11-23T09:00:00.000000Z`.

### Writing style

Text a reader would take for another type (`"6.0"`, `"true"`, `""`), and text holding the character NEL (U+0085), which YAML would otherwise read as a line break, is in double quotes; other text is plain or quoted as YAML needs. Text over several lines is a `|` block. A list of plain values is written on one line (`tags: [api, async]`); everything else is in block style. Lines are never wrapped. Files are UTF-8 with Unix line endings. Snapshots are read with the YAML 1.2 core schema, as described in [Reading YAML](#reading-yaml).

### Restore

`watchbook restore DIR` reads and checks the whole snapshot before it touches the store, and reports every problem with its file and line (exit code 4, see [cli.md](cli.md)):

- **Shape:** every file is present (except `page_texts.yaml` and `candidates.yaml`, which snapshots written before page text or the inbox existed lack, and which read as empty) and a list of mappings; every key is known, every required key is there, and every value has its type.
- **Integrity:** IDs are unique (record IDs across all record files), and so are source URLs and page text hashes; every proposal and source a row names exists, and so does every page text that a claim or a pending proposal cites in its quote check; the seed event, if there is one, comes first and counts the records that have no create event; each record's events are a consistent history (one creation; retires and unretires alternating, starting with a retire, so a record is never retired or un-retired twice in a row; versions rising by one per change); and each field the history set holds that value in the record file. A change after a retire is allowed, since a retired record can still be updated. A record is retired, with the time of its last `retire` event, unless an `unretire` event follows it. The `unretire` op came after snapshot format 1 was first written; a snapshot without one is still a format 1 snapshot, and restores as before ([ADR 15](adr/0015-undoing-a-create-or-a-retire.md)). Event times aren't checked for order, because the store reads the wall clock, which a clock correction can move backwards. A seeded field nobody has changed has only the seed event behind it, so it isn't compared.

The store is then created if it is missing; an existing store must be empty, so a restore that failed part way can be run again. Restore writes no event of its own: the history comes back as it was, so snapshot, restore and snapshot again give the same files. Records may be in any order in a record file. Seeded records all share the seed's creation time, so after a restore they list in ID order.

Restore also checks every live record against the schema as it stands now, with the checks `watchbook lint` runs, and reports each problem as lint does. It restores those records as they were rather than refusing them: the schema can change after a record was written ([ADR 2](adr/0002-yaml-schema-generic-store.md)), and a backup must restore whatever the register held, as the seed import keeps records that fail validation.
