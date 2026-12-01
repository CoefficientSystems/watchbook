# 12. What the quote check may fetch

- Status: Accepted
- Date: 2026-12-01

## Context

The quote check fetches whatever URL a proposer cites ([ADR 6](0006-deterministic-quote-check.md)). It keeps the page's text in the store and the snapshot, and echoes the passage it matched back to the proposer.

That was harmless while only the CLI, running as its user, could propose. The MCP server and the review UI change that: a remote agent will be able to make Watchbook fetch a URL of its choosing. Testing showed that a public-looking URL redirecting to `127.0.0.1` was followed, and the internal page's text came back to the proposer and went into the snapshot. The same works for a cloud metadata address or a service on the private network.

## Decision

- **Internal addresses are refused.** The fetcher refuses loopback, private (RFC 1918), link-local (including 169.254.169.254), carrier-grade NAT, unique-local, multicast, unspecified and reserved addresses, and their IPv6 equivalents, including the deprecated site-local range and IPv4 addresses carried in IPv6 ones (mapped, compatible, 6to4 and NAT64). It also refuses the name `localhost`.
- **Every hop is checked.** The rule applies to the first URL and to every redirect. A host with any internal address is refused, even if it also has public ones.
- **It connects to the address it checked.** The fetcher resolves the host, checks every address, and then connects to a checked address, keeping the host name for TLS, so a second DNS lookup can't point it somewhere else. Connections aren't kept open to be reused, so a connection checked for one host never serves another.
- **An allowlist opens what a project needs.** `evidence.allow_hosts` lists host names (`wiki.example.org`), domains with their subdomains (`.example.org`), and IP addresses or networks (`10.20.0.0/16`) the project may cite even though they are internal.
- **No proxies, for now.** Through a proxy, the proxy makes the real connection and the checks above can't see where it goes. So the fetcher ignores the `HTTP_PROXY` and `HTTPS_PROXY` environment variables. An explicit `evidence.proxy` setting can come later, if a project needs one.
- **A refusal is a `fetch_failed`**, whose reason names the address, why it was refused, and `evidence.allow_hosts`.

## Consequences

- Neither an agent nor a redirect can make Watchbook read the machine's or the network's internal services, whichever surface it proposes through.
- A project that cites an intranet page must list it in `evidence.allow_hosts`.
- Watchbook can't fetch evidence from behind a corporate proxy until the proxy setting exists.
- Tests inject a resolver, so the checks run without DNS or the network.
