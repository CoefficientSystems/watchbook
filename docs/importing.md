---
title: Importing a spreadsheet
description: Turn an Excel workbook into a Watchbook register, step by step, and fix what stops an import.
---

# Importing a spreadsheet

> **Note:** this page is written for the Watchbook docs site, which isn't published yet. On GitHub, some formatting shows as plain text, and the links in the table below don't work.

Use this guide to turn an Excel workbook (`.xlsx`) into a Watchbook register. Pick the workflow that matches where you are:

| Where you are | Workflow |
|---------------|----------|
| You have a spreadsheet and no Watchbook project yet | [Start a register from a spreadsheet](#start-from-a-spreadsheet) |
| You have a project with a schema, and an empty register | [Import into your schema](#import-into-your-schema) |
| You imported, then found a mistake | [Fix a mistake straight after importing](#fix-a-mistake) |
| People have started proposing and reviewing | [Add data once work has started](#add-data-later) |

!!! info "Your workbook is never changed"

    `watchbook init` and `watchbook import` only read the workbook. The checklist below asks you to edit it, though, so always work on a copy.

The full rules are in [Formats](formats.md#seed-import), and every command and error code is in [The command line](cli.md).

## Start a register from a spreadsheet { #start-from-a-spreadsheet }

Watchbook drafts a schema from your workbook, then imports the workbook into it.

1.  **Prepare a copy of the workbook** with the [checklist](#prepare-the-workbook). This guide calls it `register.xlsx`.

2.  **Give every sheet an `ID` column**, including sheets such as a glossary, a lookup list or a change log. `init` turns every sheet into a table, and refuses a sheet with no `ID` column. It skips sheets named `About` or `Lists`, so [rename those first](#prepare-the-workbook).

    === "Keep every sheet (recommended)"

        Add an `ID` column to each sheet. Each sheet becomes a table in the register, and every export writes it back out, so none of your data is lost.

    === "Leave a sheet out"

        Make a second copy, `for-init.xlsx`, without that sheet, and give it to `init` in step 3. Keep importing `register.xlsx`: import ignores sheets that no table reads.

        !!! warning

            The sheet's data then lives only in your workbook. It isn't in the register, and `watchbook export` won't write it.

3.  **Create the project and draft the schema:**

    ```sh
    watchbook init my-register --from-xlsx register.xlsx
    ```

    Each sheet becomes a table, and each header in row 1 becomes a field. If the workbook can't be imported, `init` lists the problems and creates nothing. Fix them using [When an import is refused](#when-an-import-is-refused), then run it again.

4.  **Check the draft** in `my-register/schema/register.yaml`. The field types are guesses from the cells:

    - Check every `enum` and its `vocab`.
    - Replace the placeholder descriptions.
    - Check every `link` and `multilink`.

    !!! warning "Guessed links"

        A column is drafted as a link when all its values match another sheet's names. So a `Status` column holding `open` and `closed` becomes a link to a glossary that defines those words. Change it to `enum` or `text` if that isn't what you want.

5.  **Check the schema:**

    ```sh
    watchbook schema check -p my-register
    ```

6.  **Try the import** without writing anything:

    ```sh
    watchbook import register.xlsx -p my-register --dry-run
    ```

7.  **Import:**

    ```sh
    watchbook import register.xlsx -p my-register
    ```

8.  **Read the report.** It lists the records in each table, anything that wasn't imported, and any [values flagged](#values-imported-with-a-warning) for fixing later.

## Import into your schema { #import-into-your-schema }

Use this when you wrote the schema yourself, or already have one.

1.  **Prepare the workbook** with the [checklist](#prepare-the-workbook).

2.  **Check that sheets and headers match the schema:**

    - Each table is read from the sheet named after its `label`, ignoring case. If a sheet has another name, add `--sheet TABLE=SHEET`.
    - Each header must match a field: its name with spaces for underscores (`first_pypi_release` matches `First pypi release`), or one of the field's `headers`. Case doesn't matter.
    - Headers are read from row 1. If yours are lower, add `--header-row N`.

3.  **Try the import** without writing anything:

    ```sh
    watchbook import register.xlsx -p my-register --dry-run
    ```

4.  **Import:**

    ```sh
    watchbook import register.xlsx -p my-register
    ```

5.  **Read the report.** Columns, sheets and tables that didn't match are listed, not refused.

    !!! warning "Only tables are kept"

        A sheet that no table reads is ignored, so its data isn't in the register and `watchbook export` won't write it. Make sure nothing you wanted is in the report's ignored list.

## Fix a mistake straight after importing { #fix-a-mistake }

If you notice a mistake before anyone has proposed, reviewed or added a source, fix the workbook and import it again with `--replace`:

```sh
watchbook import register.xlsx -p my-register --replace
```

This replaces everything the first import wrote.

!!! note

    `--replace` is refused once anyone has started work on the register. From then on, use [Add data once work has started](#add-data-later).

## Add data once work has started { #add-data-later }

After the first proposal, the register can't be imported into again. New data comes in as proposals that a person reviews. A field marked `checkable` needs evidence: add `--evidence 'FIELD=URL QUOTE'` to `propose create`, or `--url` and `--quote` to `propose set`.

=== "A new record"

    ```sh
    watchbook propose create TABLE --set FIELD=VALUE -p my-register
    ```

=== "A changed value"

    ```sh
    watchbook propose set ID FIELD VALUE -p my-register
    ```

=== "Many at once"

    Write one proposal per line to a JSON Lines file, then:

    ```sh
    watchbook propose --jsonl proposals.jsonl -p my-register
    ```

If you add a table to the schema later, its rows come in this way too.

## Prepare the workbook

Work on a copy, and check each point:

- [ ] **Every sheet has a column headed `ID`.**
- [ ] **No sheet is named `About` or `Lists`.** `watchbook export` writes sheets with those names, so `init` skips yours and their data never reaches the register: rename them first.
- [ ] **IDs are capital letters then digits**, such as `F001`, with one prefix per sheet. No prefix starts another (`F` and `FX` clash), and no ID is used twice.
- [ ] **Headers are in row 1**, and no two in a sheet differ only in case, such as `Name` and `NAME`.
- [ ] **Numbers that are really text**, such as versions or codes, are formatted as text and typed again.
- [ ] **Formulas are pasted as values.**
- [ ] **No cell shows an Excel error**, such as `#N/A`.
- [ ] **No cells are merged** in the `ID` column or a field's column.
- [ ] **Dates have no time of day.**

??? question "Why doesn't Watchbook make up the IDs?"

    IDs must be in the workbook so that the workbook and the register agree on which row is which record. IDs made up at import time wouldn't be in your file, so the next import couldn't match its rows. `watchbook export` writes the `ID` column, so a workbook exported from the register already has them.

??? question "Why retype numbers that are formatted as text?"

    Excel stores `6.10` as the number 6.1, and changing the format doesn't change the stored value. Import refuses a number in a text field rather than store the wrong text, so type the values again once the column is formatted as text.

??? question "Can the headers be in a lower row?"

    With `watchbook import`, yes: add `--header-row N`. `watchbook init --from-xlsx` reads headers from row 1 only.

## When an import is refused

A refused import writes nothing. It lists every problem, with its sheet, row and header where it has them, so you can fix them all in one go. Problems in the workbook's contents exit with 4; a file or sheet that can't be read (`import.unreadable`, `import.sheet`) exits with 1.

| Code | What's wrong | How to fix it |
|------|--------------|---------------|
| `import.header` | A sheet's header row is empty, has no `ID` column or two of them, or has two columns for the same field | Add or rename the column, or remove the duplicate |
| `import.id` | An ID is missing, isn't text, doesn't fit the table's pattern, or is used twice | Fill in or correct the ID |
| `import.cell` | A cell would need a guess: a number in a text field, a date with a time, text in a TRUE/FALSE field, a formula, an Excel error, an empty item between commas, or a merged cell | Format the column and retype the values, paste as values, or unmerge and fill each cell |
| `import.link` | A link cell is one record's ID and another record's name | Write the ID instead |
| `import.sheet` | No sheet is named after a table, `--sheet` names a sheet that isn't there or a chart sheet, or two tables would read one sheet | Rename the sheet, or use `--sheet` |
| `import.empty` | The sheets match, but no row maps to a record | Check the header row and the headers |
| `import.unreadable` | The file isn't a readable `.xlsx` | Save it again as `.xlsx` |

`--sheet` naming a table the schema doesn't have is refused with `schema.unknown_table` (exit 1). [cli.md](cli.md#error-codes) has the full list of codes.

## Values imported with a warning

Some values break the schema but can be fixed later, such as a value outside a field's `vocab` or a missing `required` value. They are imported as they are and flagged in the report. [formats.md](formats.md#seed-import) lists them all.

!!! tip

    Fix flagged values with proposals. `watchbook lint -p my-register` lists them again at any time.

## Good to know

- **How cells are read**, such as trimming spaces, skipping empty rows and reading links by name, is set out in [formats.md](formats.md#seed-import).
- **Imported values have no evidence yet.** For each field that needs evidence (`checkable`), `watchbook get` shows "no claim yet" until a proposal with a source and a quote is accepted.
- **A workbook exported from the register is ready to import**, since `watchbook export` writes the `ID` column.
