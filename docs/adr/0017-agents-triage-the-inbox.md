# 17. Agents triage the inbox

- Status: Proposed
- Date: 2026-12-10
- Supersedes: [ADR 5](0005-agents-propose-people-accept.md), in part: "every change made by an agent is a proposal" now means every change to the register

## Context

Source adapters fill an inbox with candidates: things found in a news feed, GitHub or arXiv that might belong in the register ([docs/sources.md](../sources.md)). Most of them don't, and scheduled watches will find dozens a day. Someone has to triage each one: propose it, or dismiss it.

[ADR 5](0005-agents-propose-people-accept.md) says every change an agent makes is a proposal that a person accepts. Read literally, an agent couldn't dismiss a candidate either; it could only propose dismissing it, and a person would review every dismissal as well as every proposal. That doubles the review work for the items least worth a person's time, which defeats the point of letting agents watch sources.

## Decision

- **Triaging a candidate isn't a change to the register.** A candidate holds what a source said, not a value in a record, and dismissing one changes no record, no history and no claim. ADR 5's rule, every change an agent makes is a proposal a person accepts, applies to the register: records, their values and their evidence.
- **Agents may triage.** The CLI (`watchbook inbox propose`, `inbox dismiss`) and the MCP server (`propose_from_candidate`, `dismiss_candidate`) let an agent turn a candidate into a proposal or dismiss it with a reason. Proposing from a candidate makes an ordinary proposal, which a person reviews like any other.
- **A triage is recorded and final.** Each records who made it (the person running the CLI, or `mcp:` and the MCP client's name) and when, and a dismissal records why. A candidate is triaged once: proposing from or dismissing a candidate already triaged is refused.
- **Nothing an agent can reach accepts, rejects or edits.** That part of ADR 5 is unchanged.

## Consequences

- A person reviews only the proposals agents make from candidates, not every dismissal. Dismissals stay in the inbox, with their reasons, for anyone who wants to check them.
- An agent can dismiss something that belonged in the register, and no one is asked to confirm it. Measuring what watches miss, the recall report on the roadmap, is how that gets noticed.
- A triage can't be undone yet. Sending a candidate back to `new` when its proposal is rejected for wrong details, or goes stale, is for a later decision.
