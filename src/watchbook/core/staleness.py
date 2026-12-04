"""Whether a pending proposal still applies to the register as it is now (ADR 8).

Staleness is per field. A set proposal is stale only when its record has moved
on since it was made *and* its field no longer holds the value the proposal
expected to replace, or the record has been retired: an edit to another field
leaves it valid. A retire or unretire proposal is stale when its record has
moved on at all, and a create proposal when its ID has been taken (ADR 8, and
ADR 15 for unretire).

When a set proposal's field has meanwhile come to hold the proposed value, the
proposal isn't stale but ``already``: there is nothing left to do.
"""

from typing import Literal

from watchbook.core.values import same_value
from watchbook.store import Proposal, Store

Verdict = Literal["current", "stale", "already"]


def judge(store: Store, proposal: Proposal) -> tuple[Verdict, str]:
    """Whether ``proposal`` is current, stale or already done, and why, in words."""
    match proposal.kind:
        case "create":
            assert proposal.rid is not None
            if store.get(proposal.rid) is not None:
                return "stale", f"the ID {proposal.rid} has been taken since this was proposed"
            return "current", ""
        case "retire":
            assert proposal.rid is not None
            record = store.get(proposal.rid)
            if record is None:
                return "stale", f"{proposal.rid} no longer exists"
            if record.retired_at is not None:
                return "already", f"{proposal.rid} is already retired"
            if record.version != proposal.record_version:
                return "stale", f"{proposal.rid} has changed since this was proposed"
            return "current", ""
        case "unretire":
            assert proposal.rid is not None
            record = store.get(proposal.rid)
            if record is None:
                return "stale", f"{proposal.rid} no longer exists"
            if record.retired_at is None:
                return "already", f"{proposal.rid} isn't retired"
            if record.version != proposal.record_version:
                return "stale", f"{proposal.rid} has changed since this was proposed"
            return "current", ""
        case "set":
            assert proposal.rid is not None and proposal.field is not None
            record = store.get(proposal.rid)
            if record is None:
                return "stale", f"{proposal.rid} no longer exists"
            if record.retired_at is not None:
                return "stale", f"{proposal.rid} has been retired since this was proposed"
            if record.version == proposal.record_version:
                return "current", ""
            now = record.data.get(proposal.field)
            if same_value(now, proposal.current_value):
                return "current", ""
            if same_value(now, proposal.value):
                return "already", f"{proposal.rid}.{proposal.field} already holds this value"
            return "stale", (
                f"{proposal.rid}.{proposal.field} has changed since this was proposed: "
                f"it was {proposal.current_value!r} and is now {now!r}"
            )
