# 11. The quote check, revised

- Status: Accepted
- Date: 2026-12-01
- Supersedes: [ADR 6](0006-deterministic-quote-check.md), in part: how text is extracted and matched, and when the check runs

## Context

[ADR 6](0006-deterministic-quote-check.md) settled what the quote check does: fetch the cited page, extract the text a reader sees, normalise it, and look for the quote. Building it raised choices ADR 6 left open:

- which extractor to use;
- how to strip Markdown, which most evidence will be in, since it is mostly raw files on GitHub;
- how tolerant the match should be;
- what to do when pages are slow.

Testing against real pages showed that a page dripping its body slowly could hold a proposal for minutes, and that a batch fetched its pages one at a time.

## Decision

- **Whole-page visible text, not a main-content extractor.** HTML is read with the standard library's parser: scripts, styles and the document head are dropped, and block elements start new lines, so a table's label and value read as one line. Readability-style extractors keep an article's main content and throw boilerplate away. A verifier wants the opposite trade, because a quote may sit in a table, a sidebar or a footer.
- **Markdown is rendered, not stripped.** Markdown goes through a CommonMark parser (markdown-it-py, with tables) and then through the HTML extractor, so a quote copied from the rendered page matches. reStructuredText keeps a light stripper, because the full parser is a heavy dependency for little gain.
- **Exact first, then a labelled loose match.** After normalising whitespace, quotation marks and dashes, the quote is looked for exactly. If that fails, a fallback ignores case and punctuation (the same words in the same order). Either gives `verified`, but the result records `exact: false` for the fallback, the reviewer sees it, and only an exact match counts towards bulk accept ([ADR 10](0010-reviewing-in-bulk.md)).
- **The check runs when a proposal is made, within limits.**
  - The pages a call cites are fetched in parallel, each once.
  - `evidence.timeout_seconds` limits one whole fetch by the clock, not each read.
  - `evidence.batch_seconds` limits the whole call.
  - A proposal whose page isn't fetched in time is stored with the result `pending`, which never counts towards bulk accept, and `watchbook evidence recheck` finishes it.
  - The agent still learns at once about every page that was fetched in time.

## Consequences

- Quotes in tables, lists and rendered Markdown verify, at the cost of also matching text a main-content extractor would have discarded.
- One more dependency, markdown-it-py, which the CLI framework already pulls in.
- A loose match can still let a meaning-changing difference in punctuation through, but it is visible and never bulk accepted.
- No propose call runs longer than the batch limit, plus the time to store, however slow the pages are. `pending` is a fourth quote-check result that agents and reviewers must handle.
