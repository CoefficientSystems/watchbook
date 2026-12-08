---
name: watchbook-schema
description: Use when designing a Watchbook register's tables and fields, from a person's description or from a spreadsheet, or when changing them. Interviews the person, drafts or edits the schema, and checks it.
---

# Watchbook schema

A register's schema says what it holds: its tables, each table's fields, and the rules every value must meet. It lives in the project's `schema/` folder as YAML. The person decides what the register is for; your job is to ask the right questions, write the schema, and check it.

## Interview

Ask, in plain words, and write down the answers:

1. **What does each record describe?** Each kind of thing becomes a table, such as frameworks, licences or releases.
2. **What names a record?** That field is the table's `name_field`, usually `required` and `unique`.
3. **What facts matter about each?** Each becomes a field. For each, ask:
   - What kind of value is it? One line of text, a paragraph, yes or no, a date, a web address, one choice from a fixed list, several choices, or a pointer to records in another table.
   - Must every record have it (`required`)? Must no two records share it (`unique`)? For a list (`multienum`, `multilink`), `required` means at least one value.
   - Does it need evidence (`checkable`)? A fact taken from a public source should be: every change to it then needs a URL and a quote copied word for word from that page. Leave it off for values that change constantly or are the team's own judgement. If other fields are public facts too, such as a date or a place, ask whether they need evidence as well.
4. **How do the tables relate?** A field that points to another table's records is a `link` (one) or `multilink` (several).
5. **Is there text to warn about?** Optional: `lint.banned` patterns, such as banned words, warn without blocking.

Summarise the design back to the person as a short list: each table, and each field with its type and whether it's required, unique and checkable. Get a yes before writing it.

## Writing the schema

```yaml
watchbook_schema: 1
tables:
  frameworks:                     # lower_snake_case
    label: Frameworks             # also the spreadsheet sheet name
    description: Python web frameworks we track.
    id_pattern: "F{n:03}"         # F001, F002, ...
    name_field: name
    fields:
      name: {type: text, required: true, unique: true, description: The framework's name.}
      licence: {type: link, to: licences, checkable: true, description: Its licence.}
      status: {type: enum, vocab: [active, archived], description: Whether it's maintained.}
  licences:
    label: Licences
    description: The licences those frameworks use.
    id_pattern: "L{n:03}"
    name_field: name
    fields:
      name: {type: text, required: true, unique: true, description: The licence's full name.}
```

- **Types:** `text`, `longtext`, `bool`, `date` (`YYYY-MM-DD`), `url` (`https://` only), `enum` and `multienum` (with `vocab`), `link` and `multilink` (with `to`). `text` and `longtext` may have `max_len`.
- **Every table** needs `label`, `description`, `id_pattern`, `name_field` and `fields`; **every field** needs `type` and `description`. Descriptions are shown to agents, so write them for an agent.
- **Names:** table and field names are lower_snake_case: a lowercase letter, then lowercase letters, digits and underscores.
- **Labels:** at most 31 characters, none of `[ ] : * ? / \`, not starting or ending with `'`, no two alike ignoring case, and never `About` or `Lists`.
- **ID patterns:** capital letters, then `{n:0W}`. No table's prefix may start another's (`F` and `FR` clash).
- `unique` isn't allowed on `bool`, `multienum` or `multilink`. `vocab` values must be distinct, and a `multienum` value can't contain a comma.
- `headers` lists other spreadsheet column names a field accepts, such as `headers: ["Stars"]`. None may be empty, start or end with a space, or be `ID`, and no two fields in a table may accept the same header, ignoring case.
- `lint.banned` entries each need a `pattern` (a Python regular expression, not empty) and a `message`, such as `{pattern: '\bsynergy\b', message: Say what it does instead.}`.
- Don't add `derived` fields: nothing computes derived values until derived rules are supported. A schema may already have some; leave them as they are.
- Quote a number meant as text, such as `"6.10"`: a number where text is expected is an error. Unquoted dates and words such as `yes` are already text.

## Steps

**A new register, from a description**

1. Interview the person.
2. If there's no project yet: `watchbook init DIR --name NAME`. It writes a placeholder schema in `DIR/schema/register.yaml`; replace it.
3. Write the schema, then check it: `watchbook schema check -p DIR --json`. Each problem has a `code`, `message`, `file`, `line` and `path` (where in the file, such as `tables.things.name_field`); fix them all and check again until `ok` is true.
4. Read each table back to the person with `watchbook schema show TABLE -p DIR`.

**A new register, from a spreadsheet**

1. Prepare a copy of the workbook with the `watchbook-import` checklist: `init` refuses a workbook that import would refuse.
2. `watchbook init DIR --from-xlsx FILE` drafts one table per sheet and one field per header in row 1, with types guessed from the cells.
3. Check the draft with the person, using the interview questions:
   - Every `link` and `multilink`: a column is drafted as a link when all its values match another sheet's names, so a `Status` column holding `open` and `closed` can become a link to a glossary. Change it if that's wrong.
   - Every `enum` and its `vocab`.
   - `required` and `unique`, which are guessed from the rows that happen to be there.
   - Which fields are `checkable`: the draft marks none.
   - The placeholder descriptions: replace them all.
4. `watchbook schema check -p DIR --json` until `ok` is true, then use `watchbook-import` to bring the data in.

**Changing the schema of a register that has records**

Records keep their stored values when the schema changes, and are checked against the new schema.

- **Safe:** adding a table, adding an optional field, adding a `vocab` value or a `headers` name, editing a description.
- **Safe for records, but changes spreadsheets:** editing a table's `label`. It's also the sheet name, so a workbook using the old name no longer matches on import (unless `--sheet` names it), and exports use the new name.
- **Flags existing records** (they stay, but `watchbook lint` reports them): a new `required` field, removing a `vocab` value, adding `unique` where values repeat, a shorter `max_len`, a different type.
- **Don't, once records exist:** rename or remove a field (its stored values are stranded, flagged `record.unknown_field`), rename or remove a table (its records drop out of searches, lint and export), or change an `id_pattern` (every ID and every link to it breaks). Watchbook has no way to migrate these yet. Add a new field or table instead, and fill it with proposals; the old one stays beside it, since removing it later would strand its values too.

A request to rename is often about what people see. Fields have no separate display name, so add the new name to the field's `headers` (spreadsheet column names it accepts) and reword its description: that's safe.

For any change you make: run `watchbook lint -p DIR --json` before and after, show the person what would become flagged, and keep the change only on a clear yes. Fix flagged values with proposals, using `watchbook-research`.

## Never

- Change records. The schema skill edits only the files in `schema/` and, with `init`, creates the project.
- Keep a schema change the person hasn't agreed to.
- Rename or remove a table or field, or change an `id_pattern`, on a register that has records.
