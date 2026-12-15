# Watchbook: notes for agents

Watchbook is a BSD-3 Python engine for living research registers. Read [CONTEXT.md](CONTEXT.md) for the domain words, [docs/adr/](docs/adr/) for design decisions, [docs/formats.md](docs/formats.md) for the config and schema formats, [docs/cli.md](docs/cli.md) for the CLI's `--json` output, exit codes and error codes, and [docs/store.md](docs/store.md) for reading and writing a register through the store. [ROADMAP.md](ROADMAP.md) says what's planned, and [CONTRIBUTING.md](CONTRIBUTING.md) how the project plans in public and how a release is made. Don't reopen an ADR in code; propose a superseding ADR instead.

## Quality gates (all must pass before a change is done)

```sh
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest
```

## Layout

`schema`, `store`, `cli`, `init` and `evidence` are implemented; `core` has validation, lint, proposals, decisions, the bulk-accept policy, history, undo and triaging the inbox; `io` has the YAML snapshot and the XLSX import and export; `mcp` has the MCP server; `sources` has the source adapter interface and fills the inbox; `skills` has `watchbook-schema`, `watchbook-import`, `watchbook-research`, `watchbook-review` and `watchbook-export`; and `web` has the app `watchbook serve` runs (base templates, static files, the Host and cross-site guards of ADR 16), with a read-only list of pending proposals until the review queue and record browser fill it.

```
src/watchbook/
  cli/       Typer app; every command gets --json (contract in docs/cli.md)
  schema/    YAML schema loader and pydantic models
  store/     narrow store interface and the SQLAlchemy Core store
  core/      propose, review, apply_change, links, rules, lint
  evidence/  fetch, text extraction, quote matching
  mcp/       FastMCP server: read, propose and triage tools only
  web/       FastAPI + Jinja + htmx review UI
  io/        XLSX import/export, snapshots, exporter plug-ins
  init/      `watchbook init` scaffold
  sources/   source adapters and filling the candidate inbox
  skills/    bundled Agent Skills
examples/frameworks/   synthetic example register; the shared test fixture
docs/adr/              architecture decision records
docs/formats.md        config and schema format spec
docs/cli.md            CLI contract: --json envelope, exit codes, error codes
docs/store.md          the store: opening, records, transactions, history, errors
docs/sources.md        writing a source adapter, and the inbox it fills
```

## Rules

- **No client content.** No client or project names, real register data or confidential material anywhere: code, fixtures, docs, skills or commit messages. Use `examples/frameworks/`. See [CONTRIBUTING.md](CONTRIBUTING.md).
- **No internal references.** No tracker IDs (`WB-n`), private pull request numbers or internal document names in code, tests, docs, the changelog or commit messages, since the source and tests are published; only a PR description may name one, beside the plain-words reason. A test catches tracker and planning IDs. See [CONTRIBUTING.md](CONTRIBUTING.md#1-no-client-content).
- **Provenance.** Never copy code from copyleft or third-party-owned sources; reimplement ideas. Note ported code in the commit message.
- **Agents propose; people accept.** The MCP server and the bundled skills never offer accept; the CLI's accept commands refuse to run without a terminal. `apply_change` is the only write path, apart from the logged seed import. See [ADR 5](docs/adr/0005-agents-propose-people-accept.md).
- **No LLM calls in the engine.** Derived values come from project Python rules, computed on read and never stored; never from a model. Rules aren't supported yet ([ROADMAP.md](ROADMAP.md)), so say so wherever derived values come up, as "until derived rules are supported".
- **Tests never touch the network.** Use recorded fixtures. Never edit a page in `examples/frameworks/fixtures/pages/`; re-record it with `fixtures/record.py` (see the [example's README](examples/frameworks/README.md)).
- **The CLI contract is public too**, specified in [docs/cli.md](docs/cli.md): the `--json` envelope, exit codes and a closed list of error codes. Never rename a code; add new ones to `src/watchbook/schema/codes.py` and `docs/cli.md` together. [CONTRIBUTING.md](CONTRIBUTING.md#changing-the-formats-or-the-cli-contract) has the checklist for format and CLI changes.
- **The schema format is a public contract** (`watchbook_schema: 1`), specified in [docs/formats.md](docs/formats.md). Keep it small; add fields only when a real need exists. A format change updates `docs/formats.md`, the example and its tests in the same change.
- **Changelog.** Add a line under `[Unreleased]` in `CHANGELOG.md` in the same change; a released entry changes only to fix a fact or remove an internal reference. See [CONTRIBUTING.md](CONTRIBUTING.md#the-changelog).
- **Writing:** British English, plain prose, no em dashes, dates as YYYY-MM-DD. The one exception is `CODE_OF_CONDUCT.md`: it is the Contributor Covenant 2.1 text, kept word for word in its American spelling, so leave it as it is.
