# Watchbook: domain context

Watchbook keeps a shared research register true over time. Agents propose additions and corrections, each with its source and a verbatim quote, and from v0.2 they also watch sources for new things. Nothing changes until a person accepts it. People get a spreadsheet; agents get a CLI and an MCP server.

This describes the design; the engine is still being built (see the [README](README.md)). The decisions behind these words are in [docs/adr/](docs/adr/README.md), and [examples/frameworks/](examples/frameworks/README.md) shows them in a small register.

It adds three things a one-off chat answer can't:

- **Memory:** one structured, linked master copy.
- **Vigilance (from v0.2):** new things in the world arrive as proposals.
- **Proof:** every value traces to a quote someone signed off.

## Engine and implementation

Watchbook is the engine. A project that uses it (an implementation) lives in its own repository and supplies the schema YAML, derived-field rules, custom exporters, watch definitions and project-specific agent skills. If something is generic, it belongs in the engine; if it names one project's things, it belongs in the implementation.

## Glossary

- **Register:** a set of typed, linked tables that one project keeps current. Its spreadsheet export is what people usually share.
- **Table:** one kind of thing in a register (for example frameworks, licences, releases), defined in the schema.
- **Record:** one row in a table, with a stable ID such as `F003`. IDs are unique across the whole register; each table has its own prefix.
- **Field:** one column. Schema version 1 has nine types: text, longtext, bool, date, url, enum, multienum, link and multilink.
- **Link:** a field that points to records in another table. Links must resolve; back-links are derived, never stored twice.
- **Schema:** the YAML file that defines tables and fields, versioned as `watchbook_schema: 1`. See [docs/formats.md](docs/formats.md).
- **Schema check:** `watchbook schema check`, which loads the config and schema and reports each problem with its file, line and an error code. The codes are a closed list in [docs/cli.md](docs/cli.md).
- **Proposal:** a suggested change (set a field, create a record or retire a record) with evidence and a confidence. An undo of a retire is a fourth kind, an unretire, which only undo proposes ([ADR 15](docs/adr/0015-undoing-a-create-or-a-retire.md)). Its status is pending, accepted, rejected, stale, superseded or already. Its **origin** is where it came in (`cli`, `mcp`, `undo` and so on), which Watchbook sets; a proposer can't claim one ([ADR 10](docs/adr/0010-reviewing-in-bulk.md)).
- **Evidence:** a source URL and a verbatim quote supporting a proposal.
- **Source:** a cited page, stored once by its normalised URL and shared by every claim that cites it.
- **Vocabulary:** the allowed values of an enum or multienum field, listed in the schema.
- **Checkable field:** a field that can only change with evidence.
- **Quote check:** the engine fetches the source itself, extracts the text a reader would see (Markdown rendered, reStructuredText markup stripped) and confirms the quote appears in it ([ADR 6](docs/adr/0006-deterministic-quote-check.md), [ADR 11](docs/adr/0011-quote-check-revised.md)). Quotes must be at least 16 characters. The result is `verified` (exactly, or only with case and punctuation ignored), `not_found`, `fetch_failed`, or `pending` when the page wasn't fetched in time. It never fetches internal addresses unless the project allows them. This is deterministic code, not a model.
- **Page text:** the text the quote check read from a page, stored once per hash so a reviewer can read a quote in context and a recheck still works after the page changes. Only text that a claim or a pending proposal cites goes in the snapshot ([ADR 13](docs/adr/0013-page-text-in-the-snapshot.md)).
- **Claim:** the evidence stored behind an accepted value: source, quote, quote-check result, date and the page text that was checked. Evidence for retiring a record is kept as a claim on no field.
- **Confidence:** high, medium or low, given by the proposer with a short reason. Shown to the reviewer; never decides anything on its own. The quote check can lower it.
- **Bulk accept:** accepting many proposals at once. Only set proposals (not creates, retires, unretires or undos) whose quote is verified with an exact match, whose value is valid (and, for a short closed value such as an enum, date or link, appears in the quote) and which have no conflict and aren't stale are eligible. A random sample is held back and reviewed one by one first, as **spot checks**; each review records whether it was a spot check or part of the bulk accept, and the sample's seed ([ADR 10](docs/adr/0010-reviewing-in-bulk.md)).
- **Review:** a person's decision on a proposal: accept, edit then accept, or reject, with a note. `watchbook review` walks the pending queue at a terminal; agents can't decide ([ADR 5](docs/adr/0005-agents-propose-people-accept.md)).
- **Undo:** reverting an accepted change by proposing its reverse (origin `undo`), which goes through review like any other proposal, so history is never rewritten. Undoing a set restores the field's earlier value; undoing a create retires the record; undoing a retire un-retires it, bringing it back as it was. It is refused once the record or field has moved on since ([ADR 15](docs/adr/0015-undoing-a-create-or-a-retire.md)).
- **apply_change:** the only path that writes to the register. Accepting a proposal calls it.
- **Stale:** a proposal whose target changed after it was made. Staleness is per field: an edit to another field of the same record leaves a proposal valid ([ADR 8](docs/adr/0008-store-guarantees.md)).
- **Derived field / rule:** a value computed on read by a Python function in the implementation, never by a model and never stored. The engine doesn't compute them yet ([roadmap](ROADMAP.md)): `watchbook schema check` warns about derived fields and a `rules` module, and export leaves derived columns out.
- **Lint rule:** a style check on text values, such as a banned pattern. (A field's maximum length is a property of the field, not a lint rule.)
- **History:** the append-only log of every change: who, when, before, after and which proposal. The store writes it with each change, so no record changes without it. The one exception is replacing a seed nobody has built on, which removes the seed event and writes a new one ([ADR 9](docs/adr/0009-replace-an-unused-seed.md)).
- **Exporter / importer:** a plug-in that writes the register out (for example XLSX) or reads it in.
- **Store:** where a register's records, history, proposals, reviews, sources, claims, the page text behind them and the inbox's candidates are kept: one SQLite file per register, behind a narrow internal interface. See [docs/store.md](docs/store.md).
- **Snapshot:** a deterministic YAML dump of the register's full state (records, claims, proposals and history), so git shows a readable diff and restore can rebuild everything.
- **Seed import:** the one-off initial import from a spreadsheet into an empty register, logged as a single seed event that is the history of every seeded value until it changes. Seeded values show as "no claim yet" until evidence for them is accepted.
- **Source adapter:** code that searches one source, such as a news feed, GitHub or arXiv, and maps each result to a candidate itself. Not a **source**, which is a page cited as evidence. See [docs/sources.md](docs/sources.md).
- **Candidate:** something a source adapter found, with its title, URL and other IDs, that might belong in the register. Candidates wait in the **inbox**.
- **Triage:** deciding once what to do with a candidate: propose a record from it, citing its URL, or dismiss it with a reason. Agents may triage, since a candidate isn't part of the register; the proposal is still reviewed by a person ([ADR 17](docs/adr/0017-agents-triage-the-inbox.md)).
- **Watch (v0.2):** a configured search over sources for one table, run on a schedule. Its results are candidates.
