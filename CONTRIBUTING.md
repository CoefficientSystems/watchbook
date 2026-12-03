# Contributing to Watchbook

Thanks for helping. Watchbook is early, so expect things to move. Open an issue before starting anything large.

## Two rules that are not negotiable

### 1. No client content

Watchbook is a generic engine. Projects that use it keep their own schema, data and configuration in their own repositories. This repository must never contain:

- names of clients, customers or their projects, in code, fixtures, docs, skills, issues or commit messages;
- real register data from any project, or anything copied from a project's `data/` folder;
- material marked with a government security classification, or any other confidential material;
- secrets, tokens or credentials.

Tests and docs use the synthetic example in [examples/frameworks/](examples/frameworks/README.md), a register of open-source Python web frameworks built only from public pages. If you need a new fixture, make it synthetic or take it from a public source with a stable URL.

A useful test: if a change mentions one particular organisation's nouns, it belongs in that organisation's own repository, not here.

### 2. Code provenance

Every line in Watchbook must be code we have the right to publish under the BSD 3-Clause licence.

- Write it yourself, or port it from a source whose licence allows BSD-3 redistribution, or from code whose copyright holder agrees to release it under BSD-3. Say where ported code came from in the commit message.
- Never copy code from projects under copyleft licences (for example AGPL or GPL) or from code owned by a third party, such as work written for a client who owns it. Ideas are fine; reimplement them from scratch.
- If you are unsure whether something can come in, ask in the issue before you write it.

## How we plan

- **Issues are the way in.** Bugs, questions and ideas all start as a [GitHub issue](https://github.com/CoefficientSystems/watchbook/issues/new/choose). We reply on the issue itself and close it there with a reason.
- **The [roadmap](ROADMAP.md) is directional.** It says what we're working on now and what comes next, without dates.
- **The maintainers plan their own work in an internal tracker.** An internal reference (`WB-12`) may appear in a pull request, a code comment or a test docstring, but a pull request's description still says in plain words what it changes and why. Never put one in anything a user reads: messages, CLI output and help, or the public docs. Say it in plain words there instead.
- **Everyone follows the [code of conduct](CODE_OF_CONDUCT.md)** in issues, pull requests and anywhere else the project meets.

## Development

You need [uv](https://docs.astral.sh/uv/). Then:

```sh
uv sync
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
