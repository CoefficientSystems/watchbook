# 5. Agents propose; people accept

- Status: Accepted
- Date: 2026-11-17
- Superseded in part by: [ADR 10](0010-reviewing-in-bulk.md), on bulk accept and who sets a proposal's origin; [ADR 17](0017-agents-triage-the-inbox.md) (proposed), on agents triaging the inbox

## Context

A register is only useful if people trust it. Agents make mistakes, sometimes confidently, and a register that agents write to directly drifts without anyone noticing.

## Decision

Every change made by an agent is a **proposal**: set a field, create a record or retire a record, with evidence and a confidence. A person accepts or rejects each proposal, in the review UI or with `watchbook review` at the command line.

- Agent-facing surfaces (the MCP server and the bundled agent skills) offer no accept operation. The CLI's accept commands are for people: they refuse to run without an interactive terminal. This guards against an agent accepting its own work by accident; it is not a security boundary.
- `apply_change` is the only code path that writes a record. It validates, writes, records an event in the append-only history and stores the claim. Accepting a proposal calls it. It does not run derived rules, because derived values are computed on read (see [ADR 2](0002-yaml-schema-generic-store.md)).
- A proposal whose target changed after it was made is marked stale rather than applied.
- The one exception is the seed import from a spreadsheet, which writes records directly and is logged as a single seed event. Seeded values carry no claim, and are shown as "no claim yet" in the review UI and exports until a proposal with evidence is accepted for them.

The confidence an agent gives is shown to the reviewer as information. It never decides anything on its own, because agents' confidence is poorly calibrated.

## Consequences

- Every value in the register can be traced to a decision by a named person and to the evidence behind it, or is visibly marked as seeded without evidence.
- Review effort becomes the bottleneck, so the UI supports **bulk accept**. A proposal is eligible only on signals the engine checks itself: its quote is `verified`, its value is valid, and it has no conflict and isn't stale. A random sample of eligible proposals is held back for one-by-one spot checks.
- Seeded values give agents a ready work list: find evidence for everything marked "no claim yet".
- Undo is done by proposing the reverse change, so the history never needs rewriting.
