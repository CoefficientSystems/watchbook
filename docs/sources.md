# Source adapters

A source adapter searches one source, such as a news feed, GitHub or arXiv, and maps each result to a **found item** itself. What it finds goes into the **inbox** as **candidates**, which wait for triage: an agent or a person turns each one into a proposal or dismisses it, and a person still reviews every proposal ([ADR 5](adr/0005-agents-propose-people-accept.md), [ADR 17](adr/0017-agents-triage-the-inbox.md)). Each adapter maps its own results, so no code pairs each source with each table.

An adapter isn't a **source** in the store's sense, which is a page cited as evidence ([CONTEXT.md](../CONTEXT.md)).

## Writing one

An adapter extends `SourceAdapter`, gives its `id`, and implements `search`:

```python
from collections.abc import Iterator
from datetime import datetime

from watchbook.sources import Found, SearchFailed, SourceAdapter


class Releases(SourceAdapter):
    """Finds framework releases in a feed (here, a fixed list)."""

    id = "releases"

    def __init__(self, token: str | None = None) -> None:
        self.token = token  # settings are the adapter's own arguments

    def search(self, query: str, since: datetime | None) -> Iterator[Found]:
        items = [
            {
                "title": "Django 6.0 released",
                "link": "https://example.org/django-6",
                "day": "2026-12-03",
            },
            {
                "title": "Flask 3.2 released",
                "link": "https://example.org/flask-3.2#notes",
                "day": "2026-11-20",
            },
        ]
        if not items:
            raise SearchFailed("the feed answered 503")
        for item in items:
            if query.lower() in item["title"].lower():
                yield Found(
                    query=query,
                    title=item["title"],
                    url=item["link"],
                    date=item["day"],
                    snippet=f"{item['title']} on {item['day']}.",
                    payload=item,
                )
```

- `id` names the adapter: candidates record it as their `source`, and it is the name of its entry point (below).
- `search(query, since)` gives what the source holds for `query`, new since `since`, an aware time, or with no lower bound when it is `None`. Raise `SearchFailed` when the source can't be searched: it is down, refuses the request or answers with nonsense. Any other exception is a bug in the adapter.
- Settings such as an API token are the adapter's own `__init__` arguments.

## Found items

A `Found` is one result, as the adapter maps it:

| Field | What it holds |
|-------|---------------|
| `query` | The search that found it. |
| `title` | The item's title. |
| `url` | The item's own page, an `http` or `https` address, which is the evidence if it is proposed and no other page is cited. It is kept normalised: scheme and host in lower case, no default port, no fragment. |
| `external_ids` | Its other IDs, such as a DOI or a repository's name. Not `url`, which has its own field. |
| `date` | The item's own date, as `YYYY-MM-DD`, if it has one. |
| `snippet` | A short extract, for whoever triages it. |
| `licence` | Its licence as the source names it, if it names one: an SPDX ID (`MIT`, `CC-BY-4.0`) where the source gives one, else the source's own name for it. |
| `payload` | The source's raw result, as JSON, so nothing the source said is lost. |

A `Found` that breaks these rules (no title or query, a `url` that isn't an `http` or `https` address, a `url` in `external_ids`, a date that isn't a real `YYYY-MM-DD` day) raises `ValueError` as it is made, so a badly mapped result fails in the adapter rather than reaching the inbox.

### External ID keys

Give each kind of ID one lower-case key, the same in every adapter, so the same item from two sources carries the same IDs and can later be matched on them. An adapter that brings a new kind of ID adds its key here, with the form its values take.

| Key | Holds | Example | Given by |
|-----|-------|---------|----------|
| `arxiv` | An arXiv ID, without its version; an old-style ID keeps its archive | `1706.03762`, `q-bio/0412001` | arXiv, OpenAlex |
| `doi` | A DOI in lower case, without `https://doi.org/` | `10.48550/arxiv.1706.03762` | arXiv, OpenAlex |
| `openalex` | An OpenAlex work ID | `W2626778328` | OpenAlex |

A paper can have more than one DOI: arXiv's own (`10.48550/arxiv.` and its ID) and a journal's or conference's. Each source gives the one it knows best, so the same paper can come with different DOIs; its `arxiv` ID is the same from both.

## Filling the inbox

`fill_inbox(store, adapter, query, since)` runs one search and adds each new item to the inbox as a candidate with status `new`. An item whose URL is already in the inbox, from any adapter and with any status, is skipped, so running a search again adds only what is new. The whole search runs before anything is written, so a failure adds nothing and the store isn't locked while the source is searched. Until watches run searches on a schedule ([ROADMAP.md](../ROADMAP.md)), call it from Python:

```python
from datetime import UTC, datetime

from watchbook.sources import fill_inbox
from watchbook.store.sql import SqlStore

store = SqlStore("sqlite://")  # in memory, for the example
added = fill_inbox(store, Releases(), "django", datetime(2026, 11, 1, tzinfo=UTC))
again = fill_inbox(store, Releases(), "django", None)

[(c.source, c.title, c.external_ids["url"], c.status) for c in added]
# [('releases', 'Django 6.0 released', 'https://example.org/django-6', 'new')]
assert again == []  # already in the inbox
```

## Triaging the inbox

Each new candidate is triaged once, from the command line or over MCP ([cli.md](cli.md)):

- `watchbook inbox` (MCP `list_candidates`) lists the new candidates.
- `watchbook inbox propose ID --table T --fields JSON --quote FIELD=QUOTE` (MCP `propose_from_candidate`) turns one into a `create` proposal, and marks it `proposed`. Each quote cites the candidate's own URL, or the page `--url` (MCP `evidence_url`) names instead: the publisher's page, say, for a candidate found through an aggregator or a redirect link, as research cites the primary source.
- `watchbook inbox dismiss ID --reason TEXT` (MCP `dismiss_candidate`) dismisses one, saying why.

Each records who triaged the candidate and when. A candidate stays `proposed` whatever happens to its proposal; the status `duplicate` is kept for matching candidates against each other and the register, which is still to come.

## Adapters and the network policy

[ADR 12](adr/0012-fetcher-network-policy.md) keeps the quote check from fetching internal addresses, because the pages it fetches are named by agents. It doesn't apply to an adapter's own requests: an adapter is installed code that asks the source it was written for, at addresses set in its code or its settings. What an adapter finds is different: a candidate's URL comes from outside, so Watchbook only ever fetches it through the quote check, under ADR 12, when a proposal cites it.

## The adapters Watchbook ships

### arXiv (`arxiv`)

`Arxiv(limit=100)` searches arXiv's API. The query is arXiv's own search syntax, as in `ti:"attention is all you need"` or `cat:cs.CL AND abs:agents`, and `since` keeps papers submitted since then. A search is one request, for at most `limit` papers, newest first. Each paper is found at its abstract page (`https://arxiv.org/abs/` and its ID), with its title, submission date and abstract, and the IDs `arxiv` and `doi`: the first journal DOI arXiv lists (a paper can list several), else arXiv's own; the payload keeps every DOI listed. arXiv limits how often it may be asked: a search it refuses (429) fails with `SearchFailed`, to be run again a few minutes later. It needs no key.

### OpenAlex (`openalex`)

`OpenAlex(api_key=None, limit=100)` searches OpenAlex's works. The API key is optional: without one, OpenAlex allows a small daily budget, about a hundred searches, and a free key from openalex.org raises it tenfold. Use your own key, from wherever you keep secrets, never one written into code. The key is sent in a header, never in the URL, and never appears in a found item or an error message. The query is OpenAlex's full-text search, and `since` keeps works published since that day. A search pages through the results, 100 at a time, up to `limit`. Each work is found at its arXiv abstract page when it is on arXiv, else at its publisher's page or its DOI, with its title, publication date and abstract, and the IDs `openalex`, `doi` and, when it is on arXiv, `arxiv`. A work with no title is left out. A refused key, or a spent rate or daily budget, fails the search with `SearchFailed`; without a key, the message suggests getting one.

## Registering one

Watchbook registers its own adapters this way. An installed package registers its adapters under the `watchbook.sources` entry point, each named by its `id`:

```toml
[project.entry-points."watchbook.sources"]
releases = "my_package.releases:Releases"
```

`find_adapter(name)` gives the installed adapter class with that ID, loading no other, so a broken package elsewhere can't stop it. It raises `AdapterLoadError` when no package, or more than one, installs an adapter by that name, or when its entry point fails to load, doesn't name a `SourceAdapter` subclass, or is named other than the adapter's `id`. `load_adapters()` gives every installed adapter that loads, by ID, and lists what is wrong with each one that doesn't, so one broken package doesn't hide the others. A name that more than one package installs is left out and listed too, as `find_adapter` refuses it.

## Testing one

Tests never touch the network. Record the source's answers once and serve them in the test, through the adapter's own settings (an HTTP transport, a base URL, or a folder of recorded responses), and check what `search` gives for them: the titles, normalised URLs, dates and IDs.
