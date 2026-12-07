# 16. Serving the review UI locally

- Status: Proposed
- Date: 2026-12-04
- Adds to: [ADR 1](0001-framework-agnostic-core.md), whose first releases are single-user and local, with no sign-in

## Context

`watchbook serve` runs the review UI and the MCP server in one process, so a person reviews in a browser while an agent proposes over HTTP. [ADR 1](0001-framework-agnostic-core.md) keeps the first releases single-user and local, with no sign-in. But "local" isn't a security property on its own: a server on 127.0.0.1 can still be reached three ways that a reviewer wouldn't expect.

- **Another machine**, if the server listens on an address other than loopback. With no sign-in, anyone who can reach it can read the register, propose, and, once the review queue lands, accept and reject.
- **DNS rebinding.** A web page the reviewer visits can point its own host name at 127.0.0.1 and then read the server's pages as if they were its own. The browser sends that name in the `Host` header.
- **Forged requests.** A web page the reviewer visits can post a form to `http://127.0.0.1:8000/`. The browser sends it with the right `Host` header, so a Host check doesn't stop it, and the review UI's actions will be posts.

FastMCP has a Host and Origin check of its own, but it is off unless switched on, and in the mode meant for local servers it accepts a request from any page served from a loopback address, such as another local development server on another port. Through `/mcp` an agent can also make Watchbook fetch the pages it cites, which [ADR 12](0012-fetcher-network-policy.md) already constrains.

## Decision

- **Loopback by default.** `serve` listens on 127.0.0.1. A `--host` that isn't loopback (an address in 127.0.0.0/8 or ::1, or `localhost`) is refused with `serve.not_loopback`, unless `--allow-remote` is given. `localhost` means 127.0.0.1 and isn't looked up: it often resolves to ::1 first, and a server on ::1 alone refuses clients configured with 127.0.0.1. An IPv4 address written in IPv6 form (`::ffff:127.0.0.1`) isn't loopback here: it can't be listened on, and Python versions disagree about it.
- **`--allow-remote` warns on every start.** It prints to stderr that there is no sign-in and lists what anyone who can reach the address can do: read the register, propose changes, accept or reject proposals in the review UI, and make Watchbook fetch the pages it cites. The warning is written for what the review UI will do, so it doesn't change when accept lands.
- **The Host header must be a name a page can't point here.** That is a loopback name (`localhost`, `127.0.0.1`, `[::1]`) or the address served; on an address that isn't loopback, any IP address too. Any other name is refused with 400. DNS rebinding works by making the attacker's own name resolve to the server, so the browser sends that name as the Host; an IP address can't be rebound. This holds with `--allow-remote` as well: there, rebinding would let a site outside the network reach the server through the reviewer's browser, which reaching the network directly would not. A server reached over a network is reached at its IP address.
- **A state-changing request from another site is refused** with 403. Any method but GET, HEAD and OPTIONS is refused when its `Origin` header names another site, or, without an `Origin`, when `Sec-Fetch-Site` says it came from another site. A request with neither header didn't come from a browser page and goes through. The check stays on with `--allow-remote`. It compares `Origin` with the `Host` header, which is sound only because the Host check runs first: a page can't choose a Host this server answers. It lives in the app every page is built on, so a new action is covered without anyone remembering to add it. It covers `/mcp` too, so the server has one rule for every request rather than FastMCP's looser one for loopback. An MCP client running in a browser page on another origin is refused; MCP clients outside a browser send no `Origin` and are unaffected. The check sees HTTP requests only, so a websocket route would need its own.
- **`/mcp` is served with `--allow-remote` too.** A remote agent is the reason to serve MCP over HTTP, and ADR 12 already stops it from making Watchbook read internal addresses.

## Consequences

- Run as it is by default, the server can be used only from the same machine, and a web page in the reviewer's browser can neither read it nor post to it.
- A server started with `--allow-remote` can't be reached by name: not by a Tailscale or mDNS name, an internal DNS name, or a reverse proxy that passes its own name on. Each gets a 400 saying to use the IP address. If a project needs a name, a repeatable `--allowed-host NAME` can list it without reopening the rest of this decision.
- `--allow-remote` is for a network the user trusts. Watchbook offers nothing more on an untrusted network until sign-in is supported ([ROADMAP.md](../../ROADMAP.md), "Several users, sign-in and deployment").
- The origin check stops browsers, not programs. A program on the same machine, such as an agent with a shell, can post to the review UI as easily as it can run `watchbook accept --i-am-human`. [ADR 5](0005-agents-propose-people-accept.md)'s terminal check is a speed bump against an agent accepting by accident, not security, and the review UI has no equivalent yet. Whether it needs one is for the review queue, which adds the first actions, or for sign-in to settle.
- Forged requests are refused by header, not by token: no secret, session or per-form plumbing. A browser too old to send `Origin` or `Sec-Fetch-Site` on a cross-site post isn't protected; every current browser sends at least one.
