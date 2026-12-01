# Demo: the loop, end to end

Five commands take the example register through the whole loop: seed it from the spreadsheet, propose three changes as an agent would, see what the quote check made of them, review them as a person, and export the updated spreadsheet. Run them from the repository root. They work on a copy in a temporary folder, so the example stays as it is.

```sh
DEMO="$(mktemp -d)/frameworks"
cp -R examples/frameworks "$DEMO" && rm -rf "$DEMO/data"

uv run watchbook import "$DEMO/frameworks.xlsx" -p "$DEMO"
uv run watchbook propose --jsonl "$DEMO/demo/proposals.jsonl" -p "$DEMO"
uv run watchbook proposals -p "$DEMO"
uv run watchbook review -p "$DEMO"
uv run watchbook export "$DEMO/frameworks-reviewed.xlsx" -p "$DEMO"
```

## What happens

**Import** seeds the register from `frameworks.xlsx`: 22 records, logged as one seed event. Nothing has a claim yet.

**Propose** reads [`demo/proposals.jsonl`](demo/proposals.jsonl), three changes in the shape an agent sends (one JSON object per line), and fetches each cited page to check its quote:

| # | Change | Evidence | Quote check |
|---|--------|----------|-------------|
| 1 | FastAPI's summary, closer to its own wording | A sentence copied from FastAPI's README | `verified` |
| 2 | Django's summary, shorter | A paraphrase of Django's README, not its words | `not_found` |
| 3 | Flask's `async_support` to `native` | A link to a file that doesn't exist | `fetch_failed` |

All three are stored as pending proposals: a quote that doesn't check out is shown to the reviewer, never hidden, and the proposal's confidence is shown capped at low.

**Proposals** lists them:

```
#1 set F003.summary: ... [verified] pending
#2 set F001.summary: ... [not_found] pending
#3 set F002.async_support: "optional" -> "native" [fetch_failed] pending
```

**Review** is for people, at a terminal. It starts by printing the spot-check seed, which `--seed` repeats. Proposal 1 is the only one the engine can vouch for, so it's shown first as a spot-check (10% of one proposal, rounded up), leaving nothing to accept in one go. Each card shows the change, the quote and the quote check's result. Type `a` to accept proposal 1, then `r` to reject 2 and 3, with a note if you like.

**Export** writes `frameworks-reviewed.xlsx`, with FastAPI's new summary in it. `uv run watchbook history F003 -p "$DEMO"` shows the change, who accepted it and the quote behind it.

The quote check fetches the pages live, so the demo needs a network connection. To run it offline instead, against the recorded copies of these pages in `fixtures/pages/`, set the environment variable first, as the tests do (`tests/test_demo.py`):

```sh
export WATCHBOOK_RECORDED_PAGES="$PWD/examples/frameworks/fixtures/manifest.json"
```
