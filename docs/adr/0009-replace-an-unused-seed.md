# 9. A seed nobody has built on can be replaced

- Status: Proposed
- Date: 2026-11-24
- Supersedes: [ADR 8](0008-store-guarantees.md), in part: guarantee 1, for a seed nobody has built on

## Context

The seed import fills an empty register from a spreadsheet and logs one seed event ([ADR 5](0005-agents-propose-people-accept.md)). The store allows it only while the register has no records ([ADR 8](0008-store-guarantees.md)), so it runs once.

People often find a mistake straight after seeding: the wrong file, a column that didn't map, a typo in many rows. They need to import the fixed spreadsheet. The store can't do that: seeding refuses a register with any record, retired records keep their IDs, and nothing in the store deletes, because history is append-only and every record change is logged (ADR 8). Retiring every record and seeding again fails on the first repeated ID; clearing the register would delete history that people may have signed off.

## Decision

The store can replace a seed that nobody has built on. `replace_seed` works in one transaction. If the register's whole history is its seed event, and it holds no proposals, reviews, sources or claims, the store removes the seeded records and the seed event and seeds the new records with a new seed event. If anything else is there, it refuses and changes nothing. An empty register is simply seeded, whatever else it holds, as `seed_records` would seed it. `watchbook import --replace` calls it.

This is the one deletion the store makes. It removes no record of anyone's work: while the seed is the whole history, every value in the register is still the seeded value, with no claim and no decision behind it.

It supersedes ADR 8's first guarantee, "no record change without history", for this one case: replacing a seed removes records and the seed event, and logs no event of its own. Every other change to a record still writes history, and history is otherwise never deleted.

## Consequences

- A mistaken seed can be fixed by importing again, until the first change, proposal or source. After that, a spreadsheet's changes come in as proposals (formats.md, Seed import).
- The replaced seed leaves no trace in the history: the new seed event is the register's whole history. The register's snapshot in git, if one was taken, still shows the old seed.
- The store has one guarded delete. Any store that passes the contract tests implements the same check.
