# Security policy

## Reporting a vulnerability

Please don't open a public issue for a security problem.

- Use GitHub's private vulnerability reporting: the "Report a vulnerability" button on the repository's Security tab.
- Or email security@coefficient.ai.

Tell us what you found, how to reproduce it and what you think the impact is.

## Supported versions

Watchbook is pre-release. Only the latest version receives fixes.

## Scope notes

The planned review UI (`watchbook serve`, not built yet) is designed for a single user on their own machine. It will listen on loopback only and have no authentication. Exposing it on a network will be unsupported.
