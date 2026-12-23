# 18. What source adapters may fetch

- Status: Proposed
- Date: 2026-12-22
- Extends: [ADR 12](0012-fetcher-network-policy.md), from the quote check to source adapters

## Context

[ADR 12](0012-fetcher-network-policy.md) keeps the quote check from fetching internal addresses, because the URLs it fetches are named by agents. Source adapters were left out of it: an adapter is installed code that asks the source it was written for, at an address set in its code, so nothing from outside chooses where it connects ([docs/sources.md](../sources.md)).

The `rss` adapter breaks that assumption. Its query is the feed's address, so whoever writes the query chooses where Watchbook connects. Today only a person running Python can call an adapter, but watch definitions and the MCP server are meant to name queries. Once they do, a query of `http://169.254.169.254/` or `http://localhost:8080/` would be fetched, and whatever answered would be stored as candidates, in the store and the snapshot. That is the hole ADR 12 closed for the quote check.

An adapter whose address is fixed in its code is safer, but not safe in the same way: DNS can still resolve its host to an internal address.

Letting agents write queries is worth keeping: an agent researching a topic tries new search terms as it learns, and finds new feeds to watch. What a query finds only becomes a candidate, and nothing reaches the register without a proposal a person reviews, so the risk to guard against is where Watchbook connects, not what it reads.

## Decision

- **Every adapter request is guarded as the quote check's are.** The client every adapter asks its source through (`watchbook.sources.http.open_client`) uses ADR 12's guarded transport: internal addresses and the name `localhost` are refused, every address a host resolves to is checked, and the connection goes to the address that was checked. This applies to every adapter, not only to those whose query is an address, so an adapter's author doesn't have to decide whether it needs the guard.
- **Agents may name any public address.** Where a query is an address, as for `rss`, an agent may write it, as it writes search terms for other adapters. The guard is what keeps that safe.
- **No allowlist yet.** Adapters use an empty network policy, so no internal address can be reached. A project that needs a feed on its intranet waits for watch definitions, which can carry an allowlist like `evidence.allow_hosts`.
- **No proxies.** As in ADR 12, the `HTTP_PROXY` and `HTTPS_PROXY` environment variables are ignored, since through a proxy the checks can't see where a request goes.
- **Redirects are followed only without a credential.** A request that carries no credential follows redirects, up to the quote check's limit, and the guard checks every hop, so a feed that moved or went from `http` to `https` is still read. A request with a credential doesn't follow them, and a redirect fails the search: a credential sent in a header of the adapter's own isn't removed when a redirect goes to another host, so following one could send it there.
- **A refusal says what was refused.** The search fails with `SearchFailed`, naming the address and why it was refused. That message is Watchbook's own and holds no header, so it can't carry a credential.
- **Tests keep injecting a transport.** An injected transport is wrapped by the guard without pinning, so the checks run in tests without DNS or the network.

## Consequences

- No query, whoever writes it, can make Watchbook read the machine's or the network's internal services through an adapter.
- An agent can start watching a new feed on its own. A noisy or misleading feed fills the inbox with candidates, which triage dismisses; it can't change the register.
- An adapter can't reach a source on a private network or through a corporate proxy until an allowlist and a proxy setting exist. That includes the API adapters, which a proxy-only network can't use at all.
- The guard costs a DNS lookup per request. Adapters make a handful of requests per search, so this doesn't matter.
- `docs/sources.md` stops saying that ADR 12 doesn't apply to adapters.
