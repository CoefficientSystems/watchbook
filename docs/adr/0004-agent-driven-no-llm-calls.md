# 4. Agent-driven, with no LLM calls in the engine

- Status: Accepted
- Date: 2026-11-17

## Context

Keeping a register current takes research: finding new things, checking facts and drafting changes. Language models are good at that, but calling a model API from inside the engine would tie Watchbook to a provider, add cost to every run and make its behaviour hard to test.

## Decision

In v0.1 and v0.2 Watchbook makes no LLM calls. Research is done by outside agents, such as a coding agent run by a person or a scheduled headless agent, through Watchbook's CLI (every command has `--json`) and its MCP server. Unattended monitoring in v0.2 is plain fetching code plus a documented recipe for a scheduled agent to triage what it finds.

Derived values are computed by Python rules in the project, never by a model.

## Consequences

- No API keys or model spend are needed to use Watchbook, and the test suite is fully deterministic.
- Any agent that can run a command or speak MCP can drive it.
- The quality of research depends on the agent and its instructions, which is why Watchbook ships agent skills (see [ADR 7](0007-skills-shipped-in-package.md)) and checks every quote itself (see [ADR 6](0006-deterministic-quote-check.md)).
- A built-in model provider, for example for batch audits, can be added later as an optional extra.
