"""Pydantic models for the project config (``watchbook.yaml``) and schema format v1.

The format is a public contract from v0.1, specified in docs/formats.md (see
also ADR 0002), so the models are strict: unknown keys are errors, YAML values
are never coerced, and anything not yet needed stays out. Checks that span
fields, tables or files raise errors located at the exact key, so the loader can
report the file and line.

Each model's checks run only once the parts inside it are valid (pydantic runs
an "after" validator only then), so problems are reported a layer at a time:
every problem in the first layer that fails, never a cascade from a broken part.
"""

import ipaddress
import re
from collections.abc import Iterable
from difflib import get_close_matches
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    PrivateAttr,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError

from watchbook.schema.codes import ErrorCode
from watchbook.schema.project_code import is_reference

FieldType = Literal[
    "text",
    "longtext",
    "bool",
    "date",
    "url",
    "enum",
    "multienum",
    "link",
    "multilink",
]

NAME = re.compile(r"[a-z][a-z0-9_]*")
# A name in export.exporters: easy to type after --exporter (ADR 14).
EXPORTER_NAME = re.compile(r"[a-z][a-z0-9_-]*")
# The built-in exporter, the XLSX workbook; no other exporter may take its name.
BUILT_IN_EXPORTER = "xlsx"
ID_PATTERN = re.compile(r"(?P<prefix>[A-Z]+)\{n:0(?P<width>[1-9][0-9]*)\}")
DIGITS = re.compile(r"[0-9]+")
# Excel's limits on sheet names, since a table's label names its sheet.
SHEET_NAME_MAX = 31
SHEET_NAME_FORBIDDEN = set("[]:*?/\\")
# The ID column's header in spreadsheets, so no field may claim it.
ID_HEADER = "ID"
# Sheets the XLSX export writes besides the tables' (docs/formats.md, Spreadsheets):
# the cover sheet and the hidden sheet the dropdowns read their values from. No
# table may be labelled with one, ignoring case. Import doesn't list them as
# unmapped in a workbook the export wrote, which it marks with WORKBOOK_CREATOR.
COVER_SHEET = "About"
LISTS_SHEET = "Lists"
RESERVED_SHEETS = frozenset(name.casefold() for name in (COVER_SHEET, LISTS_SHEET))
WORKBOOK_CREATOR = "Watchbook"

Loc = tuple[str | int, ...]
# One problem a model check found: (location, error code, message). The loader turns
# each into a located Problem; codes come from the closed set in codes.py.
_Issue = tuple[Loc, ErrorCode, str]


def _raise_if_any(title: str, problems: Iterable[_Issue]) -> None:
    """Raise one ValidationError holding every issue, if there are any."""
    errors = [
        InitErrorDetails(
            # Passed as context so braces in the message are never read as placeholders.
            type=PydanticCustomError(code, "{message}", {"message": message}),
            loc=loc,
            input=None,
        )
        for loc, code, message in problems
    ]
    if errors:
        raise ValidationError.from_exception_data(title, errors)


def did_you_mean(word: object, options: Iterable[str]) -> str:
    """``"; did you mean 'x'?"`` for the option closest to ``word``, or ``""`` if none is close."""
    if not isinstance(word, str):
        return ""
    matches = get_close_matches(word, list(options), n=1, cutoff=0.6)
    return f"; did you mean {matches[0]!r}?" if matches else ""


def _not_blank(value: str) -> str:
    if value and not value.strip():
        raise PydanticCustomError("schema.empty", "must not be only spaces")
    return value


# The control characters XML 1.0 can't hold, so neither can a spreadsheet cell or
# a web page: everything below a space except tab, line feed and carriage return.
CONTROL_CHARACTER = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _no_control_character(value: str) -> str:
    if found := CONTROL_CHARACTER.search(value):
        raise PydanticCustomError(
            "schema.invalid",
            "holds the control character {char}, which spreadsheets and web pages can't show",
            {"char": repr(found.group())},
        )
    return value


# Text a person or agent reads, or a setting that needs a value: not empty, not
# only spaces, and no control characters. StringConstraints, not Field(min_length=1):
# a FieldInfo inside Annotated is shared by every field using the alias, and
# pydantic before 2.12 copies one field's default (store's) onto it, making the
# others optional.
Text = Annotated[
    str,
    StringConstraints(min_length=1),
    AfterValidator(_not_blank),
    AfterValidator(_no_control_character),
]
# A vocab value or header alias: shown in spreadsheets, so no control characters.
# Being empty or padded is checked where the value is used.
Shown = Annotated[str, AfterValidator(_no_control_character)]


def _exactly_one(value: object) -> object:
    # Literal[1] compares with ==, and in Python True == 1 and 1.0 == 1.
    if isinstance(value, bool | float):
        raise PydanticCustomError("schema.not_allowed", "must be 1")
    return value


# A format version. Only the whole number 1 exists so far.
Version = Annotated[Literal[1], BeforeValidator(_exactly_one)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


# Project config: watchbook.yaml


# A host name, a .domain (which also allows its subdomains), or an IP address
# or network, for evidence.allow_hosts (ADR 12).
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_NAME = re.compile(rf"\.?{_HOST_LABEL}(?:\.{_HOST_LABEL})*", re.IGNORECASE)


def _allowed_host(value: str) -> str:
    try:
        return str(ipaddress.ip_network(value, strict=False))
    except ValueError:
        pass
    if len(value) > 254 or not _HOST_NAME.fullmatch(value):
        raise PydanticCustomError(
            "schema.invalid",
            "{value} isn't a host name, a .domain, an IP address or a network such as "
            "10.0.0.0/8 (no scheme, port or path)",
            {"value": repr(value)},
        )
    return value.lower()


AllowedHost = Annotated[str, AfterValidator(_allowed_host)]


class EvidenceConfig(_Strict):
    timeout_seconds: PositiveFloat = Field(
        default=20, description="The longest one page may take to fetch, start to finish."
    )
    max_bytes: PositiveInt = 5_000_000
    batch_seconds: PositiveFloat = Field(
        default=60,
        description="The longest one propose or recheck call spends fetching pages; pages not "
        "fetched by then are left pending.",
    )
    allow_hosts: list[AllowedHost] = Field(
        default_factory=list[AllowedHost],
        description="Internal hosts, domains (.example.org) or networks (10.0.0.0/8) the quote "
        "check may fetch.",
    )


class ReviewConfig(_Strict):
    reviewer: Text | None = Field(default=None, description="Default: the OS user name.")
    spot_check_rate: float = Field(default=0.1, ge=0, le=1)


class ExportConfig(_Strict):
    default: Text = Field(
        default=BUILT_IN_EXPORTER, description="xlsx or the name of a registered exporter."
    )
    exporters: dict[str, Text] = Field(
        default_factory=dict[str, Text],
        description="Exporters by name, each 'module' or 'module:attribute'; the module may "
        "be a file in the project folder.",
    )
    snapshot_after_export: bool = True

    @model_validator(mode="after")
    def _check_exporters(self) -> Self:
        # Syntax only: whether a reference imports is found when exporting, so
        # loading the config never runs project code (ADR 14).
        problems: list[_Issue] = []
        for name, reference in self.exporters.items():
            loc = ("exporters", name)
            if name == BUILT_IN_EXPORTER:
                message = f"{name!r} is the built-in exporter's name; choose another"
                problems.append((loc, "schema.invalid", message))
            elif not EXPORTER_NAME.fullmatch(name):
                message = (
                    f"exporter name {name!r} must start with a lowercase letter and hold only "
                    "lowercase letters, digits, '-' and '_'"
                )
                problems.append((loc, "schema.name", message))
            if not is_reference(reference):
                message = (
                    f"{reference!r} isn't a Python reference: write module or "
                    "module:attribute, such as exporters:licence_summary"
                )
                problems.append((loc, "schema.invalid", message))
        _raise_if_any("ExportConfig", problems)
        return self


class ProjectConfig(_Strict):
    """The project config file, ``watchbook.yaml``."""

    model_config = ConfigDict(title="Watchbook project config v1")

    watchbook: Version = Field(description="Config format version.")
    name: Text
    store: Text = "sqlite:///data/watchbook.db"
    # Named schema_files because `schema` shadows a BaseModel attribute.
    schema_files: list[str] = Field(
        alias="schema",
        min_length=1,
        description="Glob patterns for schema files, relative to the project root.",
    )
    rules: Text | None = Field(
        default=None, description="A Python module importable from the project root."
    )
    style: Text | None = Field(default=None, description="Shown to agents by the skills.")
    evidence: EvidenceConfig = EvidenceConfig()
    review: ReviewConfig = ReviewConfig()
    export: ExportConfig = ExportConfig()


# Schema format v1


class FieldSpec(_Strict):
    type: FieldType
    required: bool = False
    unique: bool = False
    vocab: list[Shown] | None = Field(
        default=None, min_length=1, description="Allowed values of an enum or multienum."
    )
    to: str | None = Field(default=None, description="The table a link or multilink points to.")
    max_len: PositiveInt | None = Field(
        default=None, description="Maximum length of a text or longtext value."
    )
    checkable: bool = Field(default=False, description="Changes only with a source and quote.")
    derived: bool = Field(
        default=False,
        description=(
            "Computed on read by the project rule for <table>.<field>; "
            "never stored, proposed or imported."
        ),
    )
    description: Text = Field(description="Shown to agents.")
    headers: list[Shown] = Field(
        default=[], description="Extra spreadsheet header names accepted on import."
    )

    @model_validator(mode="after")
    def _check_properties(self) -> Self:
        problems: list[_Issue] = []
        is_enum = self.type in ("enum", "multienum")
        is_link = self.type in ("link", "multilink")
        if is_enum and self.vocab is None:
            problems.append((("vocab",), "schema.vocab", f"{self.type} fields need a vocab"))
        if not is_enum and self.vocab is not None:
            problems.append(
                (("vocab",), "schema.vocab", "vocab is only allowed on enum and multienum")
            )
        if self.vocab is not None and len(set(self.vocab)) != len(self.vocab):
            problems.append((("vocab",), "schema.vocab", "vocab values must be unique"))
        if self.type == "multienum" and any("," in value for value in self.vocab or []):
            message = (
                "multienum vocab values can't contain a comma: cells separate values with commas"
            )
            problems.append((("vocab",), "schema.vocab", message))
        if is_link and self.to is None:
            problems.append(
                (("to",), "schema.to", f"{self.type} fields need 'to', the target table")
            )
        if not is_link and self.to is not None:
            problems.append((("to",), "schema.to", "'to' is only allowed on link and multilink"))
        if self.max_len is not None and self.type not in ("text", "longtext"):
            problems.append(
                (("max_len",), "schema.max_len", "max_len is only allowed on text and longtext")
            )
        if self.unique and self.type in ("bool", "multienum", "multilink"):
            problems.append((("unique",), "schema.unique", f"{self.type} fields can't be unique"))
        # A derived value is computed on read and never written, so the properties
        # that constrain a write don't apply. (headers do: export uses the first.)
        write_only = {
            "required": self.required,
            "checkable": self.checkable,
            "unique": self.unique,
            "max_len": self.max_len is not None,
        }
        if self.derived and (applied := [name for name, on in write_only.items() if on]):
            message = f"a derived field is never written, so it can't have {', '.join(applied)}"
            problems.append((("derived",), "schema.derived", message))
        for index, header in enumerate(self.headers):
            if not header or header != header.strip():
                message = f"header {header!r} is empty or has spaces at either end"
                problems.append((("headers", index), "schema.headers", message))
        _raise_if_any("FieldSpec", problems)
        return self


class Table(_Strict):
    label: Text
    description: Text = Field(description="What the table holds. Shown to agents.")
    id_pattern: str = Field(description='Record ID shape, for example "F{n:03}" for F001.')
    name_field: str = Field(description="The field shown next to the ID.")
    fields: dict[str, FieldSpec] = Field(min_length=1)

    # Set by _check_table, which rejects any table they can't be set for.
    _id_prefix: str = PrivateAttr()
    _id_width: int = PrivateAttr()
    _fields_by_header: dict[str, str] = PrivateAttr()

    @property
    def id_prefix(self) -> str:
        """The letters every record ID in this table starts with: ``F`` for ``F{n:03}``."""
        return self._id_prefix

    @property
    def id_width(self) -> int:
        """The fewest digits a record ID has: 3 for ``F{n:03}``."""
        return self._id_width

    def accepted_headers(self, field: str) -> list[str]:
        """The headers import accepts for ``field``: its default header, then its aliases."""
        return [default_header(field), *self.fields[field].headers]

    def export_header(self, field: str) -> str:
        """The header export writes for ``field``: its first alias, else its default header."""
        headers = self.fields[field].headers
        return headers[0] if headers else default_header(field)

    def field_for_header(self, header: str) -> str | None:
        """The field a spreadsheet header names, ignoring case, or None.

        Derived fields are matched too; import ignores their columns.
        """
        return self._fields_by_header.get(header.casefold())

    @model_validator(mode="after")
    def _check_table(self) -> Self:
        problems: list[_Issue] = []
        if match := ID_PATTERN.fullmatch(self.id_pattern):
            self._id_prefix, self._id_width = match["prefix"], int(match["width"])
        else:
            problems.append(
                (
                    ("id_pattern",),
                    "schema.id_pattern",
                    f"id_pattern {self.id_pattern!r} must be capital letters then {{n:0N}}, "
                    "e.g. F{n:03}",
                )
            )
        if problem := _sheet_name_problem(self.label):
            problems.append((("label",), "schema.label", problem))
        if self.name_field not in self.fields:
            problems.append(
                (
                    ("name_field",),
                    "schema.name_field",
                    f"name_field {self.name_field!r} is not a field"
                    + did_you_mean(self.name_field, self.fields),
                )
            )
        seen_headers: dict[str, str] = {}
        for name in self.fields:
            if not NAME.fullmatch(name):
                problems.append(
                    (
                        ("fields", name),
                        "schema.name",
                        f"field name {name!r} must be lower_snake_case",
                    )
                )
            # Import accepts the default header and every alias, ignoring case. The
            # default header is reported at the field, an alias at its headers.
            accepted: dict[str, tuple[str, Loc]] = {}
            for index, header in enumerate(self.accepted_headers(name)):
                loc: Loc = ("fields", name, "headers") if index else ("fields", name)
                accepted.setdefault(header.casefold(), (header, loc))
            for folded, (header, loc) in accepted.items():
                if folded == ID_HEADER.casefold():
                    clash = f"which is the {ID_HEADER} column"
                elif (other := seen_headers.setdefault(folded, name)) != name:
                    clash = f"as field {other!r} does"
                else:
                    continue
                message = f"field {name!r} accepts the header {header!r}, {clash}"
                problems.append((loc, "schema.headers", message))
        _raise_if_any("Table", problems)
        self._fields_by_header = seen_headers
        return self


def _sheet_name_problem(label: str) -> str | None:
    """Why ``label`` can't be a spreadsheet sheet name, or None if it can."""
    if len(label) > SHEET_NAME_MAX:
        return f"label {label!r} is longer than {SHEET_NAME_MAX} characters, the sheet name limit"
    if bad := sorted(SHEET_NAME_FORBIDDEN & set(label)):
        return f"label {label!r} contains {' '.join(bad)}, which sheet names can't"
    if label.startswith("'") or label.endswith("'"):
        return f"label {label!r} can't start or end with an apostrophe, as sheet names can't"
    if is_reserved_sheet(label):
        return f"label {label!r} names a sheet the spreadsheet export writes itself; choose another"
    return None


def is_reserved_sheet(name: str) -> bool:
    """Whether ``name`` is a sheet the XLSX export writes itself, ignoring case."""
    return name.casefold() in RESERVED_SHEETS


def default_header(field_name: str) -> str:
    """A field's header when ``headers`` is empty: ``first_release`` becomes ``First release``."""
    return field_name.replace("_", " ").capitalize()


class BannedPattern(_Strict):
    # Not Text: a pattern of spaces is a fair thing to ban, but an empty one matches everything.
    pattern: str = Field(min_length=1, description="A Python regular expression.")
    message: Text

    @model_validator(mode="after")
    def _check_pattern(self) -> Self:
        try:
            re.compile(self.pattern)
        except re.error as error:
            _raise_if_any(
                "BannedPattern", [(("pattern",), "schema.pattern", f"invalid regex: {error}")]
            )
        return self


class Lint(_Strict):
    banned: list[BannedPattern] = []


class SchemaFile(_Strict):
    """One schema file. A project's schema can be split across several."""

    model_config = ConfigDict(title="Watchbook schema v1")

    watchbook_schema: Version = Field(description="Schema format version.")
    tables: dict[str, Table] = Field(min_length=1)
    lint: Lint = Lint()

    @model_validator(mode="after")
    def _check_table_names(self) -> Self:
        _raise_if_any(
            "SchemaFile",
            [
                (("tables", name), "schema.name", f"table name {name!r} must be lower_snake_case")
                for name in self.tables
                if not NAME.fullmatch(name)
            ],
        )
        return self


class Schema(_Strict):
    """A project's whole schema: every schema file merged, checked across tables.

    Built by the loader from already-checked schema files, so it has no format
    version of its own and isn't published as a JSON Schema.
    """

    tables: dict[str, Table]
    lint: Lint = Lint()

    def table_for_id(self, record_id: str) -> str | None:
        """The table a record ID belongs to, or None if it fits no table's ID pattern.

        Prefixes never overlap, so at most one table fits.
        """
        for name, table in self.tables.items():
            digits = record_id.removeprefix(table.id_prefix)
            if digits != record_id and DIGITS.fullmatch(digits) and len(digits) >= table.id_width:
                return name
        return None

    @model_validator(mode="after")
    def _check_references(self) -> Self:
        problems: list[_Issue] = []
        # IDs are unique across the register, so no prefix may start another (F and FR).
        prefixes: dict[str, str] = {}
        labels: dict[str, str] = {}
        for table_name, table in self.tables.items():
            # Sheet names are compared without regard to case.
            other = labels.setdefault(table.label.casefold(), table_name)
            if other != table_name:
                problems.append(
                    (
                        ("tables", table_name, "label"),
                        "schema.label",
                        f"label {table.label!r} is already used by table {other!r}",
                    )
                )
            prefix = table.id_prefix
            for other_prefix, other in prefixes.items():
                if prefix == other_prefix:
                    message = f"ID prefix {prefix!r} is already used by table {other!r}"
                elif prefix.startswith(other_prefix) or other_prefix.startswith(prefix):
                    message = (
                        f"ID prefix {prefix!r} overlaps prefix {other_prefix!r} of table {other!r}"
                    )
                else:
                    continue
                problems.append(
                    (("tables", table_name, "id_pattern"), "schema.id_pattern", message)
                )
            prefixes.setdefault(prefix, table_name)
            for field_name, spec in table.fields.items():
                if spec.to is not None and spec.to not in self.tables:
                    problems.append(
                        (
                            ("tables", table_name, "fields", field_name, "to"),
                            "schema.to",
                            f"'to' names table {spec.to!r}, which doesn't exist"
                            + did_you_mean(spec.to, self.tables),
                        )
                    )
        _raise_if_any("Schema", problems)
        return self
