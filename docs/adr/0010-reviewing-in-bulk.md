# 10. Reviewing in bulk

- Status: Accepted
- Date: 2026-12-01
- Supersedes: [ADR 5](0005-agents-propose-people-accept.md), in part: the bulk-accept consequence, and who sets a proposal's origin
- Superseded in part by: [ADR 15](0015-undoing-a-create-or-a-retire.md) (proposed), which revisits why creates and retires stay out of bulk accept now that they can be undone

## Context

[ADR 5](0005-agents-propose-people-accept.md) lets a reviewer accept, in one go, the proposals the engine can vouch for, holding back a random sample for one-by-one spot checks. Building it showed four gaps.

- **The order wasn't fixed.** Reviewing the sample after the bulk accept means it can only measure trust after the fact. A reviewer who rejects most of the sample has already accepted the batch it came from.
- **Bulk decisions left no mark.** They were recorded as ordinary accepts, so nobody could later tell which values a person read and which went through unread, or which seed drew the sample.
- **`verified` was taken to mean more than it does.** The quote check proves the words are on the page, not that they support the value ([ADR 6](0006-deterministic-quote-check.md)). An agent can cite any real sentence, and a verified but irrelevant quote was enough for bulk accept. A tolerant match that ignores punctuation was also treated as verified ([ADR 11](0011-quote-check-revised.md)).
- **Proposers declared their own origin** as `agent` or `human`, which the engine couldn't verify, so the value carried no information.

## Decision

- **Spot-checks come first.** `watchbook review` (and the review UI) shows the held-back sample one by one before it offers the bulk accept. If a spot-check is rejected or edited, the reviewer is told how many, and the bulk accept is offered with the answer defaulting to no.
- **Bulk decisions are marked.** Each review records `bulk` beside `spot_check`, and bulk and spot-check reviews record the seed that drew the sample.
- **Eligibility tightens.** A proposal is eligible for bulk accept only if, besides being verified, valid, unconflicted and not stale:
  - every quote matched exactly, not only when case and punctuation were ignored.
  - for a short, closed value (an enum or multienum value, a date, or a link), the value appears in the passage the quote matched: the vocabulary value; the date in ISO form or a common written form; or the linked record's ID or name. Every value of a multi-value field must appear. Text, long text, URL and bool fields keep the rule as it was, and so does clearing a field.
  - it is a set. A create or a retire can't be undone until the store can un-retire a record, and a retire has no value to look for in its quote, so a person decides each one. Revisit this when undo covers them.
  - it isn't an undo, whose quote check, if any, is a copy from an earlier claim.

  The proposer's confidence still never decides.
- **Bulk accept belongs to both people's surfaces**, the CLI's `watchbook review` and the review UI. The policy lives in the core, so both behave the same way.
- **The engine sets the origin** from the surface the proposal came in through: `cli`, `mcp`, `undo`, `import`, and later `watch`, `rule`, `lint` and `ingest`. Whatever proposers say about themselves goes in `proposer_meta`, as information.

## Consequences

- A sample that reveals a bad batch can stop it.
- The review log separates what a person read from what they accepted unread, and the sample can be drawn again from its seed.
- Fewer proposals qualify for bulk accept. Free-text values still rely on the reviewer and the spot-check sample, since only a model could judge whether a sentence supports a summary, and the engine runs none ([ADR 4](0004-agent-driven-no-llm-calls.md)).
- `origin` now tells a reviewer something true, but no longer distinguishes a person from an agent at the command line, which the engine can't know.
