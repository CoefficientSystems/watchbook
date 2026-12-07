# Roadmap

Where Watchbook is heading. It's directional, not a commitment: there are no dates, and the order can change. The [changelog](CHANGELOG.md) records what has shipped.

## Now: v0.1, "The register"

A register you can keep true over time, from a terminal or an agent. Still to come for v0.1:

- The MCP server, so agents can read the register and propose changes, never accept them.
- The review UI (`watchbook serve`): a review queue and a record browser in a local web page.
- Derived values from project rules, computed on read. Until then, `watchbook schema check` warns about derived fields and a `rules` module, and export leaves derived columns out ([formats.md](docs/formats.md#fields)).
- More kinds of configurable style check for text in `watchbook lint`, beyond today's banned patterns.
- Undo for created and retired records, as well as for changed values.
- An exporter plug-in interface, for outputs beyond the spreadsheet.
- Starting a project from an existing spreadsheet with `watchbook init`.
- Bundled agent skills.
- A worked example: a register of PyData meetups, with a static web page built by an exporter plug-in.
- A docs site with a quickstart and tutorials.

## Next: v0.2, "The watch"

Finding new things to add, not only checking what's there.

- Source adapters (news feeds, Hugging Face, GitHub, Kaggle, arXiv and OpenAlex) and a candidate inbox for new records.
- Watches: scheduled runs that look for changes.
- Spotting duplicate records and merging them, and grouping news stories about the same event.
- A recall harness, to measure what the watches miss.
- A smoother spreadsheet round trip, and releases of a register.

## Later

Ideas we expect to pick up after v0.2, in no particular order:

- More stores than SQLite, and a REST API.
- Several users, sign-in and deployment.
- A Django plug-in.
- Learning rules from review feedback.
- Gap analysis and dashboards.
- Packaging the skills and MCP set-up as a Claude Code plugin.
- Contact history and follow-ups on tables of people and organisations.

Have a use case that isn't here? [Open an issue](https://github.com/CoefficientSystems/watchbook/issues/new/choose).
