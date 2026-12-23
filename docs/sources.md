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

Give each kind of ID one lower-case key, the same in every adapter, so the same item from two sources carries the same IDs and can later be matched on them. An adapter that brings a new kind of ID adds its key here, with the form its values take. For `doi` and `arxiv`, `watchbook.sources.ids` has a function of the same name that gives that form from however a source writes the ID (`ids.doi("https://doi.org/10.1093/BIB/BBAD467")` is `10.1093/bib/bbad467`); pass the value through it rather than writing your own.

| Key | Holds | Example | Given by |
|-----|-------|---------|----------|
| `arxiv` | An arXiv ID, without its version; an old-style ID keeps its archive | `1706.03762`, `q-bio/0412001` | arXiv, OpenAlex |
| `doi` | A DOI in lower case, without `https://doi.org/` | `10.48550/arxiv.1706.03762` | arXiv, OpenAlex |
| `openalex` | An OpenAlex work ID | `W2626778328` | OpenAlex |
| `github` | A GitHub repository, as owner and name | `pallets/flask` | GitHub |
| `huggingface` | A Hugging Face repository, as its path on the Hub: `datasets/` and its name for a dataset, its name alone for a model | `datasets/rajpurkar/squad_v2`, `openai/whisper-large-v3-turbo` | Hugging Face |
| `kaggle` | A Kaggle dataset, as owner and name | `heptapod/titanic` | Kaggle |

A paper can have more than one DOI: arXiv's own (`10.48550/arxiv.` and its ID) and a journal's or conference's. Each source gives the one it knows best, so the same paper can come with different DOIs; its `arxiv` ID is the same from both.

| Key | Holds | Example | Given by |
|-----|-------|---------|----------|
| `arxiv` | An arXiv ID, without its version; an old-style ID keeps its archive | `1706.03762`, `q-bio/0412001` | arXiv, OpenAlex |
| `doi` | A DOI in lower case, without `https://doi.org/` | `10.48550/arxiv.1706.03762` | arXiv, OpenAlex |
| `openalex` | An OpenAlex work ID | `W2626778328` | OpenAlex |
| `github` | A GitHub repository, as owner and name | `pallets/flask` | GitHub |
| `huggingface` | A Hugging Face repository, as its path on the Hub: `datasets/` and its name for a dataset, its name alone for a model | `datasets/rajpurkar/squad_v2`, `openai/whisper-large-v3-turbo` | Hugging Face |
| `kaggle` | A Kaggle dataset, as owner and name | `heptapod/titanic` | Kaggle |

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

[ADR 12](adr/0012-fetcher-network-policy.md) keeps the quote check from fetching internal addresses, because the pages it fetches are named by agents. [ADR 18](adr/0018-what-adapters-may-fetch.md) applies the same checks to every adapter request. The `rss` adapter is why: its query is the feed's address, so whoever writes the query, an agent included, chooses where Watchbook connects. An adapter whose address is set in its code is guarded too, since DNS can still point its host at an internal address. Adapters have no allowlist yet, so no internal address can be reached, and proxy settings in the environment are ignored, since through a proxy the checks can't see where a request goes. What an adapter finds is different: a candidate's URL comes from outside, so Watchbook only ever fetches it through the quote check, under ADR 12, when a proposal cites it.

## What adapters share

An adapter asks its source through `watchbook.sources.http`, so every adapter treats an answer the same way:

- `open_client(transport, headers, auth=...)` gives a client naming Watchbook as the user agent, with a 60-second timeout, whose every request goes through the address checks above. Without a credential (no `auth` and no Authorization header) it follows up to 5 redirects, each checked, so a feed that moved is still read; with one it doesn't, since following a redirect could send the credential where no one chose, and a redirect fails the search. The `transport` is swapped for recorded answers in tests, and checked without DNS.
- `get(client, url, source=..., ...)` gives only a 200 answer, read in full up to 20 MB. Anything else fails the search with `SearchFailed`: a source that can't be reached, or an answer past that size; a 401 or 403, as the source refusing the credential (or the request without one), unless the 403 is a limit (no requests left, or a `Retry-After`, as GitHub's secondary limit gives); a status the adapter names in `query_errors`, as the source refusing the query, with its own message; and any other status. A source limiting requests is waited out, as below. No message carries a header's value, so a credential can't reach one.
- `secret(value, what=...)` holds a credential: it strips it, refuses anything but printable ASCII with no spaces with a `ValueError` that doesn't show it, and keeps it out of `repr` and `str`; `reveal()` gives it for the header that sends it.
- `checked_limit(limit)` refuses a `limit` below 1, and `checked_since(since)` a `since` with no time zone, both with `ValueError`.
- `paged(page, limit=..., per_page=...)` asks for page 1, 2 and so on until it has `limit` items or a page is short; with `past`, for a source that gives newest first, it stops at the first item too old.
- `mapped(source, items, found)` maps each item a source gave under one policy. `found` gives None for an item with nothing to triage, no title or no page to cite, and it is left out, with a warning on the `watchbook.sources.adapters` logger naming the source and the item, so a source that stops sending titles or links doesn't pass for a quiet day. An item that isn't an object, one `found` raises `Unreadable` for, or one whose `Found` raises `ValueError` (a date that isn't a day) fails the search with `SearchFailed` naming it: the source answered with nonsense, and an item quietly dropped would hide that. `required(item, key)` refuses a missing field and `nested(item, key)` an object that is something else, both with `Unreadable`. Any other exception from `found` is a bug in the adapter, and is raised as it is.

## The adapters Watchbook ships

| Adapter | Searches | Credentials | Without them |
|---------|----------|-------------|--------------|
| `arxiv` | arXiv's preprints | None | |
| `openalex` | OpenAlex's works | An API key, optional: free from openalex.org | About 100 searches a day; a key raises it tenfold |
| `github` | GitHub's repositories | A token, optional: any GitHub personal access token, with no scopes needed | 10 searches a minute; a token raises it to 30 |
| `huggingface-datasets`, `huggingface-models` | The Hugging Face Hub's datasets, or its models | A token, optional: a Hugging Face access token, read access | 500 requests per 5 minutes, shared by every request from one address |
| `kaggle` | Kaggle's datasets | A user name and API key, optional: from a Kaggle account's settings | Answered without them; Kaggle doesn't say its limits |
| `rss` | Any RSS or Atom feed | None | Each feed's own |

Credentials are the user's own, passed to the adapter from wherever they keep secrets, never written into code. Nothing reads one from `watchbook.yaml` or the environment yet: for now a credential is the adapter's own argument, given from Python, as in `OpenAlex(api_key=...)`, and watch definitions will be where it is set ([ROADMAP.md](../ROADMAP.md)). Each adapter holds a credential with `secret`, sends it in a header, never in the URL, and never shows it in a found item, an error message or its `repr`.

Every adapter takes `limit`, the most results one search gives (100 by default; one below 1 is refused with `ValueError`), and `max_wait` (60 seconds by default). When a source limits requests and says when it will answer again, the adapter waits that long, if it is no longer than `max_wait`, and carries on; otherwise the search fails with `SearchFailed`, saying when to try again. A search that fails this way loses nothing: the next search with the same `since` finds what it missed, and the inbox skips what it already holds.

### arXiv (`arxiv`)

`Arxiv(limit=100, max_wait=60)` searches arXiv's API. The query is arXiv's own search syntax, as in `ti:"attention is all you need"` or `cat:cs.CL AND abs:agents`, and `since` keeps papers submitted since then. A search is one request, for at most `limit` papers, newest first. Each paper is found at its abstract page (`https://arxiv.org/abs/` and its ID), with its title, submission date and abstract, and the IDs `arxiv` and `doi`: the first journal DOI arXiv lists (a paper can list several), else arXiv's own; the payload keeps every DOI listed. A query arXiv can't parse fails the search, as arXiv reports it as an entry at its `api/errors` page; any other entry arXiv gives wrongly is treated as `mapped` says. arXiv limits how often it may be asked, more tightly than it documents, and doesn't say when to try again, so a search it refuses (429) fails with `SearchFailed`, to be run again a few minutes later. It needs no key.

### OpenAlex (`openalex`)

`OpenAlex(api_key=None, limit=100, max_wait=60)` searches OpenAlex's works. The API key is optional: without one, OpenAlex allows a small daily budget, about a hundred searches, and a free key from openalex.org raises it tenfold. Use your own key, from wherever you keep secrets, never one written into code. The key is sent in a header, never in the URL, and never appears in a found item or an error message. The query is OpenAlex's full-text search, and `since` keeps works published since that day. A search pages through the results, 100 at a time, up to `limit`, asking only for the fields a found item is made from, so each work's payload is a few KB rather than about 25. Each work is found at its arXiv abstract page when it is on arXiv, else at its publisher's page or its DOI, with its title, publication date, abstract and licence (OpenAlex's own name for it, such as `cc-by`), and the IDs `openalex`, `doi` and, when it is on arXiv, `arxiv`. A work with no title is left out. A refused key, a spent rate or daily budget, or a work OpenAlex gives wrongly (no ID, or a date that isn't a real day) fails the search with `SearchFailed`; a per-second limit, which OpenAlex says to wait out for about a second, is waited out, and its daily budget, which lasts until the day ends, isn't. Without a key, a spent limit's message suggests getting one.

`since` means a different date for each source. arXiv keeps papers by when their first version was submitted, to the minute; OpenAlex keeps works by when they were published, to the day. The two can be a year apart for the same paper: arXiv dates 2010.13154 2020-10-25, and OpenAlex 2021-05-13, when it appeared in a conference's proceedings.

### GitHub (`github`)

`GitHub(token=None, limit=100, max_wait=60)` searches GitHub's repositories. The query is GitHub's repository search syntax, as in `topic:llm stars:>50`, and `since` adds `created:>=` that day, so a search finds repositories created since then. A search pages through the results, 100 at a time, up to `limit`; GitHub gives at most 1,000 for one search, so a `limit` above that is refused with `ValueError`. Each repository is found at its GitHub page, with its owner and name as its title, its creation date and description, its licence (an SPDX ID, or `Other` for a licence file GitHub can't identify), and the ID `github`. A refused token, a query GitHub can't parse, a spent limit, or a search GitHub says timed out with only some results fails the search with `SearchFailed`.

### Hugging Face (`huggingface-datasets`, `huggingface-models`)

`HuggingFaceDatasets(token=None, limit=100, max_wait=60)` searches the Hub's datasets, and `HuggingFaceModels`, with the same settings, its models: two adapters, as a dataset and a model can share a name. The query is the Hub's search, which matches words in a repository's name, not its description: `squad` finds `rajpurkar/squad_v2`, but `Stanford Question Answering` doesn't, though its description says it. Results come newest first, by when the repository was created, and a search stops at `limit` or at the first repository created before `since`; one with no creation date fails the search, so it can't end the search unseen. Each is found at its Hub page, with its name as its title, its creation date, its description (datasets only), its licence from its `license:` tag (the Hub's own name, such as `cc-by-4.0` or `apache-2.0`), and the ID `huggingface`.

### Kaggle (`kaggle`)

`Kaggle(username=None, key=None, limit=100, max_wait=60)` searches Kaggle's datasets, with a user name and API key if given, both or neither. The query is Kaggle's dataset search. Results come newest published first, 20 a page, up to `limit`. Kaggle gives only when a dataset was last updated, so that is its date, and a search stops at the first dataset updated before `since`: it finds every dataset published since then, and some older ones updated since. One with no date fails the search, so it can't end the search unseen. Each dataset is found at its Kaggle page, with its title, its subtitle as the snippet, its licence as Kaggle names it (such as `CC0: Public Domain`; none when Kaggle says `Unknown`), and the ID `kaggle`. Kaggle's pages are built with JavaScript, so the quote check may not read them: a proposal from a Kaggle candidate may need to cite another page.

### RSS and Atom feeds (`rss`)

`Rss(limit=100, max_wait=60)` reads any RSS or Atom feed: the query is the feed's address, as in `https://rss.arxiv.org/rss/cs.DL`, so one adapter serves every feed. A search reads the feed once and gives its entries in the feed's order, up to `limit`, leaving out those published before `since`; an entry with no date is kept, and one with no link or title is left out. Each entry is found at its link, without tracking parameters (`utm_*` and a few others, such as `fbclid` and the BBC's `at_medium`), so the same article from two feeds has one URL; with its title, date and summary, and the feed's Creative Commons licence if it names one. A slightly broken feed, such as one with an unescaped `&`, is read anyway; one that isn't a feed at all fails the search.

Every feed adapter, arXiv's included, reads feeds with feedparser, which never expands an XML entity bomb or reads an external entity.

## The adapters Watchbook ships

| Adapter | Searches | Credentials | Without them |
|---------|----------|-------------|--------------|
| `arxiv` | arXiv's preprints | None | |
| `openalex` | OpenAlex's works | An API key, optional: free from openalex.org | About 100 searches a day; a key raises it tenfold |
| `github` | GitHub's repositories | A token, optional: any GitHub personal access token, with no scopes needed | 10 searches a minute; a token raises it to 30 |
| `huggingface-datasets`, `huggingface-models` | The Hugging Face Hub's datasets, or its models | A token, optional: a Hugging Face access token, read access | 500 requests per 5 minutes, shared by every request from one address |
| `kaggle` | Kaggle's datasets | A user name and API key, optional: from a Kaggle account's settings | Answered without them; Kaggle doesn't say its limits |
| `rss` | Any RSS or Atom feed | None | Each feed's own |

Credentials are the user's own, passed to the adapter from wherever they keep secrets, never written into code. Each adapter sends them in a header, never in the URL, and never shows them in a found item, an error message or its `repr`.

Every adapter takes `limit`, the most results one search gives (100 by default; one below 1 is refused with `ValueError`), and `max_wait` (60 seconds by default). When a source limits requests and says when it will answer again, the adapter waits that long, if it is no longer than `max_wait`, and carries on; otherwise the search fails with `SearchFailed`, saying when to try again. A search that fails this way loses nothing: the next search with the same `since` finds what it missed, and the inbox skips what it already holds.

### arXiv (`arxiv`)

`Arxiv(limit=100, max_wait=60)` searches arXiv's API. The query is arXiv's own search syntax, as in `ti:"attention is all you need"` or `cat:cs.CL AND abs:agents`, and `since` keeps papers submitted since then. A search is one request, for at most `limit` papers, newest first. Each paper is found at its abstract page (`https://arxiv.org/abs/` and its ID), with its title, submission date and abstract, and the IDs `arxiv` and `doi`: the first journal DOI arXiv lists (a paper can list several), else arXiv's own; the payload keeps every DOI listed. arXiv limits how often it may be asked, more tightly than it documents, and doesn't say when to try again, so a search it refuses (429) fails with `SearchFailed`, to be run again a few minutes later. It needs no key.

### OpenAlex (`openalex`)

`OpenAlex(api_key=None, limit=100, max_wait=60)` searches OpenAlex's works. The API key is optional: without one, OpenAlex allows a small daily budget, about a hundred searches, and a free key from openalex.org raises it tenfold. Use your own key, from wherever you keep secrets, never one written into code. The key is sent in a header, never in the URL, and never appears in a found item or an error message. The query is OpenAlex's full-text search, and `since` keeps works published since that day. A search pages through the results, 100 at a time, up to `limit`. Each work is found at its arXiv abstract page when it is on arXiv, else at its publisher's page or its DOI, with its title, publication date, abstract and licence (OpenAlex's own name for it, such as `cc-by`), and the IDs `openalex`, `doi` and, when it is on arXiv, `arxiv`. A work with no title is left out. A refused key, a spent rate or daily budget, or a work OpenAlex gives wrongly (no ID, or a date that isn't a real day) fails the search with `SearchFailed`; without a key, a spent limit's message suggests getting one.

### GitHub (`github`)

`GitHub(token=None, limit=100, max_wait=60)` searches GitHub's repositories. The query is GitHub's repository search syntax, as in `topic:llm stars:>50`, and `since` adds `created:>=` that day, so a search finds repositories created since then. A search pages through the results, 100 at a time, up to `limit`; GitHub gives at most 1,000 for one search. Each repository is found at its GitHub page, with its owner and name as its title, its creation date and description, its licence (an SPDX ID, or `Other` for a licence file GitHub can't identify), and the ID `github`. A refused token, a query GitHub can't parse, a spent limit, or a search GitHub says timed out with only some results fails the search with `SearchFailed`.

### Hugging Face (`huggingface-datasets`, `huggingface-models`)

`HuggingFaceDatasets(token=None, limit=100, max_wait=60)` searches the Hub's datasets, and `HuggingFaceModels`, with the same settings, its models: two adapters, as a dataset and a model can share a name. The query is the Hub's search, which matches words in a repository's name, not its description: `squad` finds `rajpurkar/squad_v2`, but `Stanford Question Answering` doesn't, though its description says it. Results come newest first, by when the repository was created, and a search stops at `limit` or at the first repository created before `since`. Each is found at its Hub page, with its name as its title, its creation date, its description (datasets only), its licence from its `license:` tag (the Hub's own name, such as `cc-by-4.0` or `apache-2.0`), and the ID `huggingface`.

### Kaggle (`kaggle`)

`Kaggle(username=None, key=None, limit=100, max_wait=60)` searches Kaggle's datasets, with a user name and API key if given, both or neither. The query is Kaggle's dataset search. Results come newest published first, 20 a page, up to `limit`. Kaggle gives only when a dataset was last updated, so that is its date, and a search stops at the first dataset updated before `since`: it finds every dataset published since then, and some older ones updated since. Each dataset is found at its Kaggle page, with its title, its subtitle as the snippet, its licence as Kaggle names it (such as `CC0: Public Domain`; none when Kaggle says `Unknown`), and the ID `kaggle`. Kaggle's pages are built with JavaScript, so the quote check may not read them: a proposal from a Kaggle candidate may need to cite another page.

### RSS and Atom feeds (`rss`)

`Rss(limit=100, max_wait=60)` reads any RSS or Atom feed: the query is the feed's address, as in `https://rss.arxiv.org/rss/cs.DL`, so one adapter serves every feed. A search reads the feed once and gives its entries in the feed's order, up to `limit`, leaving out those published before `since`; an entry with no date is kept, and one with no link or title is left out. Each entry is found at its link, without tracking parameters (`utm_*` and a few others, such as `fbclid` and the BBC's `at_medium`), so the same article from two feeds has one URL; with its title, date and summary, and the feed's Creative Commons licence if it names one. A slightly broken feed, such as one with an unescaped `&`, is read anyway; one that isn't a feed at all fails the search.

Every feed adapter, arXiv's included, reads feeds with feedparser, which never expands an XML entity bomb or reads an external entity.

## Registering one

Watchbook registers its own adapters this way. An installed package registers its adapters under the `watchbook.sources` entry point, each named by its `id`:

```toml
[project.entry-points."watchbook.sources"]
releases = "my_package.releases:Releases"
```

`find_adapter(name)` gives the installed adapter class with that ID, loading no other, so a broken package elsewhere can't stop it. It raises `AdapterLoadError` when no package, or more than one, installs an adapter by that name, or when its entry point fails to load, doesn't name a `SourceAdapter` subclass, or is named other than the adapter's `id`. `load_adapters()` gives every installed adapter that loads, by ID, and lists what is wrong with each one that doesn't, so one broken package doesn't hide the others. A name that more than one package installs is left out and listed too, as `find_adapter` refuses it.

## Testing one

Tests never touch the network. Record the source's answers once and serve them in the test, through the adapter's own settings (an HTTP transport, a base URL, or a folder of recorded responses), and check what `search` gives for them: the titles, normalised URLs, dates and IDs. For an adapter that takes a `transport`, `watchbook.sources.recording` does both: `record(make, query, path)` runs one search through the adapter over the network and saves each answer (the first at `path`, further pages beside it as `-2`, `-3`), and `replaying(*paths)` serves them back in order. Record without credentials, so none reaches a fixture, and say whose content each recorded answer is, and on what terms, as [`tests/fixtures/sources/README.md`](../tests/fixtures/sources/README.md) does for Watchbook's own.
