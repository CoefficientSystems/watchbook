# 6. A deterministic quote check in the core

- Status: Accepted
- Date: 2026-11-17
- Superseded in part by: [ADR 11](0011-quote-check-revised.md), on extraction, matching and time limits; see also [ADR 12](0012-fetcher-network-policy.md) on what may be fetched

## Context

An agent can cite a real page and still misquote it, or invent a quote outright. A reviewer can't open every source, so proposals need a cheap, trustworthy signal that the cited text really is there.

## Decision

Fields can be marked `checkable`, which means they only change with a source URL and a verbatim quote. For every such proposal Watchbook fetches the page itself and extracts its text:

- HTML: the visible text, without scripts and styles;
- PDF: the text layer;
- plain text and JSON: as served;
- Markdown and reStructuredText (recognised by a `.md` or `.rst` path when served as plain text): stripped of markup, so the quote is what a reader of the rendered page sees.

It then normalises whitespace, quotation marks and dashes in both the text and the quote, and looks for the quote. Quotes must be at least 16 characters long after normalisation, so that a short string such as `MIT` can't verify by chance. The result is one of:

- `verified`: the quote is on the page;
- `not_found`: the page was fetched but the quote isn't on it;
- `fetch_failed`: the page couldn't be fetched or read (an error status, an unsupported content type, or a body over the configured size limit).

The extracted, normalised text is stored with the claim, deduplicated by its hash, so a reviewer can see the quote in context and the check can be re-run after the page changes or disappears.

Only `verified` makes a proposal eligible for bulk accept. `not_found` and `fetch_failed` lower its confidence and leave it for one-by-one review; a person can still accept it.

The check is ordinary code, not a model.

## Consequences

- The same page and quote always give the same result, so the check is testable with recorded pages and never needs the network in tests.
- It proves the words are on the page, not that they support the proposed value. That judgement stays with the reviewer, who can read the stored text.
- Storing extracted text makes the database larger. Registers are small and many claims share a page, so this is acceptable.
- Pages that change or need JavaScript to render will give `not_found` or `fetch_failed`. Stable sources are preferred.
- Some sites answer automated clients with a bot-check page and a 200 status (pypi.org's HTML pages do). The check doesn't try to detect these: the quote simply isn't in the text, so the result is `not_found`. Detection would be heuristic, and the reviewer still sees the stored text.
