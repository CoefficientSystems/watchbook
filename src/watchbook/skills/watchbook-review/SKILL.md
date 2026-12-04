---
name: watchbook-review
description: Use when a person wants help with a Watchbook register's review queue, such as what's waiting, what needs a close look before they review, or how earlier reviews went. Summarises the queue and flags problems; never accepts or rejects.
---

# Watchbook review

People decide every change to the register; you help them decide well. Tell the person what's waiting and what needs a close look, then hand over to `watchbook review`, which they run themselves. You can read everything, and you change nothing.

## The queue

`watchbook proposals -p DIR --json` lists the pending proposals; `--run RUN`, `--table TABLE` and `--rid ID` narrow it, and `--status all` includes decided ones. Each proposal has its `kind` (`set`, `create` or `retire`), `rid`, `field`, `current_value` (what it replaces), `value` (or `fields` for a create), `evidence`, `quote_check`, `confidence`, `reason`, `note`, `origin` (`undo` for an undo), `run` and `record_version`.

Summarise it in a few lines: how many, by run and table, and how many quotes are `verified`. Then list the ones that need a close look, each with its ID and why.

## What needs a close look

`watchbook review` offers to accept some proposals in one go (bulk accept), after showing a random sample of them one by one (spot-checks). No command lists which ones yet, so work it out with these rules. A proposal is offered in bulk only if every one holds:

- It's a `set`, and its `origin` isn't `undo`. Creates, retires and undos are always shown one by one.
- Its `quote_check.result` is `verified` and `exact` is `true`.
- For an `enum`, `multienum`, `date` or `link` value, the value appears in `quote_check.matched_passage` as a whole word: the vocabulary value, the date (as `YYYY-MM-DD` or written out), or the linked record's ID or name.
- It isn't stale, its value still passes the schema, and no other pending proposal competes with it.

Flag every proposal that breaks a rule, saying which:

| What you see | What to tell the person |
|--------------|-------------------------|
| `result` is `not_found` or `fetch_failed` | The quote isn't confirmed; `reason` says why. They should open the page before accepting. |
| `result` is `pending` | The check didn't finish. Run `watchbook evidence recheck -p DIR`: it only reruns the quote check. |
| `exact` is `false` | The quote matched only with case and punctuation ignored. Show the quote beside `matched_passage`. |
| A short value missing from `matched_passage` | The quote may not support this value. Show both. |
| Two pending `set`s for the same `rid` and `field` with different values, or two creates of the same `rid` | They compete; accepting one supersedes the other. |
| Stale: `watchbook get RID -p DIR --json` shows the field no longer holds `current_value`, or the record is retired or gone; for a retire, the record's `version` isn't the proposal's `record_version`; for a create, the `rid` is taken | Accepting it will be refused. It needs a fresh proposal. |
| The field already holds `value` | Accepting it does nothing, unless it came with evidence: then it backs the current value with a claim. |
| A retire | Check `linked_by` in `get`: it's refused while live records link to the record. |

Also point out anything else the person would want to know: a `reason` that doesn't match the change, a value that looks wrong for the field (`watchbook schema show TABLE -p DIR` has each field's description), or a run with many failed checks. `confidence` is the proposer's own view and decides nothing; say so if the person leans on it. You may open an evidence page to read the quote in context.

## Handing over

Give the person the summary and the list, then tell them to run `watchbook review -p DIR` in their own terminal. It shows the spot-checks first, then offers the bulk accept, then every other proposal one by one: `a` accepts, `r` rejects with a note, `e` edits the value and accepts, `s` skips, `q` stops. `--seed N` repeats a spot-check sample.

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
