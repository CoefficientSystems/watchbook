---
name: watchbook-research
description: Use when researching a Watchbook register's records, to check, correct, back up or add them. Finds a primary source for each fact and proposes the change with a verbatim quote, in small batches, for a person to review.
---

# Watchbook research

You keep a register accurate by proposing changes; a person accepts or rejects each one. Every proposal you make costs a reviewer's time, and you can't withdraw it, so propose only what you have checked against its source.

## What to research

Pick a small batch with the person, such as one table, one field, or a handful of records. Good starting points:

- **Values without evidence.** `watchbook get ID -p DIR` marks a field that needs evidence "no claim yet" when nothing backs its current value; with `--json`, that field has no entry in `claims` for its current value. Seeded values start like this.
- **Values flagged by lint.** `watchbook lint -p DIR --json` lists values that break the schema, each with its record and field.
- **Facts that may have changed**, such as a status, a version or a licence.
- **New records** the person asks for.

Before proposing, look at what's there:

- `watchbook schema show TABLE -p DIR`: the fields, which need evidence (`checkable`), and each field's description, which may say what source to use.
- `watchbook get ID -p DIR --json`: the record, its claims and its pending proposals. Don't propose a change that a pending proposal already makes.
- `watchbook search TABLE -p DIR --json`: other records you may need, such as the record a link points to, or a related table that holds versions or dates.
- The style guide, if `watchbook.yaml` names one under `style`: follow it in every text value you propose.

## Sources and quotes

- **Use a primary source:** the subject's own site, repository, documentation, release notes or licence file, or an official register. Not a blog, an aggregator, a search result page, or a summary written by an AI.
- **Copy the quote word for word** from the page as a reader sees it, at least 16 characters. Don't paraphrase, join separate sentences or fix typos. A quote may run across a line break: Watchbook treats any run of spaces and line breaks as one space.
- **Show the value.** Prefer a passage that states it. When the source shows it only through its content, such as a licence file that holds the licence's text but not its name, quote the passage that identifies it, and say in the `note` why that passage proves the value.
- **For a link**, the value is the other record's ID, and the quote should support that record, such as its name.
- **Check it before proposing**, with `--dry-run` (see below): Watchbook runs its own quote check and stores nothing. It reads the page's text without running JavaScript, so text a script fills in, or text in an image, won't be found: use a page that has it in its text, such as a raw file in a repository or a release page.
- **Prefer a stable URL**, such as a tagged release or a versioned file, over one whose text will change.
- If you can't find a primary source that states or clearly shows the fact, don't propose it. Tell the person what you couldn't confirm.

## Proposing

One fact per field: put only the value in the field, never a note or a second fact. Use the `reason` for why, and the `note` for anything the reviewer should know. Give every proposal in a batch the same `--run` name, such as `licences-2026-12-04`.

```sh
# Change a value, or back the current one: proposing the value it already holds,
# with evidence, adds a claim when accepted.
watchbook propose set ID FIELD VALUE --url URL --quote 'QUOTE' --confidence high --reason 'WHY' --run RUN -p DIR --json

# A new record: --evidence for each checkable field you set.
watchbook propose create TABLE --set FIELD=VALUE --evidence 'FIELD=URL QUOTE' --reason 'WHY' --run RUN -p DIR --json

# A record that no longer belongs, such as one that has closed.
watchbook propose retire ID --url URL --quote 'QUOTE' --reason 'WHY' --run RUN -p DIR --json
```

Each also takes `--note 'TEXT'` and `--dry-run`.

**Dry-run first, every time.** Add `--dry-run` to the same command (or to `propose --jsonl FILE`): every check runs, the quote check too, and nothing is stored. Fix anything that isn't `verified`, or a refusal, then run the same command without `--dry-run`. A dry run stores nothing, so repeat it as often as you need; the real proposal can't be withdrawn.

- **Values:** a bool is `true` or `false`; a date is `YYYY-MM-DD`; a list field (`multienum`, `multilink`) takes a comma-separated list; a link takes the other record's ID. An empty string clears a field.
- **Confidence** is how sure you are, `high`, `medium` or `low`. It's shown to the reviewer; Watchbook shows it as low when the quote doesn't verify.
- **For a batch**, write one JSON object per line and send them together, all or none: `watchbook propose --jsonl FILE -p DIR --json`. A line is `{"kind": "set", "rid": ..., "field": ..., "value": ..., "evidence": {"url": ..., "quote": ...}, "confidence": ..., "reason": ..., "note": ..., "run": ...}`, with values in their stored shape (a list as a JSON list, a bool as `true` or `false`). Add `"proposer_meta": {"agent": ..., "skill": "watchbook-research"}` so the reviewer knows where it came from.
- The MCP server offers the same: `describe_table`, `search_records`, `get_record`, `get_proposals`, then `propose_change`, `propose_record` and `propose_retire`.

## After proposing

Each proposal's `quote_check` says what Watchbook found:

| Result | Meaning | What to do |
|--------|---------|------------|
| `verified` | The quote is on the page. `exact` is `false` if it matched only ignoring case and punctuation. | Nothing. |
| `not_found` | The page was read, but the quote isn't on it. `reason` says why, and suggests another page if this one needs JavaScript. | Tell the person. Propose again only with a quote you have checked, and say the first one can be rejected. |
| `fetch_failed` | The page couldn't be read. | As for `not_found`, with a page that can be read. |
| `pending` | The page wasn't fetched in time. | Run `watchbook evidence recheck -p DIR`. |

A value that breaks the schema is refused (exit 4) and nothing is stored; fix the value, don't force it. Then tell the person what's waiting: `watchbook proposals --run RUN -p DIR`, and that they decide in `watchbook review`.

To reverse a change that was accepted by mistake, `watchbook undo PROPOSAL_ID --reason 'WHY' -p DIR --json` proposes undoing it (`PROPOSAL_ID` is the accepted proposal's number, not a record ID), for review like any other proposal; if it's refused, the message says why.

## Never

- Accept, reject or review a proposal, or use `--i-am-human`. Deciding is for people.
- Propose a fact you haven't read on its source, or a quote you haven't checked is on the page.
- Invent or alter a URL or a quote.
- Put more than one fact, or a comment, in a field.
- Send a large batch in one go: a person has to read every proposal.
