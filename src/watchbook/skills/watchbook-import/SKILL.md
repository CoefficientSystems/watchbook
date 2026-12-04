---
name: watchbook-import
description: Use when bringing a spreadsheet into an empty Watchbook register.
---

# Watchbook import

A placeholder: this skill isn't written yet.

It will cover:

- preparing the workbook against the checklist in `docs/importing.md`
- trying the import with `--dry-run` and explaining each refusal
- reporting ignored sheets and columns, and values flagged for fixing later

Commands: `watchbook import --dry-run`, `--sheet`, `--header-row`, `watchbook lint`.

Never run the real import or `--replace`: the seed skips a person's review, so the person runs it. Never import into a register where work has started.
