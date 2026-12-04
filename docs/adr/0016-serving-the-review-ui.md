# 16. Serving the review UI locally

- Status: Proposed
- Date: 2026-12-04
- Adds to: [ADR 1](0001-framework-agnostic-core.md), whose first releases are single-user and local, with no sign-in

## Context

`watchbook serve` runs the review UI and the MCP server in one process, so a person reviews in a browser while an agent proposes over HTTP. [ADR 1](0001-framework-agnostic-core.md) keeps the first releases single-user and local, with no sign-in. But "local" isn't a security property on its own: a server on 127.0.0.1 can still be reached three ways that a reviewer wouldn't expect.

- **Another machine**, if the server listens on an address other than loopback. With no sign-in, anyone who can reach it can read the register, propose, and, once the review queue lands, accept and reject.
- **DNS rebinding.** A web page the reviewer visits can point its own host name at 127.0.0.1 and then read the server's pages as if they were its own. The browser sends that name in the `Host` header.
- **Forged requests.** A web page the reviewer visits can post a form to `http://127.0.0.1:8000/`. The browser sends it with the right `Host` header, so a Host check doesn't stop it, and the review UI's actions will be posts.

The MCP server has its own Host and Origin checks (FastMCP's), which apply only to `/mcp`. And through `/mcp` an agent can make Watchbook fetch the pages it cites, which [ADR 12](0012-fetcher-network-policy.md) already constrains.

## Decision

- **Loopback by default.** `serve` listens on 127.0.0.1. A `--host` that isn't loopback (an address in 127.0.0.0/8 or ::1, or `localhost` when every address it resolves to is loopback) is refused with `serve.not_loopback`, unless `--allow-remote` is given.
- **`--allow-remote` warns on every start.** It prints to stderr that there is no sign-in and lists what anyone who can reach the address can do: read the register, propose changes, accept or reject proposals in the review UI, and make Watchbook fetch the pages it cites. The warning is written for what the review UI will do, so it doesn't change when accept lands.
- **The Host header must be a loopback name** (`localhost`, `127.0.0.1`, `[::1]`, or the address served) when listening on loopback, or the request is refused with 400. This stops DNS rebinding. With `--allow-remote` the check is off: a server reached over a network can't know every name it is reached by, and on such a network anyone can reach it directly anyway.
- **A state-changing request from another site is refused** with 403. Any method but GET, HEAD and OPTIONS is refused when its `Origin` header names another site, or, without an `Origin`, when `Sec-Fetch-Site` says it came from another site. A request with neither header didn't come from a browser page and goes through. The check stays on with `--allow-remote`. It lives in the app every page is built on, so a new action is covered without anyone remembering to add it. `/mcp` keeps FastMCP's own checks instead, which know about browser-based MCP clients.
- **`/mcp` is served with `--allow-remote` too.** A remote agent is the reason to serve MCP over HTTP, and ADR 12 already stops it from making Watchbook read internal addresses.

## Consequences

- Run as it is by default, the server can be used only from the same machine, and a web page in the reviewer's browser can neither read it nor post to it.
- `--allow-remote` is for a network the user trusts. Watchbook offers nothing more on an untrusted network until sign-in is supported ([ROADMAP.md](../../ROADMAP.md), "Several users, sign-in and deployment").
- The origin check stops browsers, not programs. A program on the same machine, such as an agent with a shell, can post to the review UI as easily as it can run `watchbook accept --i-am-human`. [ADR 5](0005-agents-propose-people-accept.md)'s terminal check is a speed bump against an agent accepting by accident, not security, and the review UI has no equivalent yet. Whether it needs one is for the review queue, which adds the first actions, or for sign-in to settle.
- Forged requests are refused by header, not by token: no secret, session or per-form plumbing. A browser too old to send `Origin` or `Sec-Fetch-Site` on a cross-site post isn't protected; every current browser sends at least one.
