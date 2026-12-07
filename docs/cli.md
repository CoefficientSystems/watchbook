# The command line

Every `watchbook` command can print its result as JSON with `--json`, for agents and scripts. This page is the contract for that output and for exit codes. It applies to every command; each command's own data is described in its `--help`. The files the `schema` commands check are specified in [formats.md](formats.md), and the [README](../README.md#try-the-loop) and [examples/frameworks/DEMO.md](../examples/frameworks/DEMO.md) walk through the propose, check, review and export loop. The README's [schema section](../README.md#try-the-schema-commands) shows how problems are reported.

## Commands

| Command | Does |
|---------|------|
| `watchbook init [DIR] [--name NAME] [--from-xlsx FILE] [--json]` | Starts a project in `DIR` (default: the current folder, made if missing), the way `uv init` starts a `pyproject.toml`: writes `watchbook.yaml`, named `NAME` or after the folder, and a placeholder schema in `schema/register.yaml`, then creates the store. It also copies the bundled agent skills into `.claude/skills/`, one folder each, for agents such as Claude Code ([ADR 7](adr/0007-skills-shipped-in-package.md)). Refuses a folder that already has a `watchbook.yaml` and never overwrites a file; a `schema/register.yaml`, `.mcp.json` or skill already there is kept. With `--from-xlsx`, the schema is instead a draft read from the workbook, so that `watchbook import` reads the same workbook back: a table per sheet (except `About` and `Lists`), named after the sheet; a field per header in row 1; `id_pattern` from the `ID` column, or for a sheet with no rows yet a prefix no other sheet's starts with, from its name's letters if it can; and types guessed from the cells (`bool`, `date`, `url`, `link` or `multilink` as below, `enum` or `multienum` for a few repeated values, otherwise `text` or `longtext`). A column becomes a `link` to a sheet when every filled cell holds an ID from that sheet's `ID` column or a value from its name column (its first column with a different value in every row), and a `multilink` when its cells are comma-separated and every item does; the first such sheet in workbook order wins, and a sheet's name column never links. So a column that only happens to match another sheet's names is drafted as a link: change its type before importing. A column of numbers is refused, as import refuses it (`import.cell`): format the column as text first. Check the draft and write its descriptions before importing. `--from-xlsx` refuses a `schema/register.yaml` already there (`project.exists`), a file it can't read (`import.unreadable`), and a workbook with no headers (`import.sheet`), exiting with 1. It refuses a workbook that `watchbook import` would refuse with the same problems and exit 4, each at its sheet and row, listing every sheet's: such as a sheet with no `ID` column (`import.header`), or IDs that aren't capital letters then digits with one prefix per sheet, or whose prefix starts another sheet's (`import.id`). If a step fails, everything it made is removed again. `data` lists the files it `created`. |
| `watchbook skills install [--force] [--project DIR] [--json]` | Copies the bundled agent skills into the project's `.claude/skills/`, one folder each, as `watchbook init` does: for a register made before `init` did, or to refresh the skills after an upgrade. Adds any that are missing; a skill that differs from this version's is kept, so a person's edits survive, unless `--force` replaces it, overwriting any edits. A skill with a symbolic link on its path (`.claude`, `.claude/skills`, its folder or its `SKILL.md`) is never written, even with `--force`, since the link may lead outside the project. Exits 0 when it keeps skills, and refuses a folder with no `watchbook.yaml` (`project.not_found`). `data` holds `written`, `replaced`, `kept` (they differ) and `linked` (a symbolic link is on the path), the `SKILL.md` files in each case. |
| `watchbook lint [--table TABLE] [--project DIR] [--json]` | Checks every live record in the register, or in one table, against the schema as it stands now, with the same checks a write gets, and reports each problem with its record ID and field. Retired records are left out, but a link to one is reported. Lint warnings (text that matches a `lint.banned` pattern) are reported and never fail the command; any other problem exits with 3. On success, `data` gives the `project`, the number of `records` checked in each table, and any `warnings`. |
| `watchbook schema check [--project DIR] [--json]` | Loads `watchbook.yaml` and every schema file it names, and reports problems with their file and line. `data` holds the `project`, the `schema_files` read, the number of fields in each of the `tables`, and `warnings`. Until derived rules are supported, a config that names a `rules` module and a schema with derived fields each get a warning (on stderr without `--json`): the module isn't loaded and the fields, which it lists, aren't computed. Warnings don't change the exit code. |
| `watchbook schema show TABLE [--project DIR] [--json]` | Shows one table: its ID pattern, name field and fields. |
| `watchbook snapshot [DIR] [--project DIR] [--json]` | Writes the register's full state as YAML to `DIR` (default `snapshot/` in the project folder). The format is in [formats.md](formats.md#snapshot). Data the schema doesn't name is kept, with a warning on stderr, or in `data.warnings` with `--json`. |
| `watchbook import FILE [--sheet TABLE=SHEET]... [--header-row N] [--dry-run] [--replace] [--project DIR] [--json]` | Seeds an empty register from an XLSX workbook, as one seed event naming `review.reviewer` (or the OS user name). The rules are in [formats.md](formats.md#seed-import). The report lists the records per table, and the columns, sheets and tables that didn't map, in `data` with `--json`. Problems in the workbook exit with 4 and are located by `line` (the row) and `path` (`Sheet.Header`, or the sheet for a problem with the whole sheet); a file or sheet that can't be read exits with 1. Values that break the schema are imported and listed in `data.lint`, located the same way (without `--json`, on stderr), and the command exits with 0. `--dry-run` writes nothing and creates no store: it reports the same flags, finds the actor, and refuses a register that already has records, as the import would; with `--replace` it can't check whether the seed can be replaced, and says so. `--replace` replaces a seed nobody has built on yet ([ADR 9](adr/0009-replace-an-unused-seed.md)). If the store is created for the import and the seed then fails, the store is left empty, as `watchbook init` leaves it, and importing again fills it. |
| `watchbook export OUT [--exporter NAME] [--project DIR] [--json]` | Writes the register out with the exporter `--exporter` names, or else `export.default` (`xlsx` unless set). The built-in `xlsx` writes the live records to an XLSX workbook, replacing any file at `OUT` (which must end in `.xlsx`) in one step: a cover sheet, one sheet per table and a hidden sheet of dropdown values. The layout is in [formats.md](formats.md#export). Other exporters are plug-ins, from `export.exporters` in `watchbook.yaml` or an installed package, and decide whether `OUT` is a file or a folder ([exporters.md](exporters.md)). Then writes the snapshot to `snapshot/` if `export.snapshot_after_export` is on; if that fails, the command fails too, although the export was written. A failed exporter writes no snapshot, and what it left at `OUT` is up to it. `data` holds the `exporter` that ran, the `file` (or folder) it wrote, the `records` per table, `warnings` (what was left out or won't import back as stored, also on stderr without `--json`) and the `snapshot` folder, or `null`. |
| `watchbook restore DIR [--project DIR] [--json]` | Rebuilds the project's store from the snapshot in `DIR`, history and evidence included. The store is created if it is missing; one that exists must be empty. The whole snapshot is checked before anything is written. Records that break the schema as it stands now are restored as they were and listed as `watchbook lint` lists them: in `data.lint` with `--json`, otherwise on stderr; they don't change the exit code. |
| `watchbook search TABLE [--where FIELD=VALUE]... [--text TEXT] [--retired] [--project DIR] [--json]` | Lists a table's live records (and retired ones with `--retired`) whose fields hold the given values (a list field holds it among others) and, with `--text`, whose ID or a text value contains the text, ignoring case. An empty value matches an empty field. A bool field takes `true` or `false` (or `yes`, `no`, `1`, `0`). A filter no record could match is refused (exit 4) rather than matching nothing: a value of the wrong type, such as a bool that isn't one of those (`record.wrong_type`), or a derived field (`record.derived`), which is never stored. A value of the right type that breaks the field's other rules, such as a word outside its vocab, is searched for, since an imported or restored record can hold it. The MCP server's `search_records` makes the same checks. `data.records` lists each [record](#records-and-proposals). |
| `watchbook get ID [--project DIR] [--json]` | Shows one record. `data` holds the `record`, its `claims` (each with `field`, `value`, `quote`, `source`, `quote_check`, `proposal` and `recorded_at`), `linked_by` (each live record that links to it, as `rid` and `field`) and its `pending` proposals. Without `--json`, a checkable field is marked "no claim yet" unless a claim exists for the value it holds now (a claim for a value it no longer holds doesn't count). A retired record whose retire came with evidence has a claim whose `field` and `value` are `null`, shown as "Retired with evidence". |
| `watchbook proposals [--status STATUS] [--run RUN] [--table TABLE] [--rid ID] [--project DIR] [--json]` | Lists proposals: pending ones by default, or those with another status, or `all`. `data.proposals` lists each [proposal](#records-and-proposals). |
| `watchbook history ID [--project DIR] [--json]` | Shows a record's history, oldest first. A record seeded and not changed since starts with the seed event. `data.timeline` lists each entry with its `kind`. An `event` entry has `id`, `at`, `actor`, `op` (`seed`, `create`, `set`, `retire` or `unretire`), `field`, `before`, `after`, `version`, `proposal`, the proposal's `origin`, and the `claims` it recorded (each with `field`, `value`, `quote`, `source` and `quote_check`). A `claim` entry is evidence accepted for a value the record already held, which wrote no event: it has `at`, `actor` (the reviewer), `field`, `proposal`, `origin` and the `claim`. |
| `watchbook spot-checks [--project DIR] [--json]` | Reports how often people agreed with bulk accept on the proposals `review` held back to spot-check: one accepted as proposed is agreement; an edit or a rejection is a disagreement. `data` holds `checked`, `agreed`, `edited`, `rejected`, `agreement` (a fraction, or `null` before any spot-check) and `disagreements` (proposal IDs). |
| `watchbook propose set ID FIELD VALUE [--url URL --quote QUOTE [--title TITLE]] [--confidence high\|medium\|low] [--reason TEXT] [--run RUN] [--note TEXT] [--dry-run] [--project DIR] [--json]` | Proposes setting one field. `VALUE` is text; for a bool it is `true` or `false`, for a multienum or multilink a comma-separated list (or a JSON list), and an empty string clears the field. A `checkable` field needs `--url` and `--quote`: Watchbook fetches the page and checks the quote is on it (see [The quote check](#the-quote-check)). The value is checked against the schema first: a value that breaks it is refused (exit 4) and nothing is stored. A value the record already holds, with no evidence, is stored with status `already`. `data.proposals` holds the proposal. `--dry-run` runs every check, the quote check too, and stores nothing, not even the page text: `data.proposals` holds the proposal as it would be stored, with `id` and `created_at` null, and `data.dry_run` is true. |
| `watchbook propose create TABLE [--set FIELD=VALUE]... [--evidence 'FIELD=URL QUOTE']... [--id ID] [...]` | Proposes a new record. Each checkable field given a value needs `--evidence`, its URL then a space then the quote. The record gets the next free ID in its table (one past the highest used by any record or create proposal) unless `--id` names a free one. Takes `--confidence`, `--reason`, `--run`, `--note`, `--dry-run`, `--project` and `--json` as `set` does; a dry run shows the ID it would get if proposed now. A proposal made in between can take it. |
| `watchbook propose retire ID [--url URL --quote QUOTE] [...]` | Proposes retiring a record. Refused while live records link to it (`record.linked`). Retiring a record already retired is stored with status `already`. Evidence for a retire is checked and kept with the proposal; claims are kept for field values only, so accepting a retire records no claim. |
| `watchbook propose --jsonl FILE [--dry-run] [--project DIR] [--json]` | Proposes every line of a [JSON Lines file](#a-proposal-as-json), or of stdin with `-`, in one call. Every line is checked before anything is stored; if any is wrong, none is stored and each problem has its `line`. Each page is fetched once, however many lines cite it. `--dry-run` checks every line, quotes too, and stores none, as for `set`. Lines end at a line feed (a carriage return before it is dropped), so U+2028 and U+2029 inside a JSON string are kept. With a subcommand (`propose set`, `create` or `retire`), `--json`, `--dry-run` and `--project` go after the subcommand; given before it they are refused, rather than ignored. |
| `watchbook evidence recheck [ID]... [--project DIR] [--json]` | Fetches the pages again and reruns the quote check for pending proposals with evidence, every one or those named. This is how a `pending` check is finished: checks still `pending` are fetched first, so each recheck makes progress on them. A page not fetched within `evidence.batch_seconds` keeps the result it had, field by field for a create, and `timed_out` is `true`. `data.rechecked` lists each `proposal` with its result `before` and `after`, and `timed_out`. |
| `watchbook undo ID [--reason TEXT] [--project DIR] [--json]` | Proposes undoing an accepted proposal, as a proposal with origin `undo` that a person reviews like any other ([ADR 15](adr/0015-undoing-a-create-or-a-retire.md)). Undoing a `set` proposes setting the field back to the value it held before; when a claim stands behind that value, the undo carries the claim's evidence and quote check (marked `restored_from_claim`), so the value keeps its proof. Undoing a `create` proposes retiring the record it made: once accepted, the record is out of every list, search and export, though nothing is deleted and its ID stays taken. Undoing a `retire` proposes an `unretire`, which brings the record back as it was. An undo can itself be undone. An undo is never bulk accepted. Refused (`review.undo`) once the field, or for a create or a retire the record, has changed since the accept (saying which undo did it, when one did); with `record.retired` for a record retired since; and with `record.linked` when undoing a create while live records link to the record. Undoing an accept that changed nothing (it only added evidence) is stored with status `already`. |
| `watchbook review [--seed N] [--spot-check-rate R] [--i-am-human] [--project DIR] [--json]` | For people. Walks through pending proposals at the terminal ([ADR 10](adr/0010-reviewing-in-bulk.md)). The proposals eligible for bulk accept are set proposals (not creates, retires, unretires or undos, which a person decides one by one; [ADR 15](adr/0015-undoing-a-create-or-a-retire.md) says why) that the engine can vouch for: every quote `verified` with an exact match, the value still valid, no other pending proposal for the same field, and not stale; and for an enum, multienum, date or link value, the value appears in the passage the quote matched (the vocabulary value, the date in ISO or a common written form, or the linked record's ID or name), as a whole token, so `MIT` isn't found in `MIT-0` nor `1` in `1.5`. The proposer's confidence never counts. It prints the spot-check seed, then shows a random sample of the eligible proposals (`review.spot_check_rate`, rounded up) one by one as spot-checks; `--seed` repeats a sample. Then it offers to accept the rest of them in one go, listing each with its quote (and a create's fields), and says how many spot-checks you rejected or edited, if any. Then each remaining proposal is shown, including any you chose not to accept in one go, with its quote and quote-check result: `a` accepts, `r` rejects (asking for a note), `e` edits the value and accepts (set proposals only), `s` skips and `q` stops. Ctrl-D (or the end of input) stops the review as `q` does; each decision is saved as it is made. Each review records whether it was a spot-check or part of the bulk accept, with the seed. With `--json`, the prompts go to stderr and `data` holds the IDs `accepted`, `rejected` and `skipped` one by one, those accepted in `bulk`, and the `seed`. |
| `watchbook accept ID [--value VALUE] [--note TEXT] [--i-am-human] [--project DIR] [--json]` | For people. Accepts a proposal: the change is validated, written and logged, a claim is kept for each value that came with evidence, and other pending proposals for the same field become `superseded`, or `already` when they proposed the same value. `--value` accepts an edited value instead (set proposals only). Refused with `proposal.stale` if the record has moved on (the proposal is marked stale), `record.linked` for a retire while live records link to the record, or `record.unique` for an `unretire` when a live record has taken one of the record's unique values since. `data` holds the `proposal`, the IDs it made `superseded` and `already`, and `lint`: for an `unretire`, every way the record breaks the schema as it stands now, as `watchbook lint` lists them (empty for any other kind). Only a taken unique value refuses an `unretire`, since a retired record can't be fixed first; without `--json` the problems go to stderr, and `watchbook review` shows them before you decide. |
| `watchbook reject ID [--note TEXT] [--i-am-human] [--project DIR] [--json]` | For people. Rejects a proposal, keeping the note for whoever proposed it. `data` holds the `proposal`. |
| `watchbook mcp [--project DIR] [--json]` | Runs the MCP server over stdio, for a chat agent. It needs the `mcp` extra (`pip install --pre 'watchbook[mcp]'`); without it, the command fails with `mcp.not_installed`. The server offers read tools (`list_tables`, `describe_table`, `search_records`, `get_record`, `get_proposals`) and propose tools (`propose_change(rid, field, value, evidence?, reason?)`, `propose_record(table, fields, evidence?, rid?, reason?)`, `propose_retire(rid, reason, evidence?)`), and none that accepts, rejects, edits or deletes ([ADR 5](adr/0005-agents-propose-people-accept.md)). It offers less than `watchbook propose`: only what a chat agent needs to propose well. Proposals made through it have the origin `mcp`, and `proposer_meta` holds the MCP client's `client` name and `client_version` as it gave them on connecting. The tools' descriptions list each table's fields and their rules, from the schema. A tool's result is the same JSON as the matching command's `data` (the propose tools as `watchbook propose`, `describe_table` as `watchbook schema show`), except that `search_records` adds `more`, true when more records matched than `limit`, and `get_record` adds `fields`, its table's field rules; `list_tables` has no matching command. A refused call is a tool error whose text is `{"errors": [...]}`, each error with its `code` and `message` as below. An argument that breaks the tool's input schema, such as a `limit` below 1 or a value of the wrong type, is refused by the MCP layer before Watchbook sees it, so its text is FastMCP's validation message and has no code. The server reads `watchbook.yaml` and the schema once, when it starts, so restart it after changing either; records and proposals are read fresh on every call. Stdout carries the protocol, so with `--json` only an error before the server starts, such as a missing project or store, is printed as the envelope. |

`--project` (`-p`) is the folder that holds `watchbook.yaml`; it defaults to the current folder.

`review`, `accept` and `reject` are for people. Without an interactive terminal they refuse with `review.no_terminal`, unless `--i-am-human` is passed. This guards against an agent accepting its own work by accident; it isn't a security boundary ([ADR 5](adr/0005-agents-propose-people-accept.md)). They take the reviewer's name from `review.reviewer` in `watchbook.yaml`, else the OS user name.

## Records and proposals

A record, in `--json` output, is `{"id", "table", "data", "version", "retired", "updated_at"}`; `data` holds its stored field values (derived fields are never stored).

A proposal is:

```json
{
  "id": 1, "kind": "set", "status": "pending",
  "table": "frameworks", "rid": "F003", "field": "summary",
  "current_value": "A high-performance framework ...", "value": "A modern, fast framework ...",
  "fields": null,
  "evidence": {"url": "https://raw.githubusercontent.com/fastapi/fastapi/0.100.0/README.md",
               "quote": "FastAPI is a modern, fast (high-performance), web framework ..."},
  "quote_check": {"result": "verified", "checked_at": "2026-12-01T10:05:40Z",
                  "text_hash": "sha256:9f2c...", "matched_passage": "FastAPI is a modern, ...",
                  "exact": true},
  "confidence": "high", "confidence_given": "high",
  "reason": "Closer to the project's own wording.", "origin": "cli",
  "run": "demo", "note": "", "proposer_meta": {},
  "record_version": 1, "created_at": "2026-12-01T10:05:40Z"
}
```

- `kind` is `set`, `create`, `retire` or `unretire`. Only `watchbook undo` makes an `unretire`, when undoing a retire ([ADR 15](adr/0015-undoing-a-create-or-a-retire.md)); it has no evidence. A create has `fields` in place of `field` and `value`, its `rid` is the new record's ID, and its `evidence` and `quote_check` have one entry per field under `fields`, with the overall `result` beside them.
- `status` is `pending`, then `accepted` or `rejected` by a person; or, set by the engine, `stale` (the field changed after the proposal was made), `superseded` (another proposal for the same field was accepted) or `already` (the record already holds the value, or a proposal for the same value was accepted).
- `confidence` is the proposer's (`confidence_given`), shown as `low` while a quote isn't verified. It is information for the reviewer and never decides anything.
- `bulk`, in the proposals `watchbook proposals`, `watchbook get`, `get_proposals` and `get_record` list, says whether `watchbook review` would offer a pending proposal to accept in one go or hold it back as a spot-check (`offered`), and if not, why (`reasons`, sentences for people, as review shows them: don't branch on their wording). A person decides either way. It is worked out on read, so a new competing proposal or a change to the record can turn it false, and it is `null` for a decided proposal.
- `origin` is where the proposal came in, set by Watchbook, never by the proposer ([ADR 10](adr/0010-reviewing-in-bulk.md)): `cli` for `watchbook propose`, `mcp` for the MCP server, or `undo` for an undo, whose `proposer_meta.undoes` names the proposal it reverses. Anything a proposer says about itself (the agent, the model) goes in `proposer_meta`.

A claim's `quote_check` is the proposal's result for that field. When a person edited the value before accepting it, the quote was checked for the proposed value rather than the one written, so the claim's `quote_check` also has `"edited": true`.

### A proposal as JSON

One line of `propose --jsonl` is an object with `kind` and, for a set, `rid`, `field` and `value`; for a create, `table`, `fields` and optionally `rid`; for a retire, `rid`. It may also have `evidence` (`{"url", "quote", "title"}`, or for a create an object of field names, each with its own), `confidence`, `reason`, `run`, `note` and `proposer_meta` (any object, such as the agent, model and skill version). Values are JSON in the shape the store keeps: a list for a multienum or multilink, `true` or `false` for a bool, dates as `YYYY-MM-DD` text.

```json
{"kind": "set", "rid": "F003", "field": "licence", "value": "L002", "evidence": {"url": "https://raw.githubusercontent.com/fastapi/fastapi/0.100.0/LICENSE", "quote": "The MIT License (MIT)"}, "confidence": "high", "reason": "The LICENSE file says so.", "run": "licences-2026-12-01", "proposer_meta": {"agent": "claude-code"}}
```

### The quote check

For a proposal with evidence, Watchbook fetches the page (following redirects, within `evidence.timeout_seconds` and `evidence.max_bytes`, as `watchbook/<version>`; the pages one call cites are fetched in parallel, each once, within `evidence.batch_seconds`), extracts the text a reader sees (HTML without scripts and styles, read in the character set the server declares or, failing that, the page's `<meta>` tag, a PDF's text layer, plain text and JSON as served, Markdown as it renders (CommonMark, with tables) and reStructuredText without its markup), and looks for the quote, ignoring differences in spacing, quotation marks and dashes, and then in case and punctuation ([ADR 6](adr/0006-deterministic-quote-check.md), [ADR 11](adr/0011-quote-check-revised.md)). `quote_check.result` is:

- `verified`: the quote is on the page. `matched_passage` is the text it matched, `text_hash` names the page text kept in the store, and `exact` is `false` when it matched only with case and punctuation ignored (such a proposal is never bulk accepted);
- `not_found`: the page was read but the quote isn't on it. `reason` says why, and suggests another page when this one seems to need JavaScript, which Watchbook doesn't run;
- `fetch_failed`: the page couldn't be read: an error status, a fetch over `evidence.timeout_seconds` (a limit on the whole fetch, however slowly the page arrives), a body over the size limit, content with no text (an image), or an address Watchbook doesn't fetch. `reason` says which;
- `pending`: the page wasn't fetched within `evidence.batch_seconds`. `reason` says so; `watchbook evidence recheck` finishes the check. A pending proposal is never bulk accepted;
- `not_required`: no evidence was given, for a field that isn't checkable.

A quote must be at least 16 characters long. A proposal whose quote didn't verify is still stored, for a person to decide.

Watchbook doesn't fetch internal addresses ([ADR 12](adr/0012-fetcher-network-policy.md)): loopback, private, link-local (including cloud metadata), shared, unique-local, multicast and reserved addresses, in IPv4 and IPv6, nor `localhost`. It checks the cited URL and every redirect, and refuses a host with any internal address. List an intranet host, domain or network a project needs in `evidence.allow_hosts` ([formats.md](formats.md)). Proxy environment variables (`HTTP_PROXY`, `HTTPS_PROXY`) are ignored.

For tests and offline demos, setting the environment variable `WATCHBOOK_RECORDED_PAGES` to a recorded pages manifest (see `examples/frameworks/fixtures/`) makes the quote check read those pages instead of the network; any other URL fails to fetch.

## JSON output

With `--json`, a command prints exactly one JSON object on stdout and nothing else:

```json
{"ok": true, "data": {...}, "errors": []}
```

- `ok` is `true` when the command succeeded and `false` otherwise. Check it first.
- `data` holds the result on success and is `null` on failure.
- `errors` is empty on success. On failure, each error has a `code` and a `message`, and, when the problem is in a file, `file` (an absolute path), `line` (counting from 1) and `path` (the dotted key path inside the file, such as `tables.frameworks.fields.name.type`, or `""` for the whole file).

A problem with a record, from `watchbook lint` or `watchbook export`, has `rid` (the record's ID), `field` (the field's name, or `null` for the record as a whole), `value` (for a link problem, the ID at fault, since a multilink holds several; otherwise `null`) and `severity` (`error` or `warning`) instead of `file`, `line` and `path`. When lint finds an error, `errors` lists the warnings too, each with `severity` `warning`.

Codes are stable and are the thing to branch on; messages are for people and may change. A missing key is reported at the line of the mapping it is missing from.

Warnings never change the exit code. `watchbook lint` gives each warning as a problem with a code, as above, but `watchbook export`, `watchbook snapshot` and `watchbook schema check` give theirs as plain strings in `data.warnings`, for people to read: don't branch on their wording. [Issue #13](https://github.com/CoefficientSystems/watchbook/issues/13) tracks giving them codes too.

`schema check` reports every problem at the first layer that fails: the config, then each schema file's shape and its own tables, then rules across tables. Fixing those may reveal problems in a later layer.

Without `--json`, results go to stdout and problems go to stderr, one per line, as `file:line: path: message`, with the file relative to the current folder when it is inside it. `watchbook lint` writes each problem as `ID.field: message`, with `warning: ` in front of a lint warning, and ends with a count of records, errors and warnings on stdout. Messages suggest the closest valid name for a likely typo ("did you mean 'required'?") and say how to fix common YAML mistakes.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success. A command with nothing to do, such as `review` with nothing pending, succeeds too. |
| 1 | The command could not do its job: for example no `watchbook.yaml` in the project folder, an unknown table or record, a proposal that is stale or already decided, a retire refused because records link to the record, or `accept` run without a terminal. |
| 2 | The command was called wrongly (a missing argument or an unknown option). This comes from the argument parser, and its message is plain text even with `--json`. |
| 3 | The config or schema is invalid, or `watchbook lint` found a record that breaks the schema. With `--json`, `errors` lists every problem. |
| 4 | Input data is invalid: for example a snapshot with a broken file or a reference that doesn't resolve, a spreadsheet with a repeated ID or a link that is one record's ID and another's name, or a proposal whose value breaks the schema or that lacks the evidence it needs. With `--json`, `errors` lists every problem, with its file and line, or its `rid`, `field` and (for `propose --jsonl`) `line`. |

## Error codes

The full list. A test fails if the code produces any other.

| Code | Meaning |
|------|---------|
| `project.not_found` | There is no `watchbook.yaml` in the project folder. |
| `project.exists` | `watchbook init` was run in a folder that already has a `watchbook.yaml`, or with `--from-xlsx` in one that already has a `schema/register.yaml`. |
| `project.io` | `watchbook init` or `watchbook skills install` can't make a file or folder: permissions, a full disk, or a file where a folder should be. |
| `project.no_reviewer` | A command must name the person running it, but `review.reviewer` isn't set and the OS user name can't be read. |
| `schema.unknown_table` | The named table isn't in the schema. |
| `schema.unreadable` | A file can't be read: permissions, a broken link, a folder, or text that isn't UTF-8. |
| `schema.yaml` | A file isn't valid YAML, holds more than one document, uses a tag the loader doesn't accept, has an alias that points into the value holding it, has aliases that add more than 100000 values, or nests too deeply. |
| `schema.duplicate_key` | A key appears twice in the same mapping. |
| `schema.no_files` | A glob in `schema` matches no file. |
| `schema.missing` | A required key is missing. |
| `schema.unknown_key` | A key isn't part of the format. |
| `schema.not_a_mapping` | A mapping of keys to values was expected. |
| `schema.not_a_list` | A list was expected. |
| `schema.wrong_type` | A value has the wrong type, such as a number where text is expected. |
| `schema.not_allowed` | A value isn't one of the allowed values, such as an unknown field type or format version. |
| `schema.empty` | A value that must not be empty is empty or only spaces, or a file has no content. |
| `schema.out_of_range` | A number is outside its allowed range. |
| `schema.invalid` | Any other value the format doesn't accept. |
| `schema.duplicate_table` | A table is defined in more than one schema file. |
| `schema.name` | A table or field name isn't lower_snake_case, or an exporter name in `export.exporters` isn't lowercase letters, digits, `-` and `_`, starting with a letter. |
| `schema.id_pattern` | An ID pattern is malformed, or its prefix overlaps another table's. |
| `schema.name_field` | `name_field` doesn't name a field of the table. |
| `schema.label` | A label isn't a valid sheet name, two tables share a label, or a label is a sheet the export writes itself (`About` or `Lists`). |
| `schema.headers` | Two fields accept the same spreadsheet header, a field accepts `ID`, or a header alias is empty or padded with spaces. |
| `schema.vocab` | A `vocab` is missing, misplaced, repeats a value, or has a comma in a multienum value. |
| `schema.to` | A `to` is missing, misplaced, or names a table that doesn't exist. |
| `schema.max_len` | `max_len` is on a type that doesn't allow it. |
| `schema.unique` | `unique` is on a type that doesn't allow it. |
| `schema.derived` | A derived field is also `required`, `checkable` or `unique`, or has a `max_len`. |
| `schema.pattern` | A lint pattern isn't a valid regular expression. |
| `record.id` | A record ID doesn't fit its table's ID pattern. |
| `record.unknown_field` | A record has a field its table doesn't define. |
| `record.derived` | A record holds a value for a derived field, which is never stored. |
| `record.required` | A required field has no value. None, an empty string and an empty list all count as no value. |
| `record.wrong_type` | A value has the wrong type for its field, such as a number in a text field or text in a multienum. |
| `record.line_break` | A `text` value has a line break; `longtext` allows them. |
| `record.max_len` | A text or longtext value is longer than its `max_len`. |
| `record.date` | A date isn't a real day written `YYYY-MM-DD`. |
| `record.url` | A URL isn't an `https://` URL with a host. |
| `record.vocab` | An enum or multienum value isn't in the field's `vocab`. |
| `record.link` | A link names an ID that isn't in the `to` table, doesn't exist, or is retired. |
| `record.unique` | A unique field's value is already used by another record in the table. |
| `record.lint` | A text value matches a `lint.banned` pattern. This is a warning: it never blocks a write. |
| `record.not_found` | No record has the ID given. |
| `record.retired` | The record is retired, so a field can't be set on it (propose a new record instead), and a change to it can't be undone, nor the create that made it. |
| `record.linked` | The record can't be retired while live records link to it. The message lists each as `ID.field`. |
| `store.not_found` | There is no store at the project's `store` URL yet. `watchbook init` makes one for a new project; in a project that already has a `watchbook.yaml`, the seed import or `watchbook restore` makes it. |
| `store.busy` | The store stayed locked by another process for longer than the busy timeout; try again. |
| `store.format` | The store was made by a newer Watchbook, isn't a Watchbook store, or lacks a table or column this Watchbook uses because an earlier build made it; delete it and create it again, as for `store.not_found`. |
| `store.error` | Any other problem with the store: it can't be created or opened because the database is damaged, read-only or full, or the store URL is one Watchbook can't use. |
| `store.not_empty` | The store already holds data, so it can't be restored into. |
| `store.conflict` | Another process changed the record while this command was writing it; run the command again. |
| `proposal.invalid` | A proposal is malformed: an invalid `--confidence`, `--set` or `--evidence` value, not a JSON object, an unknown key, a `kind` that isn't `set`, `create` or `retire` (an `unretire` comes only from `watchbook undo`), a value of the wrong type for a key, or keys that don't fit its kind (a `set` has `field` and `value`, a `create` has `fields`). Also editing a proposal that isn't a `set`. |
| `proposal.not_found` | No proposal has the ID given. |
| `proposal.not_pending` | The proposal has already been decided (accepted, rejected, superseded, stale or already), so it can't be decided again. Also a proposal found to be already done when it was accepted: its status becomes `already`. |
| `proposal.stale` | The record changed after the proposal was made, so the proposal no longer applies; its status becomes `stale`. Propose again against the current value. |
| `evidence.missing` | A `checkable` field was proposed without evidence, or the evidence has no quote or no `http://` or `https://` URL. |
| `evidence.quote_short` | A quote is shorter than 16 characters after normalising, so it could match a page by chance. |
| `evidence.recorded` | `WATCHBOOK_RECORDED_PAGES` names a recorded pages manifest that can't be read: it is missing, isn't JSON, or isn't a list of pages with a `url` each. |
| `review.no_terminal` | `review`, `accept` or `reject` was run without an interactive terminal. These commands are for people; pass `--i-am-human` only when a person is running them. |
| `review.undo` | The change can't be undone: the proposal wasn't accepted, or its field (for a create or a retire, its record) has changed since (the message names the undo, if one did it). |
| `snapshot.not_a_snapshot` | The folder isn't a snapshot: it is missing, is a file, or is not empty and has no `snapshot.yaml`. |
| `snapshot.format` | `snapshot.yaml` names a snapshot format this Watchbook doesn't read. |
| `snapshot.invalid` | A snapshot file is missing, isn't valid YAML, or has an item, key or value the format doesn't accept. |
| `snapshot.integrity` | The snapshot's files disagree: a repeated ID, a reference to a row that isn't there, a history that doesn't add up, or a record file that differs from what its history set. |
| `snapshot.io` | A snapshot file or folder can't be read or written: permissions, a full disk, or text that isn't UTF-8. A file restore can't read is listed with the snapshot's other problems (exit code 4), as `schema.unreadable` is with the schema's (exit code 3); a snapshot that can't be written exits with 1. |
| `import.unreadable` | The spreadsheet can't be opened as XLSX: it is missing, unreadable or damaged. |
| `import.sheet` | `--sheet` names a sheet the workbook doesn't have or a chart sheet, two tables would be read from one sheet, or no sheet is named after any table; or `watchbook init --from-xlsx` found no sheet with headers. |
| `import.header` | A sheet's header row is empty, has no `ID` column or two of them, or has two columns for one field. |
| `import.id` | A row's ID is missing, isn't text, doesn't fit its table's ID pattern, or repeats an ID used elsewhere in the workbook. |
| `import.cell` | A cell can't be imported without guessing: a value of the wrong kind for its field (a number in a text field, a date with a time, text in a TRUE/FALSE field), an empty item in a comma-separated list, a formula, an Excel error, or a merged cell in a column import reads. |
| `import.link` | A link cell names one record by its ID and another by its name, so import can't tell which is meant. A link that names no single record is imported and flagged instead. |
| `import.empty` | Sheets match tables, but no row below the header row maps to a record. Reported at the header row. |
| `export.io` | The export can't be written: its name doesn't end in `.xlsx`, its folder doesn't exist, the file can't be written (permissions, a full disk), or the workbook openpyxl wrote can't be made reproducible (a Watchbook bug; please report it). A plug-in exporter reports a target it can't write with this code too. Exits with 1. |
| `export.unknown` | No exporter has the name `--exporter` or `export.default` gives: it isn't built in, in `export.exporters`, or registered by an installed package. The message lists the names there are. Exits with 1. |
| `export.duplicate` | The exporter's name is defined in more than one place (built in, `export.exporters`, installed packages); the message lists each. Rename one in `watchbook.yaml`, or remove a package. Exits with 1. |
| `export.plugin` | The exporter's code can't be loaded (its module is missing, raises while it is imported, lacks the named attribute, or is hidden by a module of the same name Python already loaded), or what it names isn't an exporter (a class rather than an instance, or something with no `export` method). Exits with 1. |
| `export.failed` | The exporter raised an error while exporting, tried to write to the store, reported an error with a code other than `export.io` or `export.cell`, or returned something other than what it wrote; the message names the exporter, the error and where in its code it happened. No snapshot is written. Exits with 1. |
| `export.cell` | A value in the register can't be held by a spreadsheet cell: it has more than 32,767 characters, holds a control character, or isn't the kind of value its field takes. Also a table with more live records than a sheet holds, reported at the first record that doesn't fit, with `field` `null`. Each is a record problem, with its `rid` and `field`; nothing is written. Exits with 4. |
| `mcp.not_installed` | `watchbook mcp` was run without the MCP server installed: install `watchbook[mcp]`. Exits with 1. |
