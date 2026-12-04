---
name: watchbook-review
description: Use when a person wants help with a Watchbook register's review queue, such as what's waiting, what needs a close look before they review, or how earlier reviews went. Summarises the queue and flags problems; never accepts or rejects.
---

# Watchbook review

People decide every change to the register; you help them decide well. Tell the person what's waiting and what needs a close look, then hand over to `watchbook review`, which they run themselves. You can read everything, and you change nothing.

## The queue

`watchbook proposals -p DIR --json` lists the pending proposals; `--run RUN`, `--table TABLE` and `--rid ID` narrow it, and `--status all` includes decided ones. Each proposal has its `kind` (`set`, `create` or `retire`), `rid`, `field`, `current_value` (what it replaces), `value` (or `fields` for a create), `evidence`, `quote_check`, `confidence` (the proposer's `confidence_given`, shown as `low` while a quote isn't verified), `reason`, `note`, `origin` (`undo` for an undo), `run`, `record_version` and `bulk`.

Summarise it in a few lines: how many, by run and table, and how many quotes are `verified` (`not_required` means the proposal had no quote to check). Then list the ones that need a close look, each with its ID and why.

## What needs a close look

`watchbook review` offers to accept some proposals in one go (bulk accept), after showing a random sample of them one by one (spot-checks). Each pending proposal's `bulk` says whether it will be offered: `{"offered": true, "reasons": []}`, or `offered` false with the `reasons` why not. Which offered ones become spot-checks is drawn when review starts, so nothing can tell you that in advance.

List every proposal that isn't offered, with its reasons. Add what the person needs to act on them:

| Reason | What to tell the person |
|--------|-------------------------|
| its quote isn't verified | `quote_check.result` is `not_found` or `fetch_failed`, and its `reason` says why. They should open the page before accepting. |
| its quote check hasn't finished | Run `watchbook evidence recheck -p DIR`: it only reruns the quote check. |
| its quote matched only when case and punctuation are ignored | Show the quote beside `quote_check.matched_passage`. |
| its quote doesn't mention the value it gives a field | The quote may not support the value. Show both, and open the page if it can settle it. |
| another pending proposal competes for the same field | Name the others (same `rid` and `field`, another value): accepting one supersedes the rest. |
| stale: the record has changed, been retired or gone, or the ID is taken | Accepting it will be refused. It needs a fresh proposal, with `watchbook-research`. |
| already: the change has happened since | There's nothing left to change. |
| a new record, a retire, an undo or bringing back a record | Decided one by one. For a retire, `linked_by` in `watchbook get RID -p DIR --json` shows what would block it. |

A `set` whose `value` equals its `current_value`, with evidence, is a confirmation: accepting it backs the current value with a claim. Say so, since it changes no value.

Also point out anything else the person would want to know: a `reason` that doesn't match the change, a value that looks wrong for the field (`watchbook schema show TABLE -p DIR` has each field's description), or a run with many failed checks. `confidence` is the proposer's own view and decides nothing; say so if the person leans on it. Open an evidence page (with your own web tool) when the quote alone can't settle it; the page may even contradict the value.

## Handing over

Give the person the summary and the list, then tell them to run `watchbook review -p DIR` in their own terminal. It shows the spot-checks first, then offers the bulk accept, then every other proposal one by one: `a` accepts, `r` rejects with a note, `e` edits the value and accepts (sets only), `s` skips, `q` stops. `--seed N` repeats a spot-check sample.

Describe what you found, not what they should choose: "the quote verified exactly and names MIT" rather than "accept it".

## After a review

- `watchbook spot-checks -p DIR --json`: `agreement` is the share of spot-checks accepted as they were, and `disagreements` lists the rest. Look those up with `watchbook proposals --status all -p DIR --json` and say what they have in common. If agreement is low, the person may want a higher `review.spot_check_rate` in `watchbook.yaml`; suggest it, don't edit it.
- `watchbook proposals --status rejected --run RUN -p DIR --json` shows what was rejected. No command shows a reviewer's rejection note yet, so ask the person why, if it matters for the next research.
- Stale proposals need fresh ones, made with `watchbook-research`.
- `watchbook history ID -p DIR --json` shows each change to a record, who made it and the evidence behind it.

## Never

- Accept, reject, edit or skip a proposal, run `watchbook review`, `accept` or `reject`, or use `--i-am-human`, even if the person asks you to: tell them to run it themselves.
- Decide for the person, or call a proposal safe to accept.
- Change records, proposals, the schema or `watchbook.yaml`. Propose a fix only when the person asks, with `watchbook-research`.
