# Example register: Python web frameworks

A small, synthetic register used as the shared test fixture and in the docs. Every value comes from a public page or is marked as an editorial judgement, and it contains no real project's data ([CONTRIBUTING.md](../../CONTRIBUTING.md) explains why that matters). Its config and schema follow [docs/formats.md](../../docs/formats.md).

[DEMO.md](DEMO.md) runs the whole loop on it in five commands: seed, propose with quotes, check them, review and export.

Check them, or see a table as the engine reads it, from the repository root:

```sh
uv run watchbook schema check -p examples/frameworks
uv run watchbook schema show frameworks -p examples/frameworks
```

| Table | Records | What it holds |
|-------|---------|---------------|
| frameworks | 8 | Django, Flask, FastAPI, Starlette, Litestar, Falcon, Bottle and Tornado |
| licences | 4 | BSD-3-Clause, MIT, Apache-2.0 and LGPL-3.0-only. No framework uses LGPL-3.0-only; it is there so `permissive` has a false value. |
| releases | 10 | One or two notable releases per framework |

## Files

- `watchbook.yaml`: project config. `schema/register.yaml`: the schema. `style.md`: the style guide agents are shown.
- `rules.py`: the rule behind the derived `licence_class` field. Derived values are never stored, so they are not in `records/`. The engine doesn't load rules yet ([roadmap](../../ROADMAP.md)), so `watchbook schema check` warns about them and export leaves the column out; the build script and tests call the rule directly.
- `records/*.yaml`: the stored records, one file per table. Dates are ISO dates.
- `evidence.yaml`: the source URL and verbatim quote behind every checkable value.
- `frameworks.xlsx`: the same register as a spreadsheet, following the spreadsheet rules in the format spec (human headers, names in link cells, computed derived columns). It is the seed source for import tests: imported values start as "no claim yet". Rebuild it with `uv run python examples/frameworks/build_xlsx.py`; a rebuild gives the same workbook contents (no timestamps).
- `licence_summary.py` and `template.xlsx`: an exporter plug-in that fills a designed template with each framework's licence, registered in `watchbook.yaml` as `licence-summary`. It is the worked example in [docs/exporters.md](../../docs/exporters.md); `build_xlsx.py` builds the template too.
- `DEMO.md` and `demo/proposals.jsonl`: the worked demo, three proposals an agent might send (one quote verifies, one is a paraphrase, one cites a dead link).
- `fixtures/`: the recorded source pages (`pages/`, indexed by `manifest.json`), extra quote-check cases with expected results (`quote_cases.yaml`), and `record.py`, which re-fetches them. After adding a source, run `uv run python examples/frameworks/fixtures/record.py --new-only` to fetch only the new page.

## Choices worth knowing

- **Sources are immutable where possible:** files at a git tag on raw.githubusercontent.com, PyPI's per-version JSON API, versioned Django docs and SPDX licence pages. A tagged file or a per-version JSON document never changes, so its quote keeps verifying.
- **Quotes are what a reader sees.** Markdown and reST markup is stripped before matching, so quotes from `.md` and `.rst` files carry no markup. Every quote is at least 16 characters long. The quote check itself is described in [ADR 6](../../docs/adr/0006-deterministic-quote-check.md).
- **`first_pypi_release`** is the date of the earliest file on PyPI (UTC), which can differ from a project's first public release. Its evidence (the per-version JSON) proves the date of that upload; that it was the earliest was checked against each project's full release list on 2026-11-17.
- **Not checkable, by design:** `stars_band` and `status` change over time (checked on 2026-11-17); `permissive`, `tags` and release `notes` are editorial judgements.
- One evidence quote (F001 `async_support`) uses straight quotation marks where the page has curly ones, to exercise quote normalisation.

## Third-party content in `fixtures/pages/`

The recorded pages are verbatim copies of public pages, kept so tests can run offline. Each stays under its owner's terms. The framework files are under each project's own licence (BSD-3-Clause, MIT or Apache-2.0, as recorded in `records/frameworks.yaml`), and the Django docs pages come from the BSD-licensed Django repository. The SPDX pages and PyPI's JSON are published by SPDX and PyPI under their own terms. Don't edit them; re-record with `record.py`, which writes nothing unless every fetch succeeds.

[`tests/test_example_frameworks.py`](../../tests/test_example_frameworks.py) loads the config and schema through the engine's loader, then checks the records against the schema, IDs, links, the rule, the evidence and quote cases, the fixture hashes and the XLSX. The schema rules themselves are tested in [`tests/test_schema.py`](../../tests/test_schema.py).
