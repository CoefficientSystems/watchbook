"""The YAML snapshot: a register's full state as readable, diffable text (ADR 3).

``write_snapshot`` writes the store's state to a folder; ``read_snapshot`` reads
one back, checked, for ``restore`` to load into an empty store (ADR 8). The
format is specified in docs/formats.md ("Snapshot"):

    snapshot.yaml           watchbook_snapshot: 1
    records/<table>.yaml    one list per table, sorted by ID: id, then the fields
    history.yaml  proposals.yaml  reviews.yaml  sources.yaml  claims.yaml  page_texts.yaml
    candidates.yaml

The same state always gives the same bytes, so git shows a change to one field
as a one-line change in its record file plus new lines in history.yaml.

A record file holds only the ID and the field values. A record's version and
times are rebuilt from its events, which carry the version each change made, so
there is one source of truth for them and a field edit touches one line.
"""

import os
import re
import secrets
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType, UnionType
from typing import (
    Any,
    ClassVar,
    Literal,
    TypeAliasType,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

import yaml

from watchbook.core import Violation, lint_register
from watchbook.schema import (
    Problem,
    Project,
    SchemaError,
    YamlDocument,
    read_yaml,
    use_core_schema,
)
from watchbook.schema.codes import ErrorCode
from watchbook.schema.models import NAME
from watchbook.store import (
    Candidate,
    Claim,
    Event,
    PageText,
    Proposal,
    Record,
    RegisterNotEmpty,
    Review,
    Source,
    Store,
    StoreState,
    open_store,
)
from watchbook.store.interface import JSON

SNAPSHOT_FORMAT = 1
MANIFEST = "snapshot.yaml"
RECORDS = "records"
# The folder written when no other is named, and after an export: beside watchbook.yaml.
DEFAULT_FOLDER = "snapshot"

# Every file but the records, with the row each list item becomes. Order is the
# order they are written and checked in.
type Row = Event | Proposal | Review | Source | Claim | PageText | Candidate

ROW_FILES: dict[str, type[Row]] = {
    "history.yaml": Event,
    "proposals.yaml": Proposal,
    "reviews.yaml": Review,
    "sources.yaml": Source,
    "claims.yaml": Claim,
    "page_texts.yaml": PageText,
    "candidates.yaml": Candidate,
}
# Files a snapshot may leave out; a missing one reads as an empty list. Page text
# (ADR 13) and candidates came after snapshot format 1 was first written.
OPTIONAL_FILES = frozenset({"page_texts.yaml", "candidates.yaml"})


def _text_hashes(check: object) -> set[str]:
    """The page text hashes a quote-check result names, its per-field results included."""
    if not isinstance(check, Mapping):
        return set()
    result = cast(Mapping[str, Any], check)
    found: set[str] = set()
    if isinstance(digest := result.get("text_hash"), str):
        found.add(digest)
    for field_result in (result.get("fields") or {}).values():
        found |= _text_hashes(field_result)
    return found


def cited_hashes(claims: Iterable[Claim], proposals: Iterable[Proposal]) -> set[str]:
    """The page texts the snapshot keeps: those a claim or a pending proposal cites (ADR 13)."""
    cited: set[str] = set()
    for claim in claims:
        cited |= _text_hashes(claim.quote_check)
    for proposal in proposals:
        if proposal.status == "pending":
            cited |= _text_hashes(proposal.quote_check)
    return cited


_STATE_FIELD = {
    "history.yaml": "events",
    "proposals.yaml": "proposals",
    "reviews.yaml": "reviews",
    "sources.yaml": "sources",
    "claims.yaml": "claims",
    "page_texts.yaml": "page_texts",
    "candidates.yaml": "candidates",
}

# Times as the store keeps them: UTC, to the microsecond, with a Z.
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z")


class SnapshotError(Exception):
    """A snapshot can't be written or read, for a reason that isn't at a line in a file."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        self.code = code
        super().__init__(message)


class SnapshotInvalid(SnapshotError):
    """A snapshot's files are wrong. Holds every problem found, each with its file and line."""

    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__(problems[0].code, "\n".join(str(problem) for problem in problems))


@dataclass(frozen=True)
class Written:
    """What ``write_snapshot`` did."""

    folder: Path
    records: dict[str, int]
    """The number of records written per table, retired ones included."""
    warnings: list[str]
    """Data the schema doesn't know about, written anyway so nothing is lost."""


# Writing


def write_snapshot(project: Project, store: Store, folder: Path | None = None) -> Written:
    """Write the store's full state to ``folder`` (default: ``snapshot/`` in the project).

    The folder belongs to Watchbook: a record file for a table that no longer
    has one is removed. A folder that isn't empty and holds no snapshot is
    refused, and so is a snapshot in a format this Watchbook doesn't know.
    Fields and tables the schema doesn't name are written after the ones it
    does, with a warning for each, because a schema change leaves old values in
    place (ADR 2) and a backup must not drop them.
    """
    folder = (folder or project.root / DEFAULT_FOLDER).absolute()
    _check_target(folder)
    state = store.dump()
    files, counts, warnings = _render(project, state)
    _write_files(folder, files)
    return Written(folder=folder, records=counts, warnings=warnings)


def snapshot_after_export(project: Project, store: Store) -> Written | None:
    """The snapshot an export writes, if ``export.snapshot_after_export`` is on.

    ``watchbook export`` calls this once, after whichever exporter ran (the
    exporters are plug-ins, so it can't be left to each of them). It writes to
    the default folder. A failure raises SnapshotError: the export must then
    report failure, even though its own file was written, so a stale snapshot is
    never mistaken for a current one.
    """
    if not project.config.export.snapshot_after_export:
        return None
    return write_snapshot(project, store)


def _check_target(folder: Path) -> None:
    """Refuse a folder the snapshot mustn't write to.

    Every refusal here is a SnapshotError, never SnapshotInvalid: the snapshot
    couldn't be written, which the CLI reports with exit code 1 (docs/cli.md).
    """
    try:
        if folder.exists() and not folder.is_dir():
            raise SnapshotError("snapshot.not_a_snapshot", f"{folder} is a file, not a folder")
        manifest = folder / MANIFEST
        if manifest.exists():
            _read_manifest(manifest)  # refuses a format this Watchbook doesn't know
        elif folder.exists() and any(folder.iterdir()):
            raise SnapshotError(
                "snapshot.not_a_snapshot",
                f"{folder} isn't empty and has no {MANIFEST}, so it isn't a snapshot; "
                "name an empty folder or an existing snapshot",
            )
    except SnapshotInvalid as error:
        first = error.problems[0]
        raise SnapshotError(first.code, f"can't write the snapshot: {first}") from None
    except OSError as error:
        message = f"can't write the snapshot in {folder}: {error}"
        raise SnapshotError("snapshot.io", message) from None


def _render(
    project: Project, state: StoreState
) -> tuple[dict[str, str], dict[str, int], list[str]]:
    """Every file's text, keyed by its path in the folder."""
    files: dict[str, str] = {
        MANIFEST: "# A Watchbook snapshot: the register's full state. "
        "Format: docs/formats.md.\n" + _dump({"watchbook_snapshot": SNAPSHOT_FORMAT}),
    }
    warnings: list[str] = []
    by_table: dict[str, list[Record]] = {name: [] for name in project.schema.tables}
    for record in state.records:
        if record.table not in by_table:
            warnings.append(
                f"table {record.table!r} isn't in the schema; its records are kept in "
                f"{RECORDS}/{record.table}.yaml"
            )
            by_table[record.table] = []
        by_table[record.table].append(record)
    for record in state.records:
        if "id" in record.data:
            raise SnapshotError(
                "store.error",
                f"record {record.rid} has a field named 'id', which a record file keeps for the "
                "record's ID, so it can't be written; rename or remove that field",
            )
    counts: dict[str, int] = {}
    for table, records in by_table.items():
        if not NAME.fullmatch(table):
            raise SnapshotError(
                "store.error",
                f"the store has records in table {table!r}, which isn't lower_snake_case, "
                "so it can't name a file",
            )
        spec = project.schema.tables.get(table)
        order = list(spec.fields) if spec else []
        unknown = sorted({key for r in records for key in r.data} - set(order))
        if spec and unknown:
            listed = ", ".join(repr(name) for name in unknown)
            warnings.append(f"{table}: fields {listed} aren't in the schema; they are kept")
        files[f"{RECORDS}/{table}.yaml"] = _records_text(
            sorted(records, key=lambda r: r.rid), [*order, *unknown]
        )
        counts[table] = len(records)
    cited = cited_hashes(state.claims, state.proposals)
    for name, row_type in ROW_FILES.items():
        rows = getattr(state, _STATE_FIELD[name])
        if name == "page_texts.yaml":
            rows = [row for row in rows if row.text_hash in cited]  # ADR 13
        files[name] = _dump([_as_mapping(row, row_type) for row in rows])
    return files, counts, sorted(set(warnings), key=warnings.index)


def _records_text(records: list[Record], order: list[str]) -> str:
    if not records:
        return "[]\n"
    parts: list[str] = []
    for record in records:
        if record.retired_at is not None:
            # Shown for people; restore ignores it and reads the history.
            parts.append(f"# retired {record.retired_at:%Y-%m-%d}\n")
        item = {"id": record.rid, **{k: record.data[k] for k in order if k in record.data}}
        parts.append(_dump([item]))
    return "".join(parts)


def _as_mapping(row: Row, row_type: type[Row]) -> dict[str, Any]:
    """A row as YAML, in its dataclass's field order. None is left out; it reads back as None."""
    out: dict[str, Any] = {}
    for f in fields(row_type):
        value = getattr(row, f.name)
        if value is None:
            continue
        if isinstance(value, datetime):
            value = _time_text(value)
        elif isinstance(value, Mapping):
            value = dict(value)
        out[f.name] = value
    return out


def _time_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


class _Dumper(yaml.SafeDumper):
    """Writes YAML that the core-schema reader reads back as the same values."""

    yaml_implicit_resolvers: ClassVar[dict[Any, Any]] = {}


use_core_schema(_Dumper)


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    # Several lines as a block, so a change to one line is a one-line diff. Text a
    # reader would take for another type (6.0, true, null) in double quotes, as the
    # example register writes it; PyYAML picks any other quoting itself.
    # NEL (U+0085) is a line break to YAML: plain, quoted or in a block it reads back
    # as a space or a newline. Double quotes write it as the escape \N, which reads
    # back exactly. test_every_character_reads_back_as_written checks the others.
    plain = dumper.resolve(yaml.ScalarNode, value, (True, False))
    if "\x85" in value or plain != "tag:yaml.org,2002:str":
        style = '"'
    else:
        style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


def _represent_list(dumper: yaml.SafeDumper, value: list[Any]) -> yaml.Node:
    # A list of plain values on one line, as in the example register: tags: [api, async].
    flow = all(not isinstance(item, list | dict) for item in value)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=flow)


def _represent_dict(dumper: yaml.SafeDumper, value: dict[str, Any]) -> yaml.Node:
    return dumper.represent_mapping("tag:yaml.org,2002:map", value, flow_style=False)


_Dumper.add_representer(str, _represent_str)
_Dumper.add_representer(list, _represent_list)
_Dumper.add_representer(dict, _represent_dict)


def _dump(value: object) -> str:
    return yaml.dump(
        value,
        Dumper=_Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=float("inf"),  # a wrapped line would turn a one-word change into several lines
    )


def _write_files(folder: Path, files: Mapping[str, str]) -> None:
    """Write each file whole, then remove record files no table owns any more.

    The manifest goes first, so a folder left part-written by a crash is still
    recognised as a snapshot and the next snapshot repairs it. Each file is
    replaced in one step, so no file is ever half-written.
    Ceiling: a crash between files can leave a mix of old and new files; restore's
    integrity checks catch most such mixes. If that proves too weak, write to a
    sibling folder and swap it in.
    """
    try:
        (folder / RECORDS).mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            replace_file(folder / name, text.encode())
        for stale in (folder / RECORDS).glob("*.yaml"):
            if f"{RECORDS}/{stale.name}" not in files:
                stale.unlink()
    except OSError as error:
        raise SnapshotError(
            "snapshot.io", f"can't write the snapshot in {folder}: {error}"
        ) from None


def replace_file(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` in one step: a crash leaves the old file or the new, never half.

    The data goes to a temporary file beside ``path`` that is then renamed over it.
    The file gets the permissions any new file gets (0o666 less the umask), as
    mkstemp's owner-only ones would keep a shared export from the people it is for.
    """
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    # O_BINARY (Windows only) keeps the bytes as they are: without it, every LF is
    # written as CRLF. mkstemp adds it too.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    handle = os.open(temporary, flags, 0o666)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# Reading


def read_snapshot(folder: Path) -> StoreState:
    """The state a snapshot holds, checked, or SnapshotError listing every problem.

    Shape first (each file, each item and each value), then integrity: IDs are
    unique, every reference resolves, each record's events are a consistent
    history, and the record files agree with the values the history set.
    Records may be in any order; comments are ignored.
    """
    folder = folder.absolute()
    if not folder.is_dir():
        raise SnapshotError("snapshot.not_a_snapshot", f"{folder} isn't a folder")
    if not (folder / MANIFEST).exists():
        raise SnapshotError(
            "snapshot.not_a_snapshot", f"{folder} has no {MANIFEST}, so it isn't a snapshot"
        )
    _read_manifest(folder / MANIFEST)
    reader = _Reader()
    rows = {name: reader.rows(folder / name, row_type) for name, row_type in ROW_FILES.items()}
    records = reader.records(sorted((folder / RECORDS).glob("*.yaml")))
    if reader.problems:
        raise SnapshotInvalid(reader.problems)
    return _Integrity(rows, records).state()


@dataclass(frozen=True)
class Restored:
    """What ``restore`` did."""

    state: StoreState
    lint: list[Violation]
    """Each problem ``watchbook lint`` would report in the restored register."""


def restore(project: Project, folder: Path) -> Restored:
    """Rebuild the project's store from a snapshot, history and provenance included.

    The snapshot is read and checked in full before the store is touched. The
    store is created if it is missing; one that exists must hold nothing at all
    (else the store raises RegisterNotEmpty), so a restore that failed part way
    can simply be run again. Restore writes no event of its own: the snapshot's
    history is restored as it was, so snapshot, restore and snapshot again give
    the same files.

    The live records are also checked against the schema as it stands now, with
    the checks ``watchbook lint`` runs, and every problem is returned. They are
    reported, not refused: the schema can change after a record was written
    (ADR 2), and a backup must restore whatever the register held, as the seed
    import keeps records that fail validation.
    """
    state = read_snapshot(folder)
    _, found = lint_register(project.schema, _SnapshotRecords(state))
    store = open_store(project, create=True)
    try:
        store.load(state)
    except RegisterNotEmpty as error:
        raise RegisterNotEmpty(
            f"{error}; restore only into a missing or empty store, or point the project's "
            "store at a new file"
        ) from None
    finally:
        store.close()
    return Restored(state=state, lint=found)


class _SnapshotRecords:
    """A snapshot's records, read the way lint reads a store: one table at a time."""

    def __init__(self, state: StoreState) -> None:
        self._records = state.records

    def list_records(self, table: str, *, include_retired: bool = False) -> list[Record]:
        return [
            record
            for record in self._records
            if record.table == table and (include_retired or record.retired_at is None)
        ]


def _read_manifest(path: Path) -> None:
    document = _yaml(path)
    data = document.data
    version = data.get("watchbook_snapshot") if isinstance(data, dict) else None
    if not isinstance(data, dict) or set(data) != {"watchbook_snapshot"}:
        raise _invalid("snapshot.invalid", "must hold exactly one key, watchbook_snapshot", path)
    if version != SNAPSHOT_FORMAT or isinstance(version, bool):
        raise _invalid(
            "snapshot.format",
            f"snapshot format {version!r} isn't one this Watchbook reads; it reads "
            f"format {SNAPSHOT_FORMAT}",
            path,
            document.line(("watchbook_snapshot",)),
        )


def _yaml(path: Path) -> YamlDocument:
    """The file read with the project's YAML reader, its problems recoded as the snapshot's."""
    try:
        return read_yaml(path)
    except SchemaError as error:
        raise SnapshotInvalid(
            [
                Problem(
                    "snapshot.io" if p.code == "schema.unreadable" else "snapshot.invalid",
                    p.message,
                    p.file,
                    p.line,
                    p.path,
                )
                for p in error.problems
            ]
        ) from None


@dataclass(frozen=True)
class _Located[T]:
    """A row read from a file, with where it came from, for integrity problems."""

    row: T
    file: Path
    index: int  # its place in the file's list
    line: Callable[[str], int]  # the line of one of the row's keys


class _Reader:
    """Reads each file's shape, collecting every problem rather than stopping at the first."""

    def __init__(self) -> None:
        self.problems: list[Problem] = []

    def _items(self, path: Path) -> tuple[Any, list[tuple[int, dict[str, Any]]]]:
        if not path.exists() and path.name in OPTIONAL_FILES:
            return None, []
        if not path.exists():
            self.problems.append(
                Problem("snapshot.invalid", f"the snapshot has no {path.name}", path, 1)
            )
            return None, []
        try:
            document = _yaml(path)
        except SnapshotInvalid as error:
            self.problems.extend(error.problems)
            return None, []
        if not isinstance(document.data, list):
            self.problems.append(
                Problem("snapshot.invalid", "must be a list (an empty one is [])", path, 1)
            )
            return document, []
        items: list[tuple[int, dict[str, Any]]] = []
        for index, item in enumerate(document.data):
            if isinstance(item, dict):
                items.append((index, item))
            else:
                self._problem(document, (index,), "each item must be a mapping of keys to values")
        return document, items

    def rows(self, path: Path, row_type: type[Row]) -> list[_Located[Row]]:
        document, items = self._items(path)
        hints = get_type_hints(row_type)
        names = [f.name for f in fields(row_type)]
        rows: list[_Located[Row]] = []
        for index, item in items:
            values: dict[str, Any] = {}
            ok = True
            for key in item:
                if key not in hints:
                    self._problem(document, (index, key), f"unknown key {key!r}")
                    ok = False
            for name in names:
                hint = hints[name]
                if name not in item:
                    if not _allows_none(hint):
                        self._problem(document, (index,), f"missing key {name!r}")
                        ok = False
                    values[name] = None
                    continue
                try:
                    values[name] = _convert(hint, item[name])
                except _Wrong as wrong:
                    self._problem(document, (index, name), f"{name} must be {wrong}")
                    ok = False
            if ok:
                rows.append(_Located(row_type(**values), path, index, _liner(document, index)))
        return rows

    def records(self, paths: Iterable[Path]) -> list[_Located[Record]]:
        """Each record file's items as records whose version and times are still to be found."""
        found: list[_Located[Record]] = []
        for path in paths:
            table = path.stem
            if not NAME.fullmatch(table):
                self.problems.append(
                    Problem(
                        "snapshot.invalid",
                        f"{path.name}: a record file is named for its table, in lower_snake_case",
                        path,
                        1,
                    )
                )
                continue
            document, items = self._items(path)
            for index, item in items:
                rid = item.get("id")
                if not isinstance(rid, str) or not rid:
                    self._problem(document, (index,), "each record needs an id, as text")
                    continue
                data = {k: v for k, v in item.items() if k != "id"}
                bad = [k for k, v in data.items() if _json_problem(v)]
                for key in bad:
                    self._problem(document, (index, key), f"{key}: {_json_problem(data[key])}")
                if bad:
                    continue
                # The version and times are placeholders until _Integrity reads the history.
                record = Record(table, rid, data, 0, _EPOCH, _EPOCH, None)
                found.append(_Located(record, path, index, _liner(document, index)))
        return found

    def _problem(self, document: Any, loc: tuple[str | int, ...], message: str) -> None:
        self.problems.append(
            Problem(
                "snapshot.invalid",
                message,
                document.file,
                document.line(loc),
                ".".join(str(part) for part in loc),
            )
        )


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _liner(document: Any, index: int) -> Callable[[str], int]:
    return lambda key: document.line((index, key))


class _Wrong(Exception):
    """A value of the wrong type; the message says what was expected."""


def _is_union(hint: Any) -> bool:
    # str | None is a UnionType; Literal[...] | None is a typing.Union on Python 3.12.
    return get_origin(hint) in (UnionType, Union)


def _is_json(hint: Any) -> bool:
    return isinstance(hint, TypeAliasType) and hint.__name__ == "JSON"


def _allows_none(hint: Any) -> bool:
    """A JSON value may be null, so it may be left out too."""
    return _is_json(hint) or (_is_union(hint) and type(None) in get_args(hint))


def _convert(hint: Any, value: Any) -> Any:
    """``value`` as the type ``hint`` names, or _Wrong saying what was expected."""
    if _is_union(hint):
        if value is None and _allows_none(hint):
            return None
        (hint,) = [arg for arg in get_args(hint) if arg is not type(None)]
    if _is_json(hint):
        problem = _json_problem(value)
        if problem:
            raise _Wrong(f"a JSON value ({problem})")
        return value
    if get_origin(hint) is Literal:
        allowed = get_args(hint)
        if value not in allowed or isinstance(value, bool):
            raise _Wrong("one of " + ", ".join(repr(a) for a in allowed) + f", not {value!r}")
        return value
    if get_origin(hint) is Mapping:
        if not isinstance(value, dict) or _json_problem(value):
            raise _Wrong("a mapping of JSON values")
        return MappingProxyType(value)
    if hint is datetime:
        if not isinstance(value, str) or not _TIME.fullmatch(value):
            raise _Wrong(f"a UTC time such as 2026-11-23T09:00:00.000000Z, not {value!r}")
        return datetime.fromisoformat(value)
    if hint is bool:
        if not isinstance(value, bool):
            raise _Wrong(f"true or false, not {value!r}")
        return value
    if hint is int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise _Wrong(f"a whole number, not {value!r}")
        return value
    if hint is str:
        if not isinstance(value, str):
            raise _Wrong(f"text, not {value!r}; quote it")
        return value
    raise TypeError(f"no reader for {hint!r}")  # a new row field needs a case here


def _json_problem(value: Any) -> str | None:
    """Why ``value`` can't be kept as JSON, or None. YAML can hold more than JSON."""
    if isinstance(value, float) and (value != value or abs(value) == float("inf")):
        return "NaN and infinity can't be stored"
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return f"key {key!r} must be text"
            problem = _json_problem(item)
            if problem:
                return problem
    if isinstance(value, list):
        for item in value:
            problem = _json_problem(item)
            if problem:
                return problem
    if not isinstance(value, str | int | float | bool | dict | list | None):
        return f"{type(value).__name__} isn't a JSON value"
    return None


class _Integrity:
    """Cross-file checks, and the records' versions and times rebuilt from history."""

    def __init__(
        self, rows: Mapping[str, list[_Located[Any]]], records: list[_Located[Record]]
    ) -> None:
        self.rows = rows
        self.records = records
        self.problems: list[Problem] = []

    def _problem(self, where: _Located[Any], key: str, message: str) -> None:
        self.problems.append(
            Problem(
                "snapshot.integrity",
                message,
                where.file,
                where.line(key),
                f"{where.index}.{key}",
            )
        )

    def state(self) -> StoreState:
        for name, located in self.rows.items():
            self._unique_ids(name, located)
        by_rid = self._unique_records()
        proposals = {r.row.id for r in self.rows["proposals.yaml"]}
        sources = {r.row.id for r in self.rows["sources.yaml"]}
        for name in ("history.yaml", "reviews.yaml", "claims.yaml", "candidates.yaml"):
            for r in self.rows[name]:
                if r.row.proposal_id is not None and r.row.proposal_id not in proposals:
                    self._problem(r, "proposal_id", f"no proposal has ID {r.row.proposal_id}")
        for r in self.rows["claims.yaml"]:
            if r.row.source_id not in sources:
                self._problem(r, "source_id", f"no source has ID {r.row.source_id}")
        # The store keeps one source per URL; a merge of two snapshots can repeat one.
        urls: dict[str, int] = {}
        for r in self.rows["sources.yaml"]:
            if r.row.url in urls:
                self._problem(r, "url", f"source {urls[r.row.url]} already has the URL {r.row.url}")
            urls.setdefault(r.row.url, r.row.id)
        hashes: dict[str, int] = {}
        for r in self.rows["page_texts.yaml"]:
            if r.row.text_hash in hashes:
                known = hashes[r.row.text_hash]
                self._problem(r, "text_hash", f"page text {known} already has this hash")
            hashes.setdefault(r.row.text_hash, r.row.id)
        # Every page text a claim or a pending proposal cites must be here (ADR 13).
        for name in ("claims.yaml", "proposals.yaml"):
            for r in self.rows[name]:
                if name == "proposals.yaml" and r.row.status != "pending":
                    continue
                for digest in sorted(_text_hashes(r.row.quote_check) - set(hashes)):
                    self._problem(r, "quote_check", f"no page text in page_texts.yaml has {digest}")
        records = self._rebuild(by_rid)
        if self.problems:
            raise SnapshotInvalid(self.problems)

        def plain(name: str) -> tuple[Any, ...]:
            return tuple(r.row for r in sorted(self.rows[name], key=lambda r: r.row.id))

        return StoreState(
            records=tuple(records),
            events=plain("history.yaml"),
            proposals=plain("proposals.yaml"),
            reviews=plain("reviews.yaml"),
            sources=plain("sources.yaml"),
            claims=plain("claims.yaml"),
            page_texts=plain("page_texts.yaml"),
            candidates=plain("candidates.yaml"),
        )

    def _unique_ids(self, name: str, located: list[_Located[Any]]) -> None:
        seen: set[int] = set()
        for r in located:
            if r.row.id in seen:
                self._problem(r, "id", f"ID {r.row.id} appears twice in {name}")
            seen.add(r.row.id)

    def _unique_records(self) -> dict[str, _Located[Record]]:
        by_rid: dict[str, _Located[Record]] = {}
        for r in self.records:
            if r.row.rid in by_rid:
                first = by_rid[r.row.rid]
                self._problem(
                    r, "id", f"record ID {r.row.rid} is also in {first.file.name}; IDs are unique"
                )
                continue
            by_rid[r.row.rid] = r
        return by_rid

    def _rebuild(self, by_rid: Mapping[str, _Located[Record]]) -> list[Record]:
        """Each record with its version and times, from its events, in creation order."""
        events = sorted(self.rows["history.yaml"], key=lambda r: r.row.id)
        seeds = [e for e in events if e.row.op == "seed"]
        for extra in seeds[1:]:
            self._problem(extra, "op", "a register is seeded once; this is a second seed event")
        for e in seeds:
            if e.row.rid is not None or e.row.version is not None:
                self._problem(e, "op", "a seed event covers the whole register: no rid or version")
        if seeds and events[0] is not seeds[0]:
            self._problem(seeds[0], "op", "a seed needs an empty register, so it must come first")
        seed = seeds[0].row if seeds else None
        mine: dict[str, list[_Located[Event]]] = {}
        for e in events:
            if e.row.op == "seed":
                continue
            if e.row.rid is None or e.row.version is None:
                self._problem(e, "op", f"a {e.row.op} event needs its rid and version")
            elif e.row.rid not in by_rid:
                self._problem(e, "rid", f"no record file holds {e.row.rid}")
            else:
                mine.setdefault(e.row.rid, []).append(e)
        # Creation order: the seeded records first (a seed needs an empty register),
        # by ID, then the others in the order of their create events.
        rebuilt: list[tuple[tuple[int, str], Record]] = []
        for rid, located in by_rid.items():
            own = mine.get(rid, [])
            record = self._one(located, own, seed)
            if record is not None:
                created = own[0].row.id if own and own[0].row.op == "create" else -1
                rebuilt.append(((created, rid), record))
        if seed is not None:
            self._seed_counts(seeds[0], [r for (created, _), r in rebuilt if created == -1])
        return [record for _, record in sorted(rebuilt, key=lambda pair: pair[0])]

    def _seed_counts(self, seed: _Located[Event], seeded: list[Record]) -> None:
        """The records with no create event must be the ones the seed event counted."""
        after = seed.row.after
        counted = after.get("records") if isinstance(after, dict) else None
        found = dict(Counter(record.table for record in seeded))
        if counted != found:
            self._problem(
                seed,
                "after",
                f"the seed event counts {counted} records, but the record files hold {found} "
                "records with no create event",
            )

    def _one(
        self, located: _Located[Record], events: list[_Located[Event]], seed: Event | None
    ) -> Record | None:
        record = located.row
        created = events[0].row if events and events[0].row.op == "create" else None
        for e in events[1:]:
            if e.row.op == "create":
                self._problem(e, "op", f"{record.rid} is created twice")
                return None
        origin = created or seed
        if origin is None:
            self._problem(
                located, "id", f"{record.rid} has no create event and the register wasn't seeded"
            )
            return None
        for e in events:
            if e.row.table != record.table:
                self._problem(e, "table", f"{record.rid} is in {record.table}, not {e.row.table}")
                return None
        # Retiring a retired record and un-retiring a live one do nothing, so the store
        # never logs either: retires and unretires alternate, starting with a retire
        # (ADR 15). A change after a retire is allowed: a retired record can still be
        # updated (docs/store.md). Event times aren't checked for order: the store
        # reads the wall clock, which a clock correction can move backwards.
        retire: Event | None = None
        for e in events:
            if e.row.op == "retire" and retire is not None:
                self._problem(e, "op", f"{record.rid} is retired twice without an unretire")
                return None
            if e.row.op == "unretire" and retire is None:
                self._problem(e, "op", f"{record.rid} is un-retired while it isn't retired")
                return None
            if e.row.op in ("retire", "unretire"):
                retire = e.row if e.row.op == "retire" else None
        # Versions: 1 at creation, then up by one per change; events of one change share it.
        version, at = 1, origin.at
        if created and created.version != 1:
            self._problem(events[0], "version", f"{record.rid} is created at version 1")
            return None
        for e in events[1:] if created else events:
            # _rebuild only passes events that have a version.
            new = e.row.version or 0
            same_change = new == version and e.row.at == at and version > 1
            if not same_change and new != version + 1:
                self._problem(
                    e,
                    "version",
                    f"{record.rid}'s version goes from {version} to {new}; "
                    "each change raises it by one",
                )
                return None
            version, at = new, e.row.at
        self._check_values(located, created, events)
        return Record(
            table=record.table,
            rid=record.rid,
            data=MappingProxyType(dict(record.data)),
            version=version,
            created_at=origin.at,
            updated_at=at,
            retired_at=retire.at if retire else None,
        )

    def _check_values(
        self, located: _Located[Record], created: Event | None, events: list[_Located[Event]]
    ) -> None:
        """The record file must hold what the history last set. A field the history never
        set, on a seeded record, has only the seed behind it, so isn't checked."""
        data = located.row.data
        expected: dict[str, Any] = dict(created.after or {}) if created else {}
        checked = set(expected) if created else set()
        for e in events:
            if e.row.op == "set" and e.row.field is not None:
                expected[e.row.field] = e.row.after
                checked.add(e.row.field)
        if created:
            checked |= set(data)
        for field in sorted(checked):
            if _canonical(data.get(field)) != _canonical(expected.get(field)):
                self._problem(
                    located,
                    field if field in data else "id",
                    f"{located.row.rid}.{field} is {data.get(field)!r} in the record file, "
                    f"but its history sets it to {expected.get(field)!r}",
                )


def _canonical(value: JSON) -> Any:
    """A value compared as JSON: true isn't 1, and 1 isn't 1.0."""
    if isinstance(value, dict):
        return ("object", tuple(sorted((k, _canonical(v)) for k, v in value.items())))
    if isinstance(value, list):
        return ("array", tuple(_canonical(v) for v in value))
    return (type(value).__name__, value)


def _invalid(code: ErrorCode, message: str, file: Path, line: int = 1) -> SnapshotInvalid:
    return SnapshotInvalid([Problem(code, message, file, line)])
