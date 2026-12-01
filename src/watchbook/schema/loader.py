"""Load a project's ``watchbook.yaml`` and schema files, reporting errors by file and line.

Each file is composed into a YAML node tree once. Key positions are indexed by
path from the tree, and the Python data is then constructed from the same tree,
so a pydantic error's location can be looked up in the index to find the line.

YAML is read with the YAML 1.2 core schema (docs/formats.md, "Reading YAML"):
only true and false are booleans, and nothing is read as a date.
"""

import os
import re
from collections.abc import Hashable, Mapping
from dataclasses import dataclass, field
from glob import glob
from pathlib import Path
from types import UnionType
from typing import Any, ClassVar, cast, get_args, get_origin

import yaml
from pydantic import BaseModel, ValidationError

from watchbook.schema.codes import CODES, ErrorCode
from watchbook.schema.models import (
    BannedPattern,
    Lint,
    Loc,
    ProjectConfig,
    Schema,
    SchemaFile,
    Table,
    did_you_mean,
)

CONFIG_FILE = "watchbook.yaml"


@dataclass(frozen=True)
class Problem:
    """One error in a config or schema file."""

    code: ErrorCode
    message: str
    file: Path
    line: int
    path: str = ""

    def __str__(self) -> str:
        where = f"{self.path}: " if self.path else ""
        return f"{self.file}:{self.line}: {where}{self.message}"


class SchemaError(Exception):
    """The project's config or schema is invalid. Holds every problem found."""

    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__("\n".join(str(problem) for problem in problems))


class ProjectNotFoundError(FileNotFoundError):
    """There is no ``watchbook.yaml`` in the project folder."""


_CORE_TYPES = [
    ("null", r"~|null|Null|NULL|", ["~", "n", "N", ""]),
    ("bool", r"true|True|TRUE|false|False|FALSE", list("tTfF")),
    ("int", r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+", list("-+0123456789")),
    (
        "float",
        r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
        r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)",
        list("-+0123456789."),
    ),
    ("merge", r"<<", ["<"]),
]


_CORE_PATTERNS = {name: re.compile(f"^(?:{pattern})$") for name, pattern, _ in _CORE_TYPES}
_TAG = "tag:yaml.org,2002:"
_MERGE = f"{_TAG}merge"
_KINDS = {"null": "null", "bool": "true or false", "int": "a whole number", "float": "a number"}


def _core_text(node: yaml.Node, *names: str) -> str:
    """The node's text, if it has the form of one of the core types ``names``.

    Implicit values always do; this catches an explicit tag on the wrong text,
    such as ``!!int abc``, as a located YAML error rather than a crash.
    """
    text = node.value if isinstance(node, yaml.ScalarNode) else None
    # fullmatch: the patterns end in $, which also matches before a final newline.
    if not isinstance(text, str) or not any(_CORE_PATTERNS[name].fullmatch(text) for name in names):
        shown = (
            repr(text)
            if isinstance(text, str)
            else _describe([] if isinstance(node, yaml.SequenceNode) else {})
        )
        tag = node.tag.removeprefix(_TAG)
        message = f"{shown} is not {_KINDS[names[0]]}, as its !!{tag} tag says"
        raise yaml.constructor.ConstructorError(None, None, message, node.start_mark)
    return text


def _construct_null(loader: yaml.SafeLoader, node: yaml.Node) -> None:
    _core_text(node, "null")


def _construct_bool(loader: yaml.SafeLoader, node: yaml.Node) -> bool:
    return _core_text(node, "bool").lower() == "true"


def _construct_int(loader: yaml.SafeLoader, node: yaml.Node) -> int:
    text = _core_text(node, "int")
    try:
        if text.startswith(("0o", "0x")):
            return int(text, 0)
        return int(text, 10)  # 010 is ten in YAML 1.2, not eight
    except ValueError:  # more digits than Python converts
        message = f"the number on this line has too many digits ({len(text)})"
        raise yaml.constructor.ConstructorError(None, None, message, node.start_mark) from None


def _construct_float(loader: yaml.SafeLoader, node: yaml.Node) -> float:
    text = _core_text(node, "float", "int").lower()  # !!float 1 is 1.0
    if text.startswith(("0o", "0x")):  # float() reads neither
        try:
            return float(_construct_int(loader, node))
        except OverflowError:
            return float("inf")
    if text.endswith(".inf"):
        return float("-inf") if text.startswith("-") else float("inf")
    return float("nan") if text == ".nan" else float(text)


def _construct_undefined(loader: yaml.SafeLoader, node: yaml.Node) -> None:
    tag = node.tag.replace(_TAG, "!!", 1) if node.tag.startswith(_TAG) else node.tag
    message = f"the tag {tag} isn't allowed; write plain values without tags"
    raise yaml.constructor.ConstructorError(None, None, message, node.start_mark)


# The core schema's types and nothing else. SafeLoader also builds !!timestamp,
# !!binary, !!set, !!omap and !!pairs; without a constructor, those tags are
# reported as YAML errors, as unknown tags are.
_CONSTRUCTORS = {
    None: _construct_undefined,
    f"{_TAG}str": yaml.SafeLoader.construct_yaml_str,
    f"{_TAG}seq": yaml.SafeLoader.construct_yaml_seq,
    f"{_TAG}map": yaml.SafeLoader.construct_yaml_map,
    f"{_TAG}null": _construct_null,
    f"{_TAG}bool": _construct_bool,
    f"{_TAG}int": _construct_int,
    f"{_TAG}float": _construct_float,
}


class _PureLoader(yaml.SafeLoader):
    """PyYAML's safe loader, pure Python, with the core schema's types."""

    yaml_implicit_resolvers: ClassVar[dict[Any, Any]] = {}
    yaml_constructors: ClassVar[dict[Any, Any]] = dict(_CONSTRUCTORS)


# yaml.CSafeLoader exists only when PyYAML has libyaml, so this alias is lazy.
type _AnyLoader = yaml.SafeLoader | yaml.CSafeLoader

# Fastest first. libyaml's C parser is several times faster; PyYAML's wheels
# include it, but a build from source may not. Both give the same nodes and the
# same line for each, and the tests run on each. Their error messages differ,
# and a ReaderError's position counts characters in one and bytes in the other.
_LOADERS: list[type[_AnyLoader]] = [_PureLoader]
if yaml.__with_libyaml__:

    class _CLoader(yaml.CSafeLoader):
        """PyYAML's safe loader on libyaml, with the core schema's types."""

        yaml_implicit_resolvers: ClassVar[dict[Any, Any]] = {}
        yaml_constructors: ClassVar[dict[Any, Any]] = dict(_CONSTRUCTORS)

    _LOADERS.insert(0, _CLoader)

# The YAML 1.2 core schema's implicit types instead of YAML 1.1's: YAML 1.1
# reads yes, no, on and off as booleans, dates as dates, and 1:30 as a number,
# and a schema author writing ``vocab: [yes, no]`` means text.


def use_core_schema(cls: type[yaml.SafeLoader | yaml.SafeDumper] | type[Any]) -> None:
    """Make a loader or dumper class resolve plain scalars by the YAML 1.2 core schema.

    A dumper set up this way quotes exactly the text a core-schema reader would
    otherwise read as another type (``true``, ``1``, ``null``), and leaves text
    such as ``2010-05-17`` or ``yes`` plain. ``cls`` must have its own empty
    ``yaml_implicit_resolvers``.
    """
    for name, _, first in _CORE_TYPES:
        cls.add_implicit_resolver(f"{_TAG}{name}", _CORE_PATTERNS[name], first)


for _loader in _LOADERS:
    use_core_schema(_loader)
_Loader = _LOADERS[0]


@dataclass(frozen=True)
class Project:
    """A loaded project. Paths are absolute, resolved against the folder holding watchbook.yaml."""

    root: Path
    config: ProjectConfig
    schema: Schema
    schema_files: tuple[Path, ...]
    store_url: str
    """``config.store`` with a relative SQLite path made absolute."""
    style: Path | None
    """``config.style`` as an absolute path, or None if the config names no style guide."""


@dataclass(frozen=True)
class YamlDocument:
    """A YAML file's data and the line of every key and list item in it."""

    file: Path
    data: Any
    lines: dict[Loc, int]

    def line(self, loc: Loc) -> int:
        """The line of the longest prefix of ``loc`` that exists in the file."""
        for end in range(len(loc), -1, -1):
            if loc[:end] in self.lines:
                return self.lines[loc[:end]]
        return 1

    def problem(self, code: ErrorCode, message: str, loc: Loc = ()) -> Problem:
        return Problem(
            code=code,
            message=message,
            file=self.file,
            line=self.line(loc),
            path=".".join(str(part) for part in loc),
        )


def load_project(root: Path | str = ".") -> Project:
    """Load and check ``watchbook.yaml`` and every schema file it lists.

    Raises SchemaError with every problem at the first layer that fails (the
    config, then each schema file, then the rules across tables), each naming its
    file and line. Raises ProjectNotFoundError if there is no ``watchbook.yaml``
    in ``root``.
    """
    root = _absolute(Path(root))
    config_path = root / CONFIG_FILE
    if not config_path.exists() and not config_path.is_symlink():
        raise ProjectNotFoundError(f"no {CONFIG_FILE} in {root}")
    config_doc = read_yaml(config_path)
    config = _validate(ProjectConfig, config_doc)
    files = _schema_files(root, config, config_doc)

    problems: list[Problem] = []
    parsed: list[tuple[YamlDocument, SchemaFile]] = []
    for path in files:
        try:
            document = read_yaml(path)
            parsed.append((document, _validate(SchemaFile, document)))
        except SchemaError as error:
            problems.extend(error.problems)
    if problems:
        raise SchemaError(problems)

    tables: dict[str, Table] = {}
    owners: dict[str, YamlDocument] = {}
    banned: list[BannedPattern] = []
    for document, schema_file in parsed:
        for name, table in schema_file.tables.items():
            if name in owners:
                first_file = owners[name].file
                shown = (
                    first_file.relative_to(root) if first_file.is_relative_to(root) else first_file
                )
                message = f"table {name!r} is already defined in {shown}"
                problems.append(
                    document.problem("schema.duplicate_table", message, ("tables", name))
                )
            tables[name] = table
            owners.setdefault(name, document)
        banned.extend(schema_file.lint.banned)
    if problems:
        raise SchemaError(problems)

    try:
        schema = Schema(tables=tables, lint=Lint(banned=banned))
    except ValidationError as error:
        # Cross-table errors are located under ("tables", name, ...): report them
        # against the file that defines that table.
        first = parsed[0][0]
        raise SchemaError(
            [_problem(owners.get(_table_of(e["loc"]), first), e) for e in error.errors()]
        ) from None
    return Project(
        root=root,
        config=config,
        schema=schema,
        schema_files=tuple(files),
        store_url=_store_url(config.store, root),
        style=_absolute(root / config.style) if config.style else None,
    )


def _absolute(path: Path) -> Path:
    """``path`` made absolute with ``..`` collapsed, keeping symlinks as written."""
    return Path(os.path.normpath(path.absolute()))


_SQLITE_URL = re.compile(r"(?P<scheme>sqlite(?:\+\w+)?:///)(?P<path>[^?]*)(?P<query>\?.*)?")


def _store_url(url: str, root: Path) -> str:
    """``url`` with a relative SQLite file path made absolute against ``root``.

    ``sqlite:///data/x.db`` is relative and ``sqlite:////srv/x.db`` absolute, as
    in SQLAlchemy. In-memory databases and other databases are left as written.
    """
    match = _SQLITE_URL.fullmatch(url)
    if not match or match["path"] in ("", ":memory:") or match["path"].startswith("/"):
        return url
    return f"{match['scheme']}{_absolute(root / match['path'])}{match['query'] or ''}"


def _schema_files(root: Path, config: ProjectConfig, config_doc: "YamlDocument") -> list[Path]:
    """The files the ``schema`` globs match, in glob order, each file once.

    glob.glob, unlike Path.glob, also takes absolute patterns; relative ones
    resolve against the folder holding watchbook.yaml, not the working directory.
    Folders and watchbook.yaml itself are skipped. A glob that matches nothing is
    an error, so a typo in one pattern isn't hidden by the others.
    """
    config_key = (root / CONFIG_FILE).resolve()
    files: list[Path] = []
    seen: set[Path] = set()
    problems: list[Problem] = []
    for index, pattern in enumerate(config.schema_files):
        matched = False
        for match in sorted(glob(pattern, root_dir=root, recursive=True)):
            path = _absolute(root / match)
            key = path.resolve()
            if key == config_key or path.is_dir():
                continue
            matched = True
            if key not in seen:
                seen.add(key)
                files.append(path)
        if not matched:
            message = f"no schema files match {pattern!r}"
            problems.append(config_doc.problem("schema.no_files", message, ("schema", index)))
    if problems:
        raise SchemaError(problems)
    return files


def _table_of(loc: Loc) -> str:
    """The table an error is located under, or "" if it isn't under one."""
    return str(loc[1]) if len(loc) > 1 and loc[0] == "tables" else ""


def read_yaml(file: Path) -> YamlDocument:
    """Read one YAML file with the core schema, or raise SchemaError locating the problem.

    Problems are coded schema.unreadable, schema.yaml or schema.duplicate_key.
    """
    try:
        text = file.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise SchemaError(
            [Problem("schema.unreadable", "can't read the file: it isn't UTF-8 text", file, 1)]
        ) from None
    except OSError as error:
        reason = (error.strerror or str(error)).lower()
        message = f"can't read the file: {reason}"
        raise SchemaError([Problem("schema.unreadable", message, file, 1)]) from None
    try:
        data, lines = _parse(text, file)
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        # An unclosed bracket is reported at the end of the stream, past the last line.
        line = max(1, min(mark.line + 1, len(text.splitlines()))) if mark else 1
        message = f"invalid YAML: {error.problem or error}{_yaml_hint(error, text, line)}"
        raise SchemaError([Problem("schema.yaml", message, file, line)]) from None
    except yaml.YAMLError as error:
        # A character YAML doesn't allow, such as a control character (a ReaderError).
        position = getattr(error, "position", 0)
        if _Loader is not _PureLoader:  # libyaml counts bytes, not characters
            position = len(text.encode()[:position].decode(errors="ignore"))
        line = max(1, min(text.count("\n", 0, position) + 1, len(text.splitlines())))
        character = getattr(error, "character", None)
        message = (
            f"invalid YAML: character #x{character:04X} isn't allowed in YAML; remove it"
            if isinstance(character, int)
            else f"invalid YAML: {getattr(error, 'reason', error)}"
        )
        raise SchemaError([Problem("schema.yaml", message, file, line)]) from None
    return YamlDocument(file=file, data=data, lines=lines)


def _yaml_hint(error: yaml.MarkedYAMLError, text: str, line: int) -> str:
    """A hint for the YAML mistakes people make most. libyaml and PyYAML word their
    errors differently, so this looks at the source line and the shared wording."""
    lines = text.splitlines()
    source = lines[line - 1] if 0 < line <= len(lines) else ""
    if "\t" in source[: len(source) - len(source.lstrip())]:
        return "; indent with spaces, not tabs"
    if "mapping values are not allowed" in str(error.problem):
        return "; if a value contains ': ', put the value in quotes"
    return ""


# Aliases can make a short file expand to billions of values (the "billion
# laughs"), which would stall validation. This caps what aliases add on top of
# the values written out, so a large file without aliases is never refused.
MAX_ALIAS_VALUES = 100_000


def _parse(text: str, file: Path) -> tuple[Any, dict[Loc, int]]:
    """Compose ``text`` once; index its key lines, then build the data from the same tree."""
    loader = _Loader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None, {}
        index = _Index(loader, file)
        size = index.walk(node, ())
        written = len(index.sizes)  # each node once, however many aliases reach it
        if not index.problems and size - written > MAX_ALIAS_VALUES:
            message = f"aliases add more than {MAX_ALIAS_VALUES} values to the file"
            index.problems.append(Problem("schema.yaml", f"invalid YAML: {message}", file, 1))
        if index.problems:
            raise SchemaError(index.problems)
        return loader.construct_document(node), index.lines
    except RecursionError:
        line = max(1, min(getattr(loader, "line", 0) + 1, len(text.splitlines())))
        message = "invalid YAML: lists and mappings are nested too deeply"
        raise SchemaError([Problem("schema.yaml", message, file, line)]) from None
    finally:
        loader.dispose()


@dataclass
class _Index:
    """The line of every key and item in a composed node tree, and its problems.

    PyYAML keeps the last of two equal keys without a word, so duplicates are
    reported here instead. An alias is the node it names, so a tree can contain
    a node more than once, or inside itself.
    """

    loader: _AnyLoader
    file: Path
    lines: dict[Loc, int] = field(default_factory=dict[Loc, int])
    problems: list[Problem] = field(default_factory=list[Problem])
    sizes: dict[yaml.Node, int] = field(default_factory=dict[yaml.Node, int])
    _open: set[yaml.Node] = field(default_factory=set[yaml.Node])

    def walk(self, node: yaml.Node, loc: Loc) -> int:
        """Index ``node`` at ``loc``; return how many values it holds with aliases expanded.

        A node reached again through an alias isn't indexed again: problems
        under it are reported at the alias's key.
        """
        line = self.lines.setdefault(loc, node.start_mark.line + 1)
        if node in self._open:
            message = "invalid YAML: an alias can't point into the value that holds it"
            self.problems.append(self._problem("schema.yaml", message, line, loc))
            return 0
        if node in self.sizes:
            return self.sizes[node]
        self._open.add(node)
        size = 1
        if isinstance(node, yaml.MappingNode):
            size += self._walk_mapping(node, loc)
        elif isinstance(node, yaml.SequenceNode):
            for index, item in enumerate(node.value):
                size += self.walk(item, (*loc, index))
        self._open.discard(node)
        self.sizes[node] = size
        return size

    def _walk_mapping(self, node: yaml.MappingNode, loc: Loc) -> int:
        size = 0
        seen: set[Any] = set()
        for key_node, value_node in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                continue  # a list or mapping as a key; construction reports it
            line = key_node.start_mark.line + 1
            if key_node.tag == _MERGE:
                part: str | int = "<<"  # a merge's keys may be overridden; not a duplicate
            else:
                # Keys are compared as built, as Python's dict does: 1 and 0x1 are
                # one key, and '1' (text) another.
                key = self.loader.construct_object(key_node)
                if not isinstance(key, Hashable):
                    continue  # such as !!seq on a key; construction reports it
                part = _loc_part(key)
                same = _NAN if key != key else key  # only NaN differs from itself
                if same in seen:
                    message = f"duplicate key {key_node.value!r}"
                    self.problems.append(
                        self._problem("schema.duplicate_key", message, line, (*loc, part))
                    )
                seen.add(same)
            self.lines[(*loc, part)] = line
            size += self.walk(value_node, (*loc, part))
        return size

    def _problem(self, code: ErrorCode, message: str, line: int, loc: Loc) -> Problem:
        return Problem(code, message, self.file, line, ".".join(str(part) for part in loc))


# Stands for a .nan key when comparing keys: NaN equals nothing, itself included.
_NAN = object()


def _loc_part(key: Hashable) -> str | int:
    """A built key as pydantic writes it in an error location: whole numbers
    (and booleans) as numbers, anything else, such as 1.5 or null, as text."""
    return int(key) if isinstance(key, int) else str(key)


def _validate[M: BaseModel](model: type[M], document: YamlDocument) -> M:
    if document.data is None:  # no content, or only comments
        raise SchemaError([document.problem("schema.empty", "the file is empty")])
    try:
        return model.model_validate(document.data)
    except ValidationError as error:
        raise SchemaError([_problem(document, e, model) for e in error.errors()]) from None


def _problem(
    document: YamlDocument, error: Mapping[str, Any], model: type[BaseModel] | None = None
) -> Problem:
    """Turn one pydantic error into a Problem with a code from the closed set."""
    loc: Loc = tuple(error["loc"])
    kind: str = error["type"]
    if kind in CODES:  # raised by the models' own checks, already a Watchbook code
        code, message = cast(ErrorCode, kind), str(error["msg"])
    else:
        code, message = _translate(kind, error.get("ctx") or {}, error.get("input"))
    if kind == "extra_forbidden" and loc and model is not None:
        message += did_you_mean(loc[-1], _keys_at(model, loc[:-1]))
    return document.problem(code, message, loc)


def _keys_at(model: type[BaseModel], loc: Loc) -> list[str]:
    """The keys the format allows in the mapping at ``loc``, walking the model's fields."""
    current: Any = model
    for part in loc:
        current = _unwrap_optional(current)
        if isinstance(current, type) and issubclass(current, BaseModel):
            fields = {field.alias or name: field for name, field in current.model_fields.items()}
            if part not in fields:
                return []
            current = fields[part].annotation
        elif get_origin(current) in (dict, list):
            current = get_args(current)[-1]  # a table or field name, or a list index
        else:
            return []
    current = _unwrap_optional(current)
    if isinstance(current, type) and issubclass(current, BaseModel):
        return [field.alias or name for name, field in current.model_fields.items()]
    return []


def _unwrap_optional(annotation: Any) -> Any:
    """``X`` for ``X | None``; anything else unchanged."""
    if isinstance(annotation, UnionType):
        options = [arg for arg in get_args(annotation) if arg is not type(None)]
        return options[0] if len(options) == 1 else annotation
    return annotation


_EXPECTED = {
    "string_type": "text",
    "invalid_key": "text",
    "bool_type": "true or false",
    "int_type": "a whole number",
    "float_type": "a number",
}
_BOUNDS = {
    "greater_than": ("gt", "greater than"),
    "greater_than_equal": ("ge", "at least"),
    "less_than": ("lt", "less than"),
    "less_than_equal": ("le", "at most"),
}


# A quoted value that would have been read as a number or a boolean without quotes.
_UNQUOTED = re.compile(r"[-+]?[0-9]+(\.[0-9]*)?|true|false", re.IGNORECASE)


def _translate(kind: str, ctx: Mapping[str, Any], value: Any) -> tuple[ErrorCode, str]:
    """Watchbook's code and message for a pydantic error type."""
    match kind:
        case "missing":
            return "schema.missing", "required key is missing"
        case "extra_forbidden":
            return "schema.unknown_key", "unknown key"
        case "model_type" | "model_attributes_type" | "dict_type":
            return "schema.not_a_mapping", "expected a mapping of keys to values"
        case "list_type":
            return "schema.not_a_list", f"expected a list, got {_describe(value)}"
        case "literal_error":
            expected = str(ctx.get("expected", ""))
            several = "," in expected or " or " in expected
            message = f"must be {'one of ' if several else ''}{expected}"
            if hint := did_you_mean(value, re.findall(r"'([^']*)'", expected)):
                message = f"{hint.removeprefix('; ')} It {message}"
            return "schema.not_allowed", message
        case "string_too_short" | "too_short":
            return "schema.empty", "must not be empty"
        case "finite_number":
            return "schema.out_of_range", "must be a finite number"
        case _ if kind in _EXPECTED:
            expected = _EXPECTED[kind]
            message = f"expected {expected}, got {_describe(value)}"
            if expected == "text" and isinstance(value, bool | int | float):
                message += "; put it in quotes to make it text"
            elif expected != "text" and isinstance(value, str) and _UNQUOTED.fullmatch(value):
                message += "; remove the quotes"
            return "schema.wrong_type", message
        case _ if kind in _BOUNDS:
            key, words = _BOUNDS[kind]
            bound = ctx.get(key)
            if isinstance(bound, float) and bound.is_integer():
                bound = int(bound)  # "at most 1", not "at most 1.0"
            return "schema.out_of_range", f"must be {words} {bound}"
        case _:
            return "schema.invalid", "value not accepted"


def _describe(value: Any) -> str:
    """A short description of a YAML value for an error message."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "nothing"
    if isinstance(value, Mapping):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    return repr(value)
