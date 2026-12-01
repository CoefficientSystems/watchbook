# 2. A declarative YAML schema over a generic record store

- Status: Accepted
- Date: 2026-11-17

## Context

Every register has different tables and fields, and they change as a project learns. Generating a database table per register table would mean a migration for every schema change, which is slow for people and error-prone for agents.

## Decision

Each project describes its register in a YAML schema: tables, an ID pattern per table, and typed fields with properties such as required, unique, vocabulary, maximum length, checkable, derived and spreadsheet header aliases. The full format is in [docs/formats.md](../formats.md).

Version 1 has nine field types: text, longtext, bool, date (day precision), url, enum, multienum, link and multilink. Types are added only when a real register needs one.

The store keeps every record in one generic shape: table, ID and the field values as JSON. The schema is loaded into pydantic models at runtime and validates every write.

- **IDs** are unique across the whole register. Each table's ID pattern has its own prefix, and the schema loader rejects prefixes that overlap, so an ID alone always names one record.
- **Links** must resolve. Back-links are derived on read and never stored.
- **Derived fields** are computed on read by the project's Python rules and never stored, in the same way as back-links. A derived value can't go stale when a record it depends on changes.

The format carries a version from the start: `watchbook_schema: 1`.

## Consequences

- Changing a schema needs no database migration.
- Validation lives in Watchbook, not the database, so every write must go through the core services.
- Derived values cost a rule call on every read. Registers are small, so this is cheap; caching can come later without changing the format.
- From the first public release the schema format is a public contract. Breaking changes need a new format version and a migration path, so the format starts small and grows only for real needs.
- Field descriptions in the schema double as documentation for agents, and feed the MCP tool descriptions.
