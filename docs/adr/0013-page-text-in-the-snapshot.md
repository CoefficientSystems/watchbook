# 13. Only cited page text goes in the snapshot

- Status: Accepted
- Date: 2026-12-01
- Supersedes: [ADR 8](0008-store-guarantees.md), in part: guarantee 7, for page text

## Context

The store keeps the text the quote check read from each page, once per hash ([ADR 8](0008-store-guarantees.md), guarantee 5), so a reviewer can read a quote in context and a recheck still works after the page changes. Guarantee 7 makes the snapshot hold the whole state, and the snapshot lives in git.

Every fetched page's text then went into git: up to `evidence.max_bytes` each, including pages behind proposals that were later rejected, and third-party text the project never relied on. Adding page text as a required snapshot file also broke snapshot format 1: a snapshot written before page text existed no longer restored.

## Decision

- **The snapshot holds only cited page text:** the text that a claim's quote check names, or that a pending proposal's quote check names, including a create's per-field results. Text behind rejected, superseded or stale proposals stays in the store but isn't written to the snapshot.
- **`page_texts.yaml` is optional in snapshot format 1.** A missing file reads as no page text, so snapshots written before the file existed still restore.
- **Restore checks that every hash a claim or pending proposal names is in the file.** The quote check of a decided proposal that isn't a claim may name text the snapshot left out.

## Consequences

- Snapshots grow only with the evidence the register relies on.
- After a restore, text that only rejected proposals cited is gone. Those proposals keep their result and hash, but a reviewer can no longer read the page text behind them.
- Snapshot, restore and snapshot again still give the same files.
