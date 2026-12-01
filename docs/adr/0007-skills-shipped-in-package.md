# 7. Agent skills ship inside the package

- Status: Accepted
- Date: 2026-11-17

## Context

Agents need instructions to use Watchbook well: how to research a field, how to cite, when to propose and when to leave a record alone. Those instructions should match the installed version of the engine, and there is no official standard yet for distributing agent skills through PyPI.

## Decision

Watchbook ships its general-purpose skills inside the wheel, in the Agent Skills format (`skills/<id>/SKILL.md`). `watchbook init` writes them into a project's `.claude/skills/`, and with `--agents-dir` also into `.agents/skills/`, the shared folder that several other coding agents read. `watchbook skills install` refreshes them after an upgrade.

Project-specific skills live in the project's own repository.

## Consequences

- Skills are versioned with the code they describe and reviewed in the same pull requests.
- Copying files into the project keeps them visible and editable, the same convention other skill installers follow.
- After an upgrade, a project's copies go stale until someone runs `watchbook skills install`.
- Packaging the skills as a plug-in for a particular agent can come later.
