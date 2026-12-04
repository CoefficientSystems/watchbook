"""Checks on the synthetic example register in examples/frameworks/.

These guard the fixture every later test relies on: the config and schema
load through the engine's loader, IDs are unique, records match the schema, links resolve, the
rule computes the derived field, every checkable value has evidence, every
quote case gives its expected result against the recorded pages, the fixtures
are unchanged, and the XLSX is the reproducible spreadsheet form of the
records. Records are checked by the engine's record validation, against a store
seeded with them. The quote matching here is a deliberately simple stand-in, not
the engine's quote check. Schema rules themselves are tested in test_schema.py.
"""

import datetime
import hashlib
import html
import importlib.util
import json
import re
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from openpyxl import load_workbook

from watchbook.core import has_value, validate_record
from watchbook.schema import Table, load_project
from watchbook.store import Store as EngineStore
from watchbook.store.sql import SqlStore

EXAMPLE = Path(__file__).parents[1] / "examples" / "frameworks"
FIXTURES = EXAMPLE / "fixtures"
MIN_QUOTE_LENGTH = 16
TEXT_TYPES = {"text/html", "text/plain", "application/json"}
MARKUP = re.compile(r"`|\]\[|\]\(|\*\*|\w_(?=[\s.,;:]|$)")
CHARACTER_MAP = {0x201C: '"', 0x201D: '"', 0x2018: "'", 0x2019: "'", 0x2013: "-", 0x2014: "-"}


def load(path: str) -> Any:
    return yaml.safe_load((EXAMPLE / path).read_text())


def load_module(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLE / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROJECT = load_project(EXAMPLE)
SCHEMA = PROJECT.schema
TABLES: dict[str, Table] = SCHEMA.tables
RECORDS: dict[str, list[dict[str, Any]]] = {
    table: load(f"records/{table}.yaml") for table in TABLES
}
ALL_RECORDS = [record for records in RECORDS.values() for record in records]
BY_ID = {record["id"]: record for record in ALL_RECORDS}
EVIDENCE: list[dict[str, str]] = load("evidence.yaml")
QUOTE_CASES: list[dict[str, str]] = load("fixtures/quote_cases.yaml")
MANIFEST = {entry["url"]: entry for entry in json.loads((FIXTURES / "manifest.json").read_text())}
RULES = load_module("rules")


class Store:
    """The minimal read access the example rules need."""

    def get(self, rid: str) -> dict[str, Any] | None:
        """Return the record with this ID, or None if there is none."""
        return BY_ID.get(rid)


def table_of(rid: str) -> str:
    table = SCHEMA.table_for_id(rid)
    assert table, f"{rid!r} matches no table's id_pattern"
    return table


# Quote matching stand-in: extract what a reader sees, then normalise.


MD_FENCE = re.compile(r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n(?P<code>.*?)^ {0,3}\1[`~]*[ \t]*$")
MD_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(?P<code>.+?)(?<!`)\1(?!`)")
RST_LITERAL = re.compile(r"``(?P<code>.+?)``")
HTML_HIDDEN = re.compile(
    r"<!--.*?-->|<(script|style|noscript|template)\b.*?</\1\s*>", flags=re.S | re.I
)


def outside_code(code: re.Pattern[str], text: str, transform: Callable[[str], str]) -> str:
    """Apply transform outside code; keep each match's ``code`` group as written."""
    out, last = [], 0
    for match in code.finditer(text):
        out += [transform(text[last : match.start()]), match["code"]]
        last = match.end()
    return "".join([*out, transform(text[last:])])


def markdown_inline(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)  # inline HTML
    text = text.replace("**", "")
    # __strong__ only where the underscores are not inside a word, as in CommonMark
    return re.sub(r"(?<![\w\\])__(?=\S)(.+?)(?<=\S)__(?!\w)", r"\1", text)


def markdown_blocks(text: str) -> str:
    text = re.sub(r"(?m)^\s*\[[^\]]+\]:\s*\S+.*$", " ", text)  # reference definitions
    text = re.sub(r"(?m)^\s{0,3}(#+|[*+-])\s+", "", text)  # headings and bullets
    # Links before code spans, since link text may hold a code span: [`httpx`][httpx]
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)  # inline links and images
    text = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", text)  # reference links
    return outside_code(MD_CODE_SPAN, text, markdown_inline)


def strip_markdown(text: str) -> str:
    return outside_code(MD_FENCE, text, markdown_blocks)


def rst_inline(text: str) -> str:
    text = re.sub(r"`([^`<]+?)\s*<[^>]+>`__?", r"\1", text)  # `text <url>`_
    text = re.sub(r"`([^`]+)`__?", r"\1", text)  # `text`_
    # name_ references: a name that starts and ends with a letter or digit
    text = re.sub(r"(?<![\w-])([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)__?(?!\w)", r"\1", text)
    return text.replace("**", "")


def strip_rst(text: str) -> str:
    text = re.sub(r"(?m)^[=\-~^\"'`#*+]{3,}\s*$", " ", text)  # section underlines
    return outside_code(RST_LITERAL, text, rst_inline)


def strip_html(text: str) -> str:
    # One left-to-right pass, so a comment marker inside a script (or the reverse)
    # is treated as a browser would.
    text = HTML_HIDDEN.sub(" ", text)
    return html.unescape(re.sub(r"<[^>]+>", " ", text))


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.translate(CHARACTER_MAP)).strip()


def page_text(url: str) -> str:
    entry = MANIFEST[url]
    text = (FIXTURES / entry["file"]).read_text(encoding="utf-8")
    if entry["content_type"] == "text/html":
        text = strip_html(text)
    elif url.endswith(".md"):
        text = strip_markdown(text)
    elif url.endswith(".rst"):
        text = strip_rst(text)
    return normalise(text)


def is_fetchable(url: str) -> bool:
    entry = MANIFEST[url]
    size = (FIXTURES / entry["file"]).stat().st_size
    return (
        entry["status"] == 200
        and entry["content_type"] in TEXT_TYPES
        and size <= PROJECT.config.evidence.max_bytes
    )


# Config and schema


def test_example_loads_through_the_loader() -> None:
    assert PROJECT.config.watchbook == 1
    assert PROJECT.schema_files == (EXAMPLE / "schema" / "register.yaml",)
    assert list(TABLES) == ["licences", "frameworks", "releases"]


def test_rules_stand_in_is_still_needed() -> None:
    import watchbook

    assert not hasattr(watchbook, "rule"), (
        "watchbook.rule now exists: replace the RULES stand-in in examples/frameworks/rules.py "
        "with the engine's rule lookup, and update build_xlsx.py and these tests to match"
    )


def test_every_derived_field_has_a_rule() -> None:
    for table, spec in TABLES.items():
        for name, field in spec.fields.items():
            if field.derived:
                assert f"{table}.{name}" in RULES.RULES, f"no rule for {table}.{name}"


# Records


def test_ids_are_unique_across_the_register() -> None:
    duplicates = [rid for rid, n in Counter(r["id"] for r in ALL_RECORDS).items() if n > 1]
    assert not duplicates, f"duplicate IDs: {duplicates}"


def test_about_twenty_records() -> None:
    assert 18 <= len(ALL_RECORDS) <= 25


def stored(record: dict[str, Any]) -> dict[str, Any]:
    """A record's data as the store keeps it: no ID, and dates as YYYY-MM-DD text."""
    return {
        name: value.isoformat() if isinstance(value, datetime.date) else value
        for name, value in record.items()
        if name != "id"
    }


@pytest.fixture(scope="module")
def seeded() -> Iterator[EngineStore]:
    store = SqlStore("sqlite://")
    seed = [(table, r["id"], stored(r)) for table, records in RECORDS.items() for r in records]
    store.seed_records(seed, actor="test")
    yield store
    store.close()


@pytest.mark.parametrize("table", TABLES)
def test_records_pass_validation(table: str, seeded: EngineStore) -> None:
    for record in RECORDS[table]:
        violations = validate_record(SCHEMA, table, record["id"], stored(record), seeded)
        assert not violations, [str(v) for v in violations]


def test_back_links_are_derivable() -> None:
    built_on_by = {
        target: [f["id"] for f in RECORDS["frameworks"] if target in f.get("built_on", [])]
        for target in BY_ID
    }
    assert built_on_by["F004"] == ["F003"]


def test_derived_licence_class() -> None:
    rule = RULES.RULES["frameworks.licence_class"]
    expected = {f"F00{n}": "permissive" for n in range(1, 9)}
    assert {f["id"]: rule(f, Store()) for f in RECORDS["frameworks"]} == expected
    assert rule({"licence": "L004"}, Store()) == "copyleft or other"
    assert rule({}, Store()) is None
    assert rule({"licence": "L999"}, Store()) is None  # dangling link


# Evidence and quote cases


def test_every_checkable_value_has_evidence() -> None:
    cited = Counter((item["record"], item["field"]) for item in EVIDENCE)
    assert all(n == 1 for n in cited.values()), "a value is cited more than once"
    for table, spec in TABLES.items():
        for record in RECORDS[table]:
            for name, field in spec.fields.items():
                if field.checkable and has_value(record.get(name)):
                    assert (record["id"], name) in cited, f"no evidence for {record['id']}.{name}"


def test_evidence_points_at_checkable_fields() -> None:
    for item in EVIDENCE:
        assert item["record"] in BY_ID, f"evidence for unknown record {item['record']}"
        field = TABLES[table_of(item["record"])].fields[item["field"]]
        where = f"{item['record']}.{item['field']}"
        assert field.checkable, f"{where} has evidence but is not checkable"


def test_quotes_are_long_enough() -> None:
    for item in [*EVIDENCE, *QUOTE_CASES]:
        assert len(normalise(item["quote"])) >= MIN_QUOTE_LENGTH, item["quote"]


def test_quotes_carry_no_markup() -> None:
    verified = [c for c in QUOTE_CASES if c["expect"] == "verified"]
    for item in [*EVIDENCE, *verified]:
        assert not MARKUP.search(item["quote"]), f"markup in quote: {item['quote']!r}"


@pytest.mark.parametrize("item", EVIDENCE, ids=lambda i: f"{i['record']}.{i['field']}")
def test_evidence_quote_is_in_recorded_page(item: dict[str, str]) -> None:
    assert is_fetchable(item["url"]), f"{item['url']} is not a usable source"
    found = normalise(item["quote"]) in page_text(item["url"])
    assert found, f"quote not on the recorded page: {item['quote']!r}"


def evidence_date(item: dict[str, str]) -> datetime.date:
    if item["url"].startswith("https://pypi.org/pypi/"):
        return datetime.datetime.fromisoformat(item["quote"]).date()
    if item["url"].startswith("https://docs.djangoproject.com/"):
        match = re.match(r"[A-Z][a-z]+ \d{1,2}, \d{4}", item["quote"])
        assert match, f"no date at the start of {item['quote']!r}"
        return datetime.datetime.strptime(match[0], "%B %d, %Y").date()
    raise AssertionError(f"no date check for {item['url']}")


def test_dates_agree_with_their_evidence() -> None:
    for item in EVIDENCE:
        field = TABLES[table_of(item["record"])].fields[item["field"]]
        if field.type == "date":
            value = BY_ID[item["record"]][item["field"]]
            cited = evidence_date(item)
            where = f"{item['record']}.{item['field']}"
            assert cited == value, f"{where} is {value} but its evidence says {cited}"


@pytest.mark.parametrize("case", QUOTE_CASES, ids=lambda c: f"{c['expect']}:{c['url']}")
def test_quote_case_gives_expected_result(case: dict[str, str]) -> None:
    assert case["url"] in MANIFEST, "quote case page not recorded"
    if case["expect"] == "fetch_failed":
        assert not is_fetchable(case["url"]), "expected fetch_failed, but the page is usable"
        return
    assert is_fetchable(case["url"]), f"expected {case['expect']}, but the page is unusable"
    found = normalise(case["quote"]) in page_text(case["url"])
    match case["expect"]:
        case "verified":
            assert found, "expected verified, but the quote is not on the page"
        case "not_found":
            assert not found, "expected not_found, but the quote is on the page"
        case other:
            raise AssertionError(f"unknown expect {other!r}")


@pytest.mark.parametrize(
    ("strip", "source", "seen"),
    [
        (strip_markdown, "Call `__init__` once", "Call __init__ once"),
        (strip_markdown, "a **bold** and __strong__ word", "a bold and strong word"),
        (strip_markdown, "keep snake__case intact", "keep snake__case intact"),
        (strip_markdown, "see [the docs](https://example.org) now", "see the docs now"),
        (strip_markdown, "Use ``a`b`` here", "Use a`b here"),
        (
            strip_markdown,
            "Run:\n\n```shell\n$ pip install x\n```\n\nThen [x][x].",
            "Run: $ pip install x Then x.",
        ),
        (strip_rst, "Call ``__init__`` once", "Call __init__ once"),
        (strip_rst, "see Django_ and `the docs <https://example.org>`_", "see Django and the docs"),
        (strip_rst, "keep __init__ intact", "keep __init__ intact"),
        (strip_html, "<p>shown</p><!-- hidden note -->", "shown"),
        (strip_html, "a<SCRIPT>x()</SCRIPT>b<noscript>no js</noscript>c", "a b c"),
        (strip_html, "<template>later</template>Tom &amp; Jerry", "Tom & Jerry"),
        (strip_html, "<script>s = '<!--'</script>shown<!-- x -->", "shown"),
        (strip_html, "<!-- <script> -->shown<script>x()</script>", "shown"),
    ],
)
def test_page_text_stand_in(strip: Callable[[str], str], source: str, seen: str) -> None:
    assert normalise(strip(source)) == seen


# Recorded pages


def test_manifest_covers_exactly_the_cited_urls() -> None:
    cited = {item["url"] for item in [*EVIDENCE, *QUOTE_CASES]}
    missing, extra = cited - set(MANIFEST), set(MANIFEST) - cited
    assert not missing and not extra, f"not recorded: {missing}; recorded but unused: {extra}"


def test_fixture_pages_are_unchanged() -> None:
    for entry in MANIFEST.values():
        body = (FIXTURES / entry["file"]).read_bytes()
        assert hashlib.sha256(body).hexdigest() == entry["sha256"], entry["file"]


def test_no_unlisted_fixture_pages() -> None:
    listed = {Path(entry["file"]).name for entry in MANIFEST.values()}
    on_disk = {page.name for page in (FIXTURES / "pages").iterdir()}
    assert on_disk == listed, f"unlisted: {on_disk - listed}; missing: {listed - on_disk}"


# Spreadsheet


def link_label(rid: str) -> str:
    spec = TABLES[table_of(rid)]
    name_field = spec.name_field
    if spec.fields[name_field].unique:
        return str(BY_ID[rid][name_field])
    return rid


def expected_cell(table: str, record: dict[str, Any], name: str) -> Any:
    field = TABLES[table].fields[name]
    if field.derived:
        return RULES.RULES[f"{table}.{name}"](record, Store())
    value = record.get(name)
    if value is None:
        return None
    if field.type == "link":
        return link_label(value)
    if field.type == "multilink":
        return ", ".join(link_label(v) for v in value)
    if field.type == "multienum":
        return ", ".join(value)
    return value


def test_xlsx_matches_records() -> None:
    workbook = load_workbook(EXAMPLE / "frameworks.xlsx")
    order = ["frameworks", "licences", "releases"]
    assert workbook.sheetnames == [TABLES[t].label for t in order]
    for table, spec in TABLES.items():
        rows = list(workbook[spec.label].iter_rows(values_only=True))
        fields = spec.fields
        headers = [spec.export_header(name) for name in fields]
        assert list(rows[0]) == ["ID", *headers], f"{table} headers"
        assert len(rows) == len(RECORDS[table]) + 1, f"{table} row count"
        for record, row in zip(RECORDS[table], rows[1:], strict=True):
            assert row[0] == record["id"], (
                f"XLSX row {row[0]!r} is out of order; expected {record['id']}"
            )
            for name, value in zip(fields, row[1:], strict=True):
                if isinstance(value, datetime.datetime):
                    value = value.date()
                expected = expected_cell(table, record, name)
                where = f"{record['id']}.{name}"
                assert value == expected, f"XLSX {where} is {value!r}, expected {expected!r}"


def xlsx_parts(path: Path) -> dict[str, bytes]:
    """The workbook's unzipped parts; compressed bytes vary between zlib builds."""
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.parametrize(
    ("name", "builder"), [("frameworks", "build"), ("template", "build_template")]
)
def test_xlsx_is_reproducible(tmp_path: Path, name: str, builder: str) -> None:
    target = tmp_path / f"{name}.xlsx"
    getattr(load_module("build_xlsx"), builder)(target)
    built, committed = xlsx_parts(target), xlsx_parts(EXAMPLE / f"{name}.xlsx")
    stale = sorted(
        part for part in built.keys() | committed.keys() if built.get(part) != committed.get(part)
    )
    assert not stale, f"{name}.xlsx is out of date ({stale}): run examples/frameworks/build_xlsx.py"
