# 15. Undoing a create or a retire

- Status: Proposed
- Date: 2026-12-03
- Supersedes: [ADR 8](0008-store-guarantees.md), in part: guarantee 1's list of events, guarantee 4's staleness rules, and the end of guarantee 6's in-place edits; and [ADR 10](0010-reviewing-in-bulk.md), in part: the reason creates and retires are kept out of bulk accept
- Adds to: [ADR 5](0005-agents-propose-people-accept.md), whose undo is a reverse proposal

## Context

[ADR 5](0005-agents-propose-people-accept.md) makes undo a proposal of the reverse change, so history is never rewritten. Undo shipped for set proposals only. Reversing a create means retiring the record it made, and reversing a retire means bringing a record back, which the store couldn't do: [ADR 8](0008-store-guarantees.md) lists a record's events as create, set and retire, and nothing un-retired a record. So undoing either was refused, and [ADR 10](0010-reviewing-in-bulk.md) kept creates and retires out of bulk accept partly because they couldn't be undone, to be revisited once they could.

Three things made the change bigger than a new method:

- The store keeps its closed lists (event ops, proposal kinds) as CHECK constraints in the database. A store made by 0.1.0a1 or 0.1.0a2 refuses any new value, and SQLite can't alter a CHECK constraint, only rebuild the table.
- ADR 8 let store format 1 be edited in place until the first release. 0.1.0a1, on PyPI, was the first public release, so registers made with it may exist.
- A retired record holds no unique value and isn't checked by `watchbook lint`, so by the time it is brought back, a live record may have taken one of its unique values, or the schema may have changed under it. And a retired record can't be fixed first: a set on a retired record is refused.

## Decision

- **The store gains `unretire_record`**, beside `retire_record` rather than as a flag on it. It clears `retired_at`, bumps the version and logs one `unretire` event in the same transaction, and does nothing to a live record, as retiring a retired record does nothing. ADR 8 expected the interface to grow by arguments rather than methods; that described adding the actor and proposal to the existing writes. A flag that turns a method into its opposite would hide the reversal at every call site and from the check that only `apply_change` writes records, which matches methods by name.
- **Event ops and proposal kinds gain `unretire`.** Guarantee 1's events become: one `create`, one `set` per changed field, one `retire` or one `unretire`. History shows an undo of a create as a `retire` event and an undo of a retire as an `unretire` event, from a proposal with origin `undo`.
- **Store format 2.** 0.1.0a1 was the first release, so guarantee 6's in-place edits are over. Format 2 adds `unretire` to both lists. Its upgrade step rebuilds the `events` and `proposals` tables from their own stored definitions with the list widened, by SQLite's documented procedure, with foreign keys off and every reference checked before the commit. The old and new lists are spelled out in the step, so it stays what format 2 was whatever later formats change. A store from 0.1.0a1 or 0.1.0a2 upgrades itself the first time a newer Watchbook opens it.
- **Only an undo proposes an unretire.** Every retire comes from a proposal, so undo reaches every retired record. `watchbook propose` refuses the kind, and the MCP server gains no tool for it.
- **What undo refuses.** An undo reverses one accept, so it is refused once the record has moved on since: its version is past the one the accept's own event gave it. That is `review.undo` (naming the undo, when an undo did it), or `record.retired` for a record retired since its create. An undo that would retire a record is refused while live records link to it (`record.linked`), at the proposal and again at the accept, as any retire is. An undo can be undone in turn, as an undo of a set can. No new error code is needed.
- **Staleness (guarantee 4).** An unretire proposal, like a retire, is stale when its record has moved on at all, and `already` when the record is live.
- **Accepting an unretire refuses only what bringing the record back breaks:** a unique value a live record has taken since (`record.unique`). A set is validated only on the fields it changes, so a problem the record already had elsewhere never blocks it; an unretire changes no field, and the record can't be fixed while retired. Its other problems against the schema as it stands now are shown to the reviewer before deciding and reported with the accept, as `watchbook lint` reports them, rather than refused.
- **Bulk accept, revisited.** A person still decides each create, retire and unretire, and each undo. The reason recorded in ADR 10 for creates, that they couldn't be undone, no longer holds; two others keep them out. A create's quote check is `verified` when every quote it gives verifies, but fields that need no evidence can come without any quote, and they would go in unread, a lower bar than a set meets. And nothing yet checks whether a new record is already in the register under another ID. Revisit creates when duplicate detection lands. A retire still has no value to look for in its quote, so the engine can't vouch that the quote supports it.
- **The snapshot stays at format 1.** `unretire` only adds a value, so every snapshot written before it is still a valid one. Its history check becomes: retires and unretires alternate, starting with a retire. A record is retired, with the time of its last retire, unless an unretire follows it.

## Consequences

- Every accepted proposal can now be undone, through review, while its record hasn't moved on.
- Undoing a create takes the record out of the register, but nothing is deleted and its ID stays taken, so a create proposed later gets a new ID.
- A record brought back can break the schema as it stands now. It is reported, as for any live record left behind by a schema change, and `watchbook lint` keeps reporting it until someone fixes it.
- The first store format bump since the release. Every later change to the store's tables adds a step after this one; a Watchbook from before it refuses an upgraded store and asks to be upgraded.
- An older Watchbook given a snapshot with an `unretire` event refuses it as invalid, naming the op, rather than as a newer format.
