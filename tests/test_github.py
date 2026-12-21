"""The GitHub adapter, replaying GitHub's recorded answer (tests/fixtures/sources/record.py)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources.github import GitHub

RECORDED = Path(__file__).parent / "fixtures" / "sources" / "github" / "frameworks.json"
QUERY = "python web framework stars:>5000"
TOKEN = "test-token-not-real"


def recorded() -> dict[str, Any]:
    return json.loads(RECORDED.read_text())


def answering(
    *pages: dict[str, Any], status: int = 200, token: str | None = None, limit: int = 6
) -> tuple[GitHub, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, json=pages[len(asked) - 1] if pages else {})

    return GitHub(token, limit=limit, transport=httpx.MockTransport(serve)), asked


def test_each_repository_is_found_with_its_name_and_licence() -> None:
    adapter, asked = answering(recorded())

    found = list(adapter.search(QUERY, None))

    assert [f.title for f in found] == [
        "encode/django-rest-framework",
        "pallets/flask",
        "django/django",
        "scrapy/scrapy",
        "reflex-dev/reflex",
        "frappe/frappe",
    ]
    flask = found[1]
    assert flask.url == "https://github.com/pallets/flask"
    assert dict(flask.external_ids) == {"github": "pallets/flask"}
    assert (flask.date, flask.licence) == ("2010-04-06", "BSD-3-Clause")
    assert flask.snippet is not None and "Python" in flask.snippet
    # An SPDX ID where GitHub knows one; its name ("Other") for a file it can't identify.
    assert [f.licence for f in found] == [
        "Other",
        "BSD-3-Clause",
        "BSD-3-Clause",
        "BSD-3-Clause",
        "Apache-2.0",
        "MIT",
    ]
    [request] = asked
    assert dict(request.url.params) == {"q": QUERY, "per_page": "6", "page": "1"}
    assert request.headers["x-github-api-version"] == "2022-11-28"


def test_since_becomes_a_created_qualifier_in_utc() -> None:
    adapter, asked = answering(recorded())
    since = datetime(2026, 11, 1, 0, 30, tzinfo=timezone(timedelta(hours=1)))

    list(adapter.search(QUERY, since))

    assert asked[0].url.params["q"] == f"{QUERY} created:>=2026-10-31"


def test_a_search_pages_through_up_to_its_limit() -> None:
    repository = recorded()["items"][1]
    many = [{**repository, "full_name": f"owner/r{n}"} for n in range(150)]
    adapter, asked = answering({"items": many[:100]}, {"items": many[100:150]}, limit=120)

    found = list(adapter.search(QUERY, None))

    assert [r.url.params["page"] for r in asked] == ["1", "2"]
    assert [f.title for f in found] == [f"owner/r{n}" for n in range(120)]


def test_a_search_stops_at_the_1000_github_gives() -> None:
    repository = recorded()["items"][1]
    pages = [
        {"items": [{**repository, "full_name": f"owner/r{p}-{n}"} for n in range(100)]}
        for p in range(10)
    ]
    adapter, asked = answering(*pages, limit=2000)

    found = list(adapter.search(QUERY, None))

    assert [r.url.params["page"] for r in asked] == [str(p) for p in range(1, 11)]
    assert len(found) == 1000


def test_the_token_goes_in_a_header_and_nowhere_else() -> None:
    adapter, asked = answering(recorded(), token=TOKEN)

    found = list(adapter.search(QUERY, None))

    assert asked[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in str(asked[0].url) and TOKEN not in repr(adapter)
    assert all(TOKEN not in json.dumps(f.payload) for f in found)


def test_without_a_token_it_sends_no_authorization() -> None:
    adapter, asked = answering(recorded(), token=" ")

    list(adapter.search(QUERY, None))

    assert "authorization" not in asked[0].headers


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, {}, "GitHub refused the token"),
        (
            422,
            {"message": "Validation Failed"},
            r"GitHub refused the query \(422\): Validation Failed",
        ),
        (503, {}, "GitHub answered 503"),
        (200, {"total_count": 0}, "isn't a list of repositories"),
    ],
    ids=["bad-token", "bad-query", "down", "not-a-list"],
)
def test_a_source_that_cant_be_searched_fails_the_search(
    status: int, body: dict[str, Any], message: str
) -> None:
    adapter, _ = answering(body, status=status, token=TOKEN)

    with pytest.raises(SearchFailed, match=message) as failed:
        list(adapter.search(QUERY, None))

    assert TOKEN not in str(failed.value)
