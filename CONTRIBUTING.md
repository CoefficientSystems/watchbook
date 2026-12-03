# Contributing to Watchbook

Thanks for helping. Watchbook is early, so expect things to move. Check the [roadmap](ROADMAP.md) for what's planned, and [open an issue](https://github.com/CoefficientSystems/watchbook/issues/new/choose) before starting anything large. Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md); security problems go to the [security policy](SECURITY.md) instead of an issue.

## Two rules that are not negotiable

### 1. No client content

Watchbook is a generic engine. Projects that use it keep their own schema, data and configuration in their own repositories. This repository must never contain:

- names of clients, customers or their projects, in code, fixtures, docs, skills, issues or commit messages;
- real register data from any project, or anything copied from a project's `data/` folder;
- material marked with a government security classification, or any other confidential material;
- secrets, tokens or credentials.

Tests and docs use the synthetic example in [examples/frameworks/](examples/frameworks/README.md), a register of open-source Python web frameworks built only from public pages. If you need a new fixture, make it synthetic or take it from a public source with a stable URL.

A useful test: if a change mentions one particular organisation's nouns, it belongs in that organisation's own repository, not here.

The same goes for references outsiders can't follow: no internal tracker IDs, private pull request numbers or internal document names in code, tests, docs, ADRs, the changelog or commit messages. The source and the tests are published with every release, so give the reason in plain words, or cite an ADR. Only a pull request's description may name an internal reference, beside its plain-words reason (see [How we plan](#how-we-plan)). `tests/test_no_internal_references.py` catches tracker and planning IDs; the rest is up to review.

### 2. Code provenance

Every line in Watchbook must be code we have the right to publish under the BSD 3-Clause licence.

- Write it yourself, or port it from a source whose licence allows BSD-3 redistribution, or from code whose copyright holder agrees to release it under BSD-3. Say where ported code came from in the commit message.
- Never copy code from projects under copyleft licences (for example AGPL or GPL) or from code owned by a third party, such as work written for a client who owns it. Ideas are fine; reimplement them from scratch.
- If you are unsure whether something can come in, ask in the issue before you write it.

## How we plan

- **Issues are the way in.** Bugs, questions and ideas all start as a [GitHub issue](https://github.com/CoefficientSystems/watchbook/issues/new/choose). We reply on the issue itself and close it there with a reason.
- **The [roadmap](ROADMAP.md) is directional.** It says what we're working on now and what comes next, without dates.
- **The maintainers plan their own work in an internal tracker.** A pull request's description may name an internal reference (`WB-n`), but it still says in plain words what the change does and why. Nothing else in the repository names one: see [No client content](#1-no-client-content).
- **Pull requests fill in the [template](.github/pull_request_template.md):** what and why, an optional internal reference, and the quality gates.
- **Everyone follows the [code of conduct](CODE_OF_CONDUCT.md)** in issues, pull requests and anywhere else the project meets.

## Development

You need [uv](https://docs.astral.sh/uv/). Then:

```sh
uv sync --all-extras
uv run watchbook --version
```

Every change must pass the same checks CI runs:

```sh
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest
```

CI also builds the package, checks the sdist, runs the CLI from the installed wheel, and runs the tests against the oldest dependency versions `pyproject.toml` allows (`uv pip install --resolution lowest-direct`).

Tests never touch the network: an autouse fixture in `tests/conftest.py` fails any test that opens a network connection. The `pages` and `register` fixtures serve the example's recorded pages instead, through `watchbook.evidence.recorded`, which an implementation can use for its own recorded pages too. Record what a test needs as a fixture. For the example register, add the source to `evidence.yaml` or `fixtures/quote_cases.yaml` and run `uv run python examples/frameworks/fixtures/record.py --new-only`; never edit a recorded page by hand. The [example's README](examples/frameworks/README.md) explains the files.

To try the MCP server's tools by hand, run `uv run fastmcp dev inspector` from the repository root. It opens the MCP Inspector in a browser, with the server running on the example register and its recorded pages, as set in `fastmcp.json`. Proposals made there go into the example's store, `examples/frameworks/data/watchbook.db`, which git ignores.

The domain words used in code and docs are defined in [CONTEXT.md](CONTEXT.md). Coding agents should also read [CLAUDE.md](CLAUDE.md).

## Design decisions

Design decisions are recorded in [docs/adr/](docs/adr/), the config and schema formats in [docs/formats.md](docs/formats.md), and the CLI's `--json` output, exit codes and error codes in [docs/cli.md](docs/cli.md). [docs/store.md](docs/store.md) explains how the engine reads and writes a register through the store. To change an accepted decision, open an issue first and propose a new ADR that supersedes it.

## Changing the formats or the CLI contract

`docs/formats.md` and `docs/cli.md` are public contracts, so a change to either moves together with its code and tests:

- **A format rule** (a new key, type or check): update `docs/formats.md`, the models in `src/watchbook/schema/models.py`, the example in `examples/frameworks/` if it is affected, and the tests. Add an invalid fixture to `tests/fixtures/schema/invalid/` whose first line says what it must produce: `# expect: <line> <code> <path>: <message>`.
- **A new error code**: add it to `ErrorCode` in `src/watchbook/schema/codes.py` and to the table in `docs/cli.md`; a test fails if the two differ. Never rename or reuse a code: agents branch on them.
- **The JSON Schemas**: after changing the models, regenerate them with `uv run python -m watchbook.schema.jsonschema`; a test fails if they are stale.
- **The store's tables** (`src/watchbook/store/tables.py`): until the first release, store format 1 is edited in place; nobody has a register to upgrade yet. From the first release on, every change bumps `STORE_FORMAT` and adds an upgrade step in `src/watchbook/store/format.py`, with a test that upgrades a store made at the old format ([ADR 8](docs/adr/0008-store-guarantees.md)). Keep [docs/store.md](docs/store.md) in step with any change to what the store does.
- **YAML reading**: tests that touch parsing run on both libyaml and pure-Python PyYAML (the `each_parser` fixture), since their errors and positions differ.

## The changelog

Add a line to `CHANGELOG.md` under `[Unreleased]` in the same change, in the [Keep a Changelog](https://keepachangelog.com/) sections. A released entry is a record of what shipped: change it only to fix a fact or to remove an internal or unsafe reference, never to restyle it, and say so under `[Unreleased]`.

## Releasing

Releases are cut from `main`. Only organisation owners can push release tags.

1. Set `version` in `pyproject.toml`.
2. In `CHANGELOG.md`, turn `[Unreleased]` into a heading for the new version and today's date, and start a new, empty `[Unreleased]`.
3. Check that the README's developer-preview note is still true, and update `ROADMAP.md`: take out what shipped, and check that Now and Next still say what comes next.
4. Merge those changes through a pull request.
5. Tag the merge commit with `v` and the exact version (for example `v0.1.0a2`), and push the tag. The release workflow checks that the tag matches the package version, builds and smoke-tests the wheel, and publishes to PyPI.
6. Check the published release in a clean environment with the command the README gives (`pip install --pre watchbook` while in pre-release).

## Licence

By contributing, you agree that your contributions are licensed under the [BSD 3-Clause licence](LICENSE).
