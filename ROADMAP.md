# Roadmap

Where Watchbook is heading. It's directional, not a commitment: there are no dates, and the order can change. The [changelog](CHANGELOG.md) records what has shipped.

## Now: v0.1, "The register"

A register you can keep true over time, from a terminal or an agent.

- Done in the developer preview (0.1.0a2): the schema format, `watchbook init`, seeding from a spreadsheet, proposals with each quote fetched and checked, review at a terminal, history and undo, snapshots, and spreadsheet export.
- Still to come for v0.1:
  - the MCP server, so agents can read the register and propose changes (never accept them);
  - the review UI (`watchbook serve`), a local web page for deciding on proposals;
  - derived values from project rules, computed on read;
  - bundled agent skills, and an exporter plug-in interface;
  - documentation for people setting up their own register.

## Next: v0.2, "The watch"

Finding new things to add, not only checking what's there.

- Source adapters and a candidate inbox for new records.
- Watches: scheduled runs that look for changes.
- Spotting duplicates and merging records.
- A recall harness, to measure what the watches miss.
- A smoother spreadsheet round trip, and releases of a register.

## Later

Ideas we expect to pick up after v0.2, in no particular order:

- more stores than SQLite, and a REST API;
- several users, sign-in and deployment;
- a Django plug-in;
- learning rules from review feedback;
- gap analysis and dashboards;
- a docs site.

Have a use case that isn't here? [Open an issue](https://github.com/CoefficientSystems/watchbook/issues/new/choose).
