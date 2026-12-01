# 3. SQLite through SQLAlchemy, behind a narrow store interface

- Status: Accepted
- Date: 2026-11-17

## Context

Registers are small and usually live with one project. People need a master copy that is easy to set up and back up, and that git can show changes to.

## Decision

The core talks to storage only through a narrow internal store interface. There is one implementation: SQLAlchemy 2 Core (not the ORM), configured by a store URL in the project's `watchbook.yaml` (default `sqlite:///data/watchbook.db`, relative to that file). There is no public plug-in mechanism for third-party stores until a second store actually exists.

A deterministic YAML snapshot can be written after each export. It holds the full state of the register: records in one file per table, and claims, proposals and history in their own files, so a change to a record shows up as a small, readable diff. A restore command rebuilds the whole database, provenance included, from the snapshot.

## Consequences

- No server to run: one file per register.
- Postgres can come later, mostly as configuration, because SQLAlchemy hides most dialect differences.
- The snapshot is a complete backup as well as a readable git history, without making text files the live store.
- Keeping the interface internal leaves it free to change while the engine is young. A public store protocol can be extracted when a real second store needs it; the interface must stay narrow so that remains easy.
