# 1. A framework-agnostic core

- Status: Accepted
- Date: 2026-11-17

## Context

Watchbook grew out of an internal prototype built as a Django app. Django gives an ORM, migrations, an admin, auth and forms for free, and a Django engine would reach a first release sooner.

But most of those strengths assume static models. Watchbook's tables are defined at runtime in YAML (see [ADR 2](0002-yaml-schema-generic-store.md)), so migrations and the generated admin would go largely unused. The main users of the engine are agents working through a CLI and an MCP server, and they are best served by something that runs anywhere after `pip install` with one config file, not by a host web project.

## Decision

Watchbook is a plain Python library in the style of FastAPI and FastMCP: pydantic models, a storage interface (see [ADR 3](0003-sqlite-sqlalchemy-store-interface.md)) and services, with the CLI, MCP server and review UI as thin layers on top. It is something you install and configure, not a framework you build inside.

## Consequences

- Watchbook can be embedded in other tools. A Django integration can be added later as a plug-in; the reverse would be much harder.
- We build our own small versions of things Django would provide: an events table for history, a review UI, and storage through SQLAlchemy.
- To keep that cost bounded, the review UI and evidence code are ported from the prototype rather than redesigned, and the first releases are single-user and local, with no auth.
