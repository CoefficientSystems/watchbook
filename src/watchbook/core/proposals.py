"""Proposing changes: set a field, create a record or retire one (ADR 5).

Everything here is safe for agents: it only adds proposals. Accepting one is a
person's decision and lives in watchbook.core.decide, which agent surfaces
never import.

A proposal is checked before it is stored, so an agent learns at once what is
wrong: the target must exist, the value must be valid against the schema, and a
``checkable`` field needs evidence, a source URL and a verbatim quote of at
least 16 characters. The quote check then fetches the page (ADR 6); its result
is kept on the proposal whatever it is, since a person may still accept a
proposal whose quote didn't verify.

Pages are fetched before anything is written, so a slow page never holds the
store's write lock.
"""

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any, Literal, get_args

from watchbook.core.links import refuse_if_linked
from watchbook.core.refused import Problem, Refused
from watchbook.core.register import Register
from watchbook.core.validate import errors, validate_record
from watchbook.core.values import has_value, same_value, without_empty
from watchbook.evidence import (
    NOT_REQUIRED,
    QuoteCheck,
    QuoteChecker,
    QuoteResult,
    normalise_url,
    quote_problem,
    url_problem,
)
from watchbook.schema.models import did_you_mean
from watchbook.store import Proposal, retry_busy
from watchbook.store.interface import JSON, Confidence, Origin, ProposalKind

CONFIDENCES: tuple[Confidence, ...] = get_args(Confidence)
# The kinds a proposer may give. An unretire is only ever an undo (ADR 15).
DraftKind = Literal["set", "create", "retire"]
KINDS: tuple[DraftKind, ...] = get_args(DraftKind)


@dataclass(frozen=True)
class Evidence:
    """A source URL and a quote copied word for word from it."""

    url: str
    quote: str
    title: str | None = None

    def as_json(self) -> dict[str, str]:
        found = {"url": self.url, "quote": self.quote}
        if self.title:
            found["title"] = self.title
        return found


@dataclass(frozen=True)
class Draft:
    """A proposal as a proposer gives it, before the engine checks and stores it.

    A ``set`` names ``rid``, ``field`` and ``value``, with one ``evidence``; a
    ``create`` names ``table`` and ``fields`` (and may name ``rid``), with
    ``evidence_by_field``; a ``retire`` names ``rid``, with one ``evidence``.
    This is also the shape of one line of ``propose --jsonl``, whose
    ``evidence`` key holds either form.
    """

    kind: DraftKind
    rid: str | None = None
    table: str | None = None
    field: str | None = None
    value: JSON = None
    fields: Mapping[str, JSON] | None = None
    evidence: Evidence | None = None
    evidence_by_field: Mapping[str, Evidence] | None = None
    confidence: Confidence | None = None
    reason: str = ""
    run: str | None = None
    note: str = ""
    proposer_meta: Mapping[str, JSON] = dataclass_field(default_factory=dict[str, JSON])


@dataclass(frozen=True)
class _Checked:
    """A draft that passed every check, ready to have its quotes checked and be stored."""

    draft: Draft
    table: str
    rid: str | None
    record_version: int | None
    current_value: JSON
    value: JSON
    fields: dict[str, JSON] | None
    evidence: dict[str, Evidence]  # by field; a set's or retire's under its field or ""
    already: bool


# Reading drafts from JSON

_DRAFT_KEYS = {
    "kind",
    "rid",
    "table",
    "field",
    "value",
    "fields",
    "evidence",
    "confidence",
    "reason",
    "run",
    "note",
    "proposer_meta",
}


def draft_from_json(data: object) -> Draft:
    """A Draft from one JSON object, such as a line of ``propose --jsonl``. Raises Refused."""

    def invalid(message: str) -> Refused:
        return Refused.one("proposal.invalid", message)

    if not isinstance(data, Mapping):
        raise invalid("a proposal is a JSON object")
    data = dict(data)
    unknown = sorted(set(data) - _DRAFT_KEYS)
    if unknown:
        hint = did_you_mean(unknown[0], _DRAFT_KEYS)
        raise invalid(
            f"unknown key {unknown[0]!r}{hint}; keys are: {', '.join(sorted(_DRAFT_KEYS))}"
        )
    kind = data.get("kind")
    if kind == "unretire":
        raise invalid(
            "only an undo proposes an unretire: run `watchbook undo` on the accepted retire"
        )
    if kind not in KINDS:
        raise invalid(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    for key in ("rid", "table", "field", "reason", "run", "note"):
        if data.get(key) is not None and not isinstance(data[key], str):
            raise invalid(f"{key} must be text")
    confidence = data.get("confidence")
    if confidence is not None and confidence not in CONFIDENCES:
        raise invalid(f"confidence must be one of {', '.join(CONFIDENCES)}, not {confidence!r}")
    meta = data.get("proposer_meta") or {}
    if not isinstance(meta, Mapping):
        raise invalid("proposer_meta must be an object")
    fields = data.get("fields")
    if fields is not None and not isinstance(fields, Mapping):
        raise invalid("fields must be an object of field names and values")
    raw = data.get("evidence")
    return Draft(
        kind=kind,
        rid=data.get("rid"),
        table=data.get("table"),
        field=data.get("field"),
        value=data.get("value"),
        fields=fields,
        evidence=None if kind == "create" or raw is None else _one_evidence(raw, None),
        evidence_by_field=_evidence_by_field(raw) if kind == "create" else None,
        confidence=confidence,
        reason=data.get("reason") or "",
        run=data.get("run"),
        note=data.get("note") or "",
        proposer_meta=meta,
    )


def _evidence_by_field(data: object) -> dict[str, Evidence] | None:
    """A create's evidence: always an object of field names, each with url and quote.

    Read per field even when a field is called ``url`` or ``quote``.
    """
    if data is None:
        return None
    if not isinstance(data, Mapping):
        raise Refused.one(
            "proposal.invalid",
            "a create's evidence must be an object of field names, each with url and quote",
        )
    return {str(name): _one_evidence(item, str(name)) for name, item in data.items()}


def _one_evidence(data: object, name: str | None) -> Evidence:
    where = f"evidence for {name}" if name else "evidence"
    if not isinstance(data, Mapping):
        raise Refused.one("proposal.invalid", f"{where} must be an object with url and quote")
    unknown = sorted(set(data) - {"url", "quote", "title"})
    if unknown:
        raise Refused.one(
            "proposal.invalid",
            f"{where} has an unknown key {unknown[0]!r}; keys are url, quote, title",
        )
    url, quote, title = data.get("url", ""), data.get("quote", ""), data.get("title")
    for key, value in (("url", url), ("quote", quote), ("title", title)):
        if value is not None and not isinstance(value, str):
            raise Refused.one("proposal.invalid", f"{where} has a {key} that isn't text")
    assert isinstance(url, str) and isinstance(quote, str)
    return Evidence(url=url, quote=quote, title=title if isinstance(title, str) else None)


# Proposing


def propose(
    register: Register,
    draft: Draft,
    *,
    origin: Origin = "cli",
    checker: QuoteChecker | None = None,
    dry_run: bool = False,
) -> Proposal:
    """Check ``draft``, check its quotes, and store it as a proposal. Raises Refused.

    The proposal is ``pending``, or ``already`` when the record already holds
    the value and no evidence came with it (or, for a retire, the record is
    already retired). Pass ``checker`` to share fetches across several calls.
    With ``dry_run``, every check runs and nothing is kept.
    """
    return propose_many(register, [draft], origin=origin, checker=checker, dry_run=dry_run)[0]


def propose_many(
    register: Register,
    drafts: Sequence[Draft],
    *,
    origin: Origin = "cli",
    checker: QuoteChecker | None = None,
    dry_run: bool = False,
) -> list[Proposal]:
    """Propose every draft, or none. Raises Refused listing every bad draft.

    Problems carry the draft's position as ``line``, counting from 1, when
    there is more than one draft. Each page is fetched once, however many
    drafts cite it; the proposals are stored in one transaction. With
    ``dry_run``, every check and quote check runs and the proposals are
    returned as they would be stored, but the transaction is rolled back, so
    nothing is kept, not even page text. Their IDs and creation times were
    never kept and the next proposal may reuse them, so show them with
    ``dry_run_proposal_json``.
    """
    return _propose_then(register, drafts, origin=origin, checker=checker, dry_run=dry_run)


def _propose_then(
    register: Register,
    drafts: Sequence[Draft],
    *,
    origin: Origin,
    checker: QuoteChecker | None = None,
    dry_run: bool = False,
    then: Callable[[list[Proposal]], None] | None = None,
) -> list[Proposal]:
    """``propose_many``, running ``then`` in the transaction that stores the proposals.

    ``then`` is for a write that must happen with them or not at all: if it
    raises, nothing is kept, and it runs again if the transaction is retried. In
    a dry run it runs too, and is rolled back with the rest. Private, as it lets a
    caller write anything: only the inbox's triage uses it (core/inbox.py), and
    what ``watchbook.core`` exports stays safe for agents (ADR 5).
    """
    checked: list[_Checked] = []
    problems: list[Problem] = []
    for line, draft in enumerate(drafts, start=1):
        try:
            checked.append(_check(register, draft, checked))
        except Refused as refused:
            problems += (refused.at_line(line) if len(drafts) > 1 else refused).problems
    if problems:
        raise Refused(problems)
    if checker is None:
        with register.quote_checker() as own:
            return _check_and_store(register, checked, origin, own, dry_run, then)
    return _check_and_store(register, checked, origin, checker, dry_run, then)


def _check_and_store(
    register: Register,
    checked: list["_Checked"],
    origin: Origin,
    checker: QuoteChecker,
    dry_run: bool,
    then: Callable[[list[Proposal]], None] | None = None,
) -> list[Proposal]:
    """Fetch every cited page (in parallel, before any write lock), then store the batch."""
    checker.prefetch(e.url for c in checked for e in c.evidence.values())
    results = [_quote_checks(c.draft.kind, c.evidence, checker) for c in checked]

    def store_all() -> list[Proposal]:
        try:
            with register.store.transaction():
                if not dry_run:
                    checker.store_texts()
                made = [
                    _store(register, c, result, origin, checked)
                    for c, result in zip(checked, results, strict=True)
                ]
                if then is not None:
                    then(made)
                if dry_run:
                    raise _DryRun(made)
                return made
        except _DryRun as rolled_back:
            return rolled_back.made

    return retry_busy(store_all)


class _DryRun(Exception):
    """Raised to roll a dry run's transaction back, carrying what it would have stored."""

    def __init__(self, made: list[Proposal]) -> None:
        self.made = made


def _check(register: Register, draft: Draft, earlier: Iterable[_Checked]) -> _Checked:
    match draft.kind:
        case "set":
            return _check_set(register, draft)
        case "create":
            return _check_create(register, draft, earlier)
        case "retire":
            return _check_retire(register, draft)


def _target(register: Register, draft: Draft) -> tuple[str, Any]:
    """The table and record a set or retire names. Raises Refused."""
    if not draft.rid:
        raise Refused.one("proposal.invalid", f"a {draft.kind} proposal needs a rid")
    record = register.store.get(draft.rid)
    if record is None:
        raise Refused.one("record.not_found", f"there is no record {draft.rid}", draft.rid)
    if draft.table is not None and draft.table != record.table:
        message = f"{draft.rid} is in table {record.table!r}, not {draft.table!r}"
        raise Refused.one("proposal.invalid", message, draft.rid)
    return record.table, record


def _check_set(register: Register, draft: Draft) -> _Checked:
    table, record = _target(register, draft)
    rid = record.rid
    if record.retired_at is not None:
        message = f"{rid} is retired; propose a new record instead"
        raise Refused.one("record.retired", message, rid)
    if not draft.field:
        raise Refused.one("proposal.invalid", "a set proposal needs a field", rid)
    if draft.fields is not None:
        raise Refused.one("proposal.invalid", "a set proposal has field and value, not fields", rid)
    name = draft.field
    spec = register.schema.tables[table].fields.get(name)
    if spec is None:
        message = f"{table} has no field {name!r}" + did_you_mean(
            name, register.schema.tables[table].fields
        )
        raise Refused.one("record.unknown_field", message, rid, name)
    if spec.derived:
        message = f"{name} is derived, so it can't be proposed"
        raise Refused.one("record.derived", message, rid, name)
    value = draft.value if has_value(draft.value) else None
    data = without_empty({**record.data, name: value})
    found = [
        v
        for v in errors(validate_record(register.schema, table, rid, data, register.store))
        if v.field == name
    ]
    if found:
        raise Refused.from_violations(found)
    if draft.evidence_by_field is not None:
        message = "a set proposal's evidence is one url and quote"
        raise Refused.one("proposal.invalid", message, rid, name)
    given = {} if draft.evidence is None else {name: draft.evidence}
    evidence = _evidence_for(register, table, rid, {name: value}, given)
    current = record.data.get(name)
    return _Checked(
        draft=draft,
        table=table,
        rid=rid,
        record_version=record.version,
        current_value=current,
        value=value,
        fields=None,
        evidence=evidence,
        already=same_value(current, value) and not evidence,
    )


def _check_create(register: Register, draft: Draft, earlier: Iterable[_Checked]) -> _Checked:
    if not draft.table:
        raise Refused.one("proposal.invalid", "a create proposal needs a table")
    if draft.table not in register.schema.tables:
        tables = register.schema.tables
        hint = did_you_mean(draft.table, tables)
        message = f"no table {draft.table!r}{hint}; tables are: {', '.join(tables)}"
        raise Refused.one("schema.unknown_table", message)
    if draft.field is not None or draft.value is not None:
        raise Refused.one("proposal.invalid", "a create proposal has fields, not field and value")
    table = draft.table
    fields = without_empty(dict(draft.fields or {}))
    if draft.rid is not None:
        rid = draft.rid
        if register.schema.table_for_id(rid) != table:
            pattern = register.schema.tables[table].id_pattern
            raise Refused.one(
                "record.id", f"ID {rid!r} doesn't fit table {table!r}'s ID pattern {pattern!r}", rid
            )
        if register.store.get(rid) is not None or rid in _create_ids(register, earlier):
            raise Refused.one("record.id", f"ID {rid} is already taken", rid)
    else:
        rid = next_id(register, table, earlier)
    found = errors(validate_record(register.schema, table, rid, fields, register.store))
    if found:
        raise Refused.from_violations(found)
    if draft.evidence is not None:
        message = (
            "a create proposal's evidence is an object of field names, each with url and quote"
        )
        raise Refused.one("proposal.invalid", message, rid)
    evidence = _evidence_for(register, table, rid, fields, draft.evidence_by_field or {})
    return _Checked(
        draft=draft,
        table=table,
        rid=draft.rid,  # None: the ID is given out when the proposal is stored
        record_version=None,
        current_value=None,
        value=None,
        fields=fields,
        evidence=evidence,
        already=False,
    )


def _check_retire(register: Register, draft: Draft) -> _Checked:
    table, record = _target(register, draft)
    if draft.field is not None or draft.value is not None or draft.fields is not None:
        raise Refused.one("proposal.invalid", "a retire proposal names only the rid", record.rid)
    already = record.retired_at is not None
    if not already:
        refuse_if_linked(register, record.rid)
    if draft.evidence_by_field is not None:
        message = "a retire proposal's evidence is one url and quote"
        raise Refused.one("proposal.invalid", message, record.rid)
    evidence: dict[str, Evidence] = {}
    if draft.evidence is not None:
        evidence[""] = _valid_evidence(draft.evidence, record.rid, None)
    return _Checked(
        draft=draft,
        table=table,
        rid=record.rid,
        record_version=record.version,
        current_value=None,
        value=None,
        fields=None,
        evidence=evidence,
        already=already,
    )


def _evidence_for(
    register: Register,
    table: str,
    rid: str,
    values: Mapping[str, JSON],
    by_field: Mapping[str, Evidence],
) -> dict[str, Evidence]:
    """The evidence by field, checked: every checkable field given a value needs some."""
    spec = register.schema.tables[table]
    for name in by_field:
        if name not in values:
            message = f"there is evidence for {name}, but no value for it"
            raise Refused.one("proposal.invalid", message, rid, name)
    problems: list[Problem] = []
    checked: dict[str, Evidence] = {}
    for name, value in values.items():
        evidence = by_field.get(name)
        if evidence is None:
            if spec.fields[name].checkable and has_value(value):
                message = (
                    f"{name} is checkable, so it needs evidence: the url of a page and a quote "
                    "copied word for word from it"
                )
                problems.append(Problem("evidence.missing", message, rid, name))
            continue
        try:
            checked[name] = _valid_evidence(evidence, rid, name)
        except Refused as refused:
            problems += refused.problems
    if problems:
        raise Refused(problems)
    return checked


def _valid_evidence(evidence: Evidence, rid: str, name: str | None) -> Evidence:
    problem = url_problem(evidence.url)
    if problem:
        raise Refused.one("evidence.missing", problem, rid, name)
    problem = quote_problem(evidence.quote)
    if problem:
        code = (
            "evidence.missing" if not str(evidence.quote or "").strip() else "evidence.quote_short"
        )
        raise Refused.one(code, problem, rid, name)
    return Evidence(normalise_url(evidence.url), evidence.quote, evidence.title)


# How much each result counts against a create's overall result: the worst field wins.
_SEVERITY: dict[str, int] = {"verified": 0, "not_found": 1, "pending": 2, "fetch_failed": 3}


def _quote_checks(
    kind: ProposalKind, evidence: Mapping[str, Evidence], checker: QuoteChecker
) -> QuoteCheck:
    """The quote-check result to store: one result, or for a create one per field."""
    results = {name: checker.check(e.url, e.quote) for name, e in evidence.items()}
    if kind != "create":
        return next(iter(results.values()), NOT_REQUIRED)
    if not results:
        return NOT_REQUIRED
    overall: QuoteResult = max((r["result"] for r in results.values()), key=_SEVERITY.__getitem__)
    return QuoteCheck(result=overall, fields=results)


def _store(
    register: Register,
    checked: _Checked,
    quote_check: QuoteCheck,
    origin: Origin,
    batch: Sequence[_Checked],
) -> Proposal:
    draft = checked.draft
    store = register.store
    rid = checked.rid
    if draft.kind == "create" and rid is None:
        # Skip the IDs stored so far and any the batch names for later creates.
        rid = next_id(register, checked.table, batch)
    evidence: JSON = None
    if draft.kind == "create":
        evidence = {name: e.as_json() for name, e in checked.evidence.items()} or None
    elif checked.evidence:
        evidence = next(iter(checked.evidence.values())).as_json()
    proposal = store.add_proposal(
        kind=draft.kind,
        table=checked.table,
        origin=origin,
        rid=rid,
        field=draft.field if draft.kind == "set" else None,
        record_version=checked.record_version,
        current_value=checked.current_value,
        value=checked.value,
        fields=checked.fields,
        run=draft.run,
        confidence=draft.confidence,
        reason=draft.reason,
        evidence=evidence,
        quote_check=quote_check,
        proposer_meta=dict(draft.proposer_meta),
        note=draft.note,
    )
    if checked.already:
        proposal = store.set_proposal_status(proposal.id, "already")
    return proposal


# Rechecking quotes


@dataclass(frozen=True)
class Recheck:
    """One proposal's quote check run again: its result before and after.

    ``timed_out`` is true when some of its pages weren't fetched within the
    batch limit; the earlier result for each of those is kept (field by field
    for a create), so when none was fetched ``after`` equals ``before``.
    """

    proposal: Proposal
    before: str | None
    after: str
    timed_out: bool = False


def recheck(register: Register, proposal_ids: Sequence[int] | None = None) -> list[Recheck]:
    """Run the quote check again for pending proposals with evidence, and store the new results.

    Covers every pending proposal, or those in ``proposal_ids``. Pages are
    fetched again, once each, so a page that has changed or come back gives a
    new result; checks still ``pending`` go first. A proposal whose pages
    aren't fetched within the batch limit keeps its earlier result. Proposals
    with no evidence are left alone.
    """
    store = register.store
    pending = store.list_proposals(status="pending")
    if proposal_ids is not None:
        wanted = set(proposal_ids)
        pending = [p for p in pending if p.id in wanted]
    done: list[Recheck] = []
    with register.quote_checker() as checker:
        work = [(p, _stored_evidence(p)) for p in pending if p.evidence]
        # Unfinished checks first, so that each recheck makes progress on them
        # however many other pages there are to fetch again.
        work.sort(key=lambda item: (_result(item[0]) != "pending", item[0].id))
        checker.prefetch(e.url for _, evidence in work for e in evidence.values())
        for proposal, evidence in work:
            result, timed_out = _keep_earlier(
                _quote_checks(proposal.kind, evidence, checker), proposal.quote_check
            )
            before = _result(proposal)
            if timed_out and result == proposal.quote_check:
                # Nothing was fetched in time: keep the result it has rather than lose it.
                done.append(Recheck(proposal, before, result["result"], timed_out=True))
                continue

            def save(proposal_id: int = proposal.id, result: QuoteCheck = result) -> Proposal:
                with store.transaction():
                    checker.store_texts()
                    return store.set_quote_check(proposal_id, result)

            updated = retry_busy(save)
            done.append(Recheck(updated, before, result["result"], timed_out=timed_out))
    return done


def _keep_earlier(new: QuoteCheck, earlier: QuoteCheck | None) -> tuple[QuoteCheck, bool]:
    """``new`` with each result that came back ``pending`` replaced by its earlier one.

    A page not fetched within the batch limit gives ``pending``, which says
    nothing new, so an earlier finished result is kept in its place; for a
    create this is decided field by field. Also returns whether any was kept.
    """
    if not earlier:
        return new, False
    if "fields" not in new:
        if new["result"] == "pending" and earlier.get("result") not in (None, "pending"):
            return earlier, True
        return new, False
    old_fields = earlier.get("fields", {})
    fields = dict(new["fields"])
    kept = False
    for name, result in fields.items():
        old = old_fields.get(name)
        if result["result"] == "pending" and old and old.get("result") != "pending":
            fields[name] = old
            kept = True
    if not kept:
        return new, False
    if fields == old_fields:
        return earlier, True
    overall: QuoteResult = max((r["result"] for r in fields.values()), key=_SEVERITY.__getitem__)
    return QuoteCheck(result=overall, fields=fields), True


def _result(proposal: Proposal) -> str | None:
    return (proposal.quote_check or {}).get("result")


def _stored_evidence(proposal: Proposal) -> dict[str, Evidence]:
    """A stored proposal's evidence, by field (a set's or retire's under its field or "")."""
    if proposal.kind == "create":
        return {
            name: Evidence(item["url"], item["quote"], item.get("title"))
            for name, item in proposal.evidence.items()
        }
    item = proposal.evidence
    return {proposal.field or "": Evidence(item["url"], item["quote"], item.get("title"))}


# IDs for new records


def next_id(register: Register, table: str, earlier: Iterable[_Checked] = ()) -> str:
    """The next free ID in ``table``: one past the highest used by a record or a create proposal.

    Retired records and every create proposal, whatever its status, count, so
    an ID is never given to two different records.
    """
    spec = register.schema.tables[table]
    prefix = spec.id_prefix
    taken = [record.rid for record in register.store.list_records(table, include_retired=True)]
    taken += _create_ids(register, earlier)
    highest = 0
    for rid in taken:
        digits = rid.removeprefix(prefix)
        if digits != rid and digits.isdigit():
            highest = max(highest, int(digits))
    return f"{prefix}{highest + 1:0{spec.id_width}d}"


def _create_ids(register: Register, earlier: Iterable[_Checked]) -> list[str]:
    proposed = [p.rid for p in register.store.list_proposals() if p.kind == "create" and p.rid]
    return proposed + [c.rid for c in earlier if c.draft.kind == "create" and c.rid]


# Confidence


def shown_confidence(proposal: Proposal) -> Confidence | None:
    """The confidence to show: the proposer's, capped at low when a quote didn't verify.

    Worked out on read (never stored), so a recheck that verifies the quote
    lifts the cap. It is information for the reviewer and never decides anything.
    """
    result = (proposal.quote_check or {}).get("result")
    if result in ("not_found", "fetch_failed", "pending"):
        return "low"
    return proposal.confidence


# Values typed at a command line

_TRUE = {"true", "yes", "y", "1"}
_FALSE = {"false", "no", "n", "0"}


def parse_value(register: Register, table: str, name: str, text: str) -> JSON:
    """A value typed at the command line, in the shape the field stores.

    ``true``/``false`` for a bool, a comma-separated list (or a JSON list) for a
    multienum or multilink, and the text as given otherwise. An empty string
    means no value. A field the table doesn't have gives the text unchanged, for
    validation to report.
    """
    spec = register.schema.tables[table].fields.get(name)
    if text == "" or spec is None:
        return None if text == "" else text
    if spec.type == "bool":
        lowered = text.strip().lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
        return text
    if spec.type in ("multienum", "multilink"):
        stripped = text.strip()
        if stripped.startswith("["):
            try:
                loaded = json.loads(stripped)
            except json.JSONDecodeError:
                return text
            return loaded
        return [item.strip() for item in re.split(r",", stripped) if item.strip()]
    return text
