# 8. What the store guarantees

- Status: Accepted
- Date: 2026-11-21
- Superseded in part by: [ADR 9](0009-replace-an-unused-seed.md) (proposed), which lets the store replace a seed nobody has built on without logging it, an exception to guarantee 1; by [ADR 13](0013-page-text-in-the-snapshot.md), which keeps only cited page text in the snapshot, under guarantee 7; and by [ADR 15](0015-undoing-a-create-or-a-retire.md) (proposed), which adds the `unretire` event to guarantee 1, its staleness to guarantee 4, and ends guarantee 6's in-place edits with store format 2

## Context

[ADR 3](0003-sqlite-sqlalchemy-store-interface.md) put storage behind a narrow internal interface, and [ADR 5](0005-agents-propose-people-accept.md) made `apply_change` the only path that writes a record, recording an event in the history each time. The first version of the store left most of the rest to the core: the core appended events itself, a nested transaction joined the outer one, staleness was judged by comparing values, and opening a store created it.

Reviewing that version, and running it from several processes at once, showed where this was fragile. A record could change without an event if a code path forgot one. A failed inner transaction that the caller caught still committed its writes. The single seed event ADR 5 describes didn't fit, because every event had to name a record. A command pointed at the wrong folder made an empty register. And opening a store took the write lock, so one busy writer stopped every other process from even reading.

## Decision

The store keeps these guarantees itself, rather than leaving them to every caller:

1. **No record change without history.** Creating, updating and retiring a record takes the actor and the proposal behind it, and the store writes the history in the same transaction. It works out the field-level events by comparing the old and new data: one `create` event with the full data, one `set` event per changed field with its before and after values, or one `retire` event. A write that changes nothing is a no-op: it still checks the version, but bumps nothing and logs nothing. The one exception is the seed import (ADR 5): the store fills an empty register in one transaction and logs a single seed event for all of it, and that event is the history of every seeded value.
2. **A nested transaction is a savepoint.** If it fails, its writes roll back and the outer transaction carries on.
3. **Events may cover the whole register.** An event that covers the whole register, such as the seed event, names no table or record. The store writes every event itself; nothing appends one directly.
4. **Proposals record the version they were made against, and staleness is per field.** A set proposal is stale only when the record has moved on since *and* its field no longer holds the proposal's `current_value`, or the record has been retired; an edit to another field leaves it valid, and accepting it writes against the record's current version. A retire proposal is stale when the record has moved on at all. For set and retire proposals the version is the cheap first check: an unchanged version means the proposal isn't stale. A create proposal has no version to compare; it is stale when its ID has been taken, which the core checks directly.
5. **Page text has its own table**, one row per distinct extracted text, keyed by its hash and shared by proposals and claims, so a claim keeps the page text that was checked (see the glossary in `CONTEXT.md`) without copying it onto every row. It comes with the quote check story.
6. **Store format 1 can be edited in place until the first release.** Upgrade steps start with the first release, when real registers exist.
7. **Snapshot and restore go through the interface.** The store gains a full-state dump and a load into an empty store that keeps the original IDs and times, so any store passing the contract tests can be snapshotted and restored. It comes with the snapshot story.
8. **Only an explicit create makes a store.** `watchbook init` and the seed import create one. Every other open of a missing store fails with "no register here".
9. **Opening never takes the write lock.** The format is checked in a read transaction, and the write lock is taken only to create or upgrade.
10. **A busy store is retried in one place.** SQLite's busy wait retries rather than queues, so under heavy contention a write can give up even though no one holds the lock for long. The core's write path wraps each whole transaction in `retry_busy`, which retries a few times after a short random delay before surfacing `StoreBusy`.

This adds to ADR 3 and ADR 5 rather than replacing them. ADR 3's narrow interface stands, and gains explicit creation and the guarantees above. ADR 5's rule that `apply_change` is the only write path stands; the event it records is now written by the store as part of the change.

How the engine uses these guarantees, with examples, is in [docs/store.md](../store.md).

## Consequences

- History is complete by construction. The core can't forget an event, and an event can't disagree with the data written.
- `apply_change` still decides what to write and validates it (ADR 5), but no longer appends the event itself.
- Bulk accept can try each proposal in a nested transaction and carry on after a conflict.
- The store's interface grows by a few arguments rather than a few methods, so it stays narrow (ADR 3).
- Until the first release, a change to the store's tables is an ordinary edit. After it, every change needs a format bump and an upgrade step.
