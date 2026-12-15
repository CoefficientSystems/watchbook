"""Core services: validation, lint, proposals, the inbox, history and the bulk-accept plan.

Everything exported here is safe for agent surfaces: it reads, or adds
proposals. Deciding on proposals (accept, reject, bulk accept) is a person's
job and lives in ``watchbook.core.decide``, which this package doesn't import,
and ``apply_change``, the one record write, in ``watchbook.core.apply`` (ADR 5).
"""

from watchbook.core.filters import check_where, find_records
from watchbook.core.history import Entry, history
from watchbook.core.inbox import FromCandidate, dismiss_candidate, propose_from_candidate
from watchbook.core.links import Link, linking_to
from watchbook.core.lint import lint_register
from watchbook.core.policy import Plan, SpotCheckReport, plan, spot_check_report, why_not_eligible
from watchbook.core.proposals import (
    Draft,
    Evidence,
    Recheck,
    draft_from_json,
    next_id,
    parse_value,
    propose,
    propose_many,
    recheck,
    shown_confidence,
)
from watchbook.core.refused import STORE_ERROR_CODES, Problem, Refused, store_error_code
from watchbook.core.register import Register
from watchbook.core.undo import propose_undo
from watchbook.core.validate import (
    RecordReader,
    Violation,
    check_value,
    errors,
    has_value,
    validate_record,
    validate_records,
)

__all__ = [
    "STORE_ERROR_CODES",
    "Draft",
    "Entry",
    "Evidence",
    "FromCandidate",
    "Link",
    "Plan",
    "Problem",
    "Recheck",
    "RecordReader",
    "Refused",
    "Register",
    "SpotCheckReport",
    "Violation",
    "check_value",
    "check_where",
    "dismiss_candidate",
    "draft_from_json",
    "errors",
    "find_records",
    "has_value",
    "history",
    "linking_to",
    "lint_register",
    "next_id",
    "parse_value",
    "plan",
    "propose",
    "propose_from_candidate",
    "propose_many",
    "propose_undo",
    "recheck",
    "shown_confidence",
    "spot_check_report",
    "store_error_code",
    "validate_record",
    "validate_records",
    "why_not_eligible",
]
