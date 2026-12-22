# Architecture decision records

Short records of Watchbook's design decisions: the context, the decision and its consequences.

Each ADR starts as **Proposed**. It becomes **Accepted** when the maintainer signs it off. To change an accepted ADR, open an issue and propose a new ADR that supersedes it; a proposed ADR can still be revised in place.

The formats these decisions rest on are specified in [docs/formats.md](../formats.md), and the CLI contract in [docs/cli.md](../cli.md).

| ADR | Decision |
|-----|----------|
| [0001](0001-framework-agnostic-core.md) | A framework-agnostic core |
| [0002](0002-yaml-schema-generic-store.md) | A declarative YAML schema over a generic record store |
| [0003](0003-sqlite-sqlalchemy-store-interface.md) | SQLite through SQLAlchemy, behind a narrow store interface |
| [0004](0004-agent-driven-no-llm-calls.md) | Agent-driven, with no LLM calls in the engine |
| [0005](0005-agents-propose-people-accept.md) | Agents propose; people accept |
| [0006](0006-deterministic-quote-check.md) | A deterministic quote check in the core |
| [0007](0007-skills-shipped-in-package.md) | Agent skills ship inside the package |
| [0008](0008-store-guarantees.md) | What the store guarantees |
| [0009](0009-replace-an-unused-seed.md) | A seed nobody has built on can be replaced (proposed; supersedes part of ADR 8) |
| [0010](0010-reviewing-in-bulk.md) | Reviewing in bulk: spot-checks first, marked decisions, tighter eligibility (supersedes part of ADR 5) |
| [0011](0011-quote-check-revised.md) | The quote check, revised: whole-page text, rendered Markdown, labelled loose matches, time limits (supersedes part of ADR 6) |
| [0012](0012-fetcher-network-policy.md) | What the quote check may fetch: no internal addresses, an allowlist, no proxies |
| [0013](0013-page-text-in-the-snapshot.md) | Only cited page text goes in the snapshot (supersedes part of ADR 8) |
| [0014](0014-exporter-plug-ins.md) | Exporter plug-ins: one interface for the built-in workbook and project exporters, names defined once (proposed) |
| [0015](0015-undoing-a-create-or-a-retire.md) | Undoing a create or a retire: an `unretire` in the store, store format 2, and bulk accept revisited (proposed; supersedes part of ADRs 8 and 10) |
| [0016](0016-serving-the-review-ui.md) | Serving the review UI locally: loopback by default, Host and cross-site checks, and what `--allow-remote` exposes (proposed) |
| [0017](0017-agents-triage-the-inbox.md) | Agents triage the inbox: proposing from or dismissing a candidate isn't a change to the register (proposed; supersedes part of ADR 5) |
| [0018](0018-what-adapters-may-fetch.md) | What source adapters may fetch: ADR 12's address checks for every adapter request, so agents may name any public feed; redirects only without a credential, no allowlist or proxies yet (proposed; extends ADR 12) |
