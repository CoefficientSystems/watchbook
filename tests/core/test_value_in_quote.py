"""Bulk eligibility needs a short, closed value to appear in its quote (ADR 10)."""

import httpx
import pytest

from watchbook.cli.review import _bulk_lines  # pyright: ignore[reportPrivateUsage]
from watchbook.core.policy import plan, why_not_eligible
from watchbook.core.proposals import Draft, Evidence, propose
from watchbook.core.register import Register
from watchbook.store import Proposal

PAGE = (
    "Flask has native support for async views. It is released under the MIT License. "
    "Version 0.1 came out on 16 April 2010. Full name ISC License. Short identifier ISC here."
)
URL = "https://pages.example/notes"
MISSING = "its quote doesn't mention the value it gives"


@pytest.fixture(autouse=True)
def notes(register: Register) -> None:
    register.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/plain"}, content=PAGE.encode()
        )
    )


def set_with(register: Register, rid: str, field: str, value: object, quote: str) -> Proposal:
    draft = Draft(kind="set", rid=rid, field=field, value=value, evidence=Evidence(URL, quote))
    return propose(register, draft)


def test_an_enum_value_in_its_quote_is_eligible(register: Register) -> None:
    proposal = set_with(
        register, "F001", "async_support", "native", "Flask has native support for async views."
    )

    assert why_not_eligible(register, proposal) == []


def test_an_enum_value_missing_from_its_quote_needs_a_person(register: Register) -> None:
    proposal = set_with(
        register, "F002", "async_support", "none", "Flask has native support for async views."
    )

    assert proposal.quote_check["result"] == "verified"
    assert why_not_eligible(register, proposal) == [f"{MISSING} async_support"]


def test_a_link_is_found_by_its_target_name(register: Register) -> None:
    licence = register.store.get("L002")
    assert licence is not None
    assert licence.data["name"] in PAGE

    proposal = set_with(
        register, "F003", "licence", "L002", "It is released under the MIT License."
    )
    elsewhere = set_with(
        register, "F004", "licence", "L001", "It is released under the MIT License."
    )

    assert why_not_eligible(register, proposal) == []
    assert why_not_eligible(register, elsewhere) == [f"{MISSING} licence"]


def test_a_written_date_is_found(register: Register) -> None:
    right = set_with(
        register,
        "F002",
        "first_pypi_release",
        "2010-04-16",
        "Version 0.1 came out on 16 April 2010.",
    )
    wrong = set_with(
        register,
        "F001",
        "first_pypi_release",
        "2010-04-17",
        "Version 0.1 came out on 16 April 2010.",
    )

    assert why_not_eligible(register, right) == []
    assert why_not_eligible(register, wrong) == [f"{MISSING} first_pypi_release"]


def test_free_text_isnt_checked(register: Register) -> None:
    proposal = set_with(
        register,
        "F005",
        "summary",
        "Something the quote never says.",
        "Flask has native support for async views.",
    )

    assert why_not_eligible(register, proposal) == []


def test_a_create_is_checked_field_by_field_and_listed_with_its_fields(register: Register) -> None:
    draft = Draft(
        kind="create",
        table="licences",
        fields={"name": "ISC License", "spdx_id": "ISC", "permissive": True},
        evidence_by_field={
            "name": Evidence(URL, "Full name ISC License."),
            "spdx_id": Evidence(URL, "Short identifier ISC here."),
        },
    )

    proposal = propose(register, draft)

    # name and spdx_id are text fields, so no value is looked for in their quotes;
    # a create still needs a person until it can be undone.
    assert why_not_eligible(register, proposal) == ["a new record is decided one by one"]
    assert _bulk_lines(proposal) == [
        f"  #{proposal.id} create {proposal.rid} in licences [verified] pending",
        "      name: ISC License",
        "      spdx_id: ISC",
        "      permissive: True",
        '      name quote: "Full name ISC License."',
        '      spdx_id quote: "Short identifier ISC here."',
    ]


def test_a_retire_with_a_verified_quote_still_needs_a_person(register: Register) -> None:
    draft = Draft(kind="retire", rid="R0010", evidence=Evidence(URL, "Full name ISC License."))

    proposal = propose(register, draft)

    assert proposal.quote_check["result"] == "verified"
    assert why_not_eligible(register, proposal) == [
        "a retire has no value to look for in its quote, so a person decides"
    ]
    assert proposal.id not in plan(register, rate=0, seed=1).eligible
