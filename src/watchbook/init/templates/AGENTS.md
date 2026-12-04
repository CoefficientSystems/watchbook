## Watchbook

This folder is a Watchbook register. Agents propose changes and people accept them.

- Use the `watchbook` MCP server (in `.mcp.json`), or `watchbook propose`, to propose a change with evidence: a URL and a quote from that page.
- Never accept, reject or edit records directly.
- Follow the style guide in `style.md`.
- The tables and their fields are in `schema/`; `watchbook schema show` describes them.

The Watchbook skills, in the order a register needs them:

1. `watchbook-schema`: design or change the tables and fields.
2. `watchbook-import`: bring in a spreadsheet, if there is one.
3. `watchbook-research` and `watchbook-review`, in turn for as long as the register is in use: propose changes with evidence, and help a person review them.
4. `watchbook-export`: produce outputs, at any time.
