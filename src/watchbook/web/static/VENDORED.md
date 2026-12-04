# Vendored files

Files in this folder that come from other projects, copied unchanged. A test checks each file against the SHA-256 below, so replace a file only with a new upstream copy and update its row in the same change.

| File | Project | Version | Licence | Source | SHA-256 |
|------|---------|---------|---------|--------|---------|
| `htmx.min.js` | [htmx](https://htmx.org/) | 2.0.11 | 0BSD | `package/dist/htmx.min.js` in https://registry.npmjs.org/htmx.org/-/htmx.org-2.0.11.tgz | `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717` |

The review UI loads htmx from here, never from a CDN, so it works offline and makes no request outside the server.
