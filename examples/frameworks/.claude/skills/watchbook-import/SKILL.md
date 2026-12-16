---
name: watchbook-import
description: Use when bringing an Excel workbook (.xlsx) into an empty Watchbook register, or when an import is refused. Prepares the workbook, checks it with a dry run, and gives the person the command to import it.
---

# Watchbook import

The first import of a workbook seeds an empty register: it writes records directly, the one write in Watchbook that no person reviews. So your job is to get the workbook right, prove it with a dry run, and hand the import to the person once they have seen the result and said yes.

## Before you start

- **No project yet?** Use the `watchbook-schema` skill first, then come back here. If it drafts the schema from this workbook (`watchbook init DIR --from-xlsx FILE`), `init` refuses a workbook that import would refuse, so prepare the copy with the checklist below before it does.
- **The register already has records?** Don't import. The dry run refuses it too. New data comes in as proposals: use `watchbook-research`.
- **Work on a copy** of the workbook. Watchbook only reads it, but preparing it means editing. Never edit the person's original; tell them what you changed.

## Steps

1. **Prepare the copy** against the checklist below.
2. **Dry run**, which writes nothing:

   ```sh
   watchbook import FILE -p DIR --dry-run --json
   ```

   Add `--sheet TABLE=SHEET` for a sheet not named after its table's label, and `--header-row N` when the headers aren't in row 1.
3. **If it's refused**, `errors` lists every problem, each with its `code`, `message`, `line` (the row) and `path` (`Sheet.Header`, or the sheet). Fix them using the table below, then dry-run again, until `ok` is true.
   - Fix without asking only what has one possible answer, such as an ID in the wrong case (`f003` to `F003`). Tell the person what you fixed.
   - Ask the person about anything else: which value a number was meant to be, what a broken formula should say, how to number rows with no ID. Don't guess.
   - To see the rest of the report while you wait for answers, you may dry-run a second, scratch copy with placeholder values. Never hand that copy over for import.
4. **Report to the person**, from `data`:
   - `records`: how many records each table will get.
   - `unmapped_sheets`, `missing_tables` and `skipped_columns`: what won't be imported. Their data won't be in the register, and `watchbook export` won't write it. Ask whether anything there was wanted. A column skipped with the reason `derived` is one the schema works out itself, so it is never stored; it isn't computed until derived rules are supported.
   - `lint`: values that break the schema but will be imported and flagged, to fix later with proposals.
5. **Hand over the import.** Ask the person whether to go ahead. On a clear yes, give them this command to run in their own terminal:

   ```sh
   watchbook import FILE -p DIR
   ```

   Don't run it yourself: history records the person as the seed's author, so they make the write.

6. **Afterwards**, flagged values are fixed with proposals: use `watchbook-research`. `watchbook lint -p DIR` lists them at any time.

## Checklist

- Every sheet that holds records has a column headed `ID`. Watchbook never makes IDs up; ask the person how to number rows that have none.
- IDs are capital letters then digits, such as `F001`, with one prefix per sheet. No prefix starts another (`F` and `FX` clash), and no ID is used twice in the workbook.
- No sheet holding data is named `About` or `Lists`: `watchbook export` writes sheets with those names, so `init` skips them. Rename them.
- Headers are in one row, and no two in a sheet differ only in case (`Name` and `NAME`).
- Numbers that are really text, such as versions or codes, are text: Excel stores `6.10` as 6.1, so ask what was meant rather than guess. In a script, write the value as a string and set the cell's format to text (`@` in openpyxl).
- Formulas are replaced by their values, when the value is what was meant; otherwise ask. No cell holds an Excel error such as `#N/A`.
- No cells are merged in the `ID` column or a field's column.
- Dates have no time of day.

## Refusals

| Code | Exit | Usually means | Fix |
|------|------|---------------|-----|
| `import.header` | 4 | A header row is empty, has no `ID` column or two, or two columns name one field | Add or rename the column, or remove the duplicate |
| `import.id` | 4 | An ID is missing, isn't text, doesn't fit the table's pattern, or is used twice | Fill in or correct the ID |
| `import.cell` | 4 | A cell needs a guess: a number in a text field, a date with a time, text in a TRUE/FALSE field, a formula, an Excel error, an empty item between commas, a merged cell | Format and retype, paste as values, or unmerge and fill each cell |
| `import.link` | 4 | A link cell is one record's ID and another record's name | Write the ID |
| `import.empty` | 4 | The sheets match, but no row maps to a record | Check the header row and the headers |
| `import.sheet` | 1 | No sheet is named after a table, `--sheet` names a missing or chart sheet, or two tables would read one sheet | Rename the sheet, or use `--sheet` |
| `import.unreadable` | 1 | The file isn't a readable `.xlsx` | Ask for the file to be saved again as `.xlsx` |
| `schema.unknown_table` | 1 | `--sheet` names a table the schema doesn't have | Use a table from `watchbook schema check` |

A register that already has records is refused with `store.not_empty`; see "Before you start".

## Fixing a seed

While nobody has proposed, reviewed or added a source, a wrong seed can be replaced: fix the workbook, dry-run it, show the person the report, and on a clear yes give them `watchbook import FILE -p DIR --replace` to run themselves: it deletes the seed and leaves no trace in history. Once anyone has started work, `--replace` is refused and new data comes in as proposals: use `watchbook-research`.

## Never

- Run `watchbook import` without `--dry-run`, or with `--replace`: hand those to the person.
- Give the person an import command before their clear yes to the dry-run report you showed them.
- Import a scratch copy that holds placeholder values.
- Edit the person's original workbook.
