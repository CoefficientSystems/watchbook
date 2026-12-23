"""The Kaggle adapter, replaying Kaggle's recorded answers (tests/fixtures/sources/record.py)."""

import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources.kaggle import Kaggle

FIXTURES = Path(__file__).parent / "fixtures" / "sources" / "kaggle"
KEY = "kaggle-key-not-real"


def recorded(page: int = 1) -> list[dict[str, Any]]:
    name = "titanic.json" if page == 1 else f"titanic-{page}.json"
    return json.loads((FIXTURES / name).read_text())


def answering(
    *pages: Any, status: int = 200, limit: int = 25, credentials: tuple[str, str] | None = None
) -> tuple[Kaggle, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, json=pages[len(asked) - 1] if pages else [])

    username, key = credentials or (None, None)
    return Kaggle(username, key, limit=limit, transport=httpx.MockTransport(serve)), asked


def test_each_dataset_is_found_with_its_ref_and_licence() -> None:
    adapter, asked = answering(recorded(1), recorded(2))

    found = list(adapter.search("titanic", None))

    assert len(found) == 25  # all of the first page of 20, and five of the second
    first = found[0]
    assert first.url == (
        "https://www.kaggle.com/datasets/alexandreross/familysize-isalone-e-fareperperson"
    )
    assert dict(first.external_ids) == {
        "kaggle": "alexandreross/familysize-isalone-e-fareperperson"
    }
    assert (first.date, first.licence) == ("2026-12-10", "CC0: Public Domain")
    assert first.snippet is not None and first.snippet.startswith("Titanic limpo")
    # Kaggle's own names; Unknown, for a dataset whose owner gave none, is no licence.
    licences = {f.licence for f in found}
    assert "Unknown" not in licences and None in licences
    assert [dict(r.url.params) for r in asked] == [
        {"search": "titanic", "sortBy": "published", "page": "1"},
        {"search": "titanic", "sortBy": "published", "page": "2"},
    ]


def test_paging_stops_at_the_first_dataset_updated_before_since() -> None:
    adapter, asked = answering(recorded(1), recorded(2), limit=100)

    found = list(adapter.search("titanic", datetime(2026, 12, 7, tzinfo=UTC)))

    assert [f.date for f in found] == ["2026-12-10", "2026-12-09", "2026-12-07", "2026-12-07"]
    assert len(asked) == 1


def test_a_search_stopped_by_since_still_keeps_to_its_limit() -> None:
    adapter, _ = answering(recorded(1), limit=2)

    found = list(adapter.search("titanic", datetime(2026, 12, 7, tzinfo=UTC)))

    assert [f.date for f in found] == ["2026-12-10", "2026-12-09"]


def test_a_dataset_with_no_date_fails_the_search_rather_than_ending_it() -> None:
    undated = recorded(1)[:2]
    del undated[1]["lastUpdated"]
    adapter, _ = answering(undated, limit=100)

    with pytest.raises(SearchFailed, match="no 'lastUpdated'"):
        list(adapter.search("titanic", datetime(2026, 12, 7, tzinfo=UTC)))


def test_credentials_go_in_a_basic_authorization_header_and_nowhere_else() -> None:
    adapter, asked = answering(recorded(1), credentials=("someone", KEY), limit=5)

    found = list(adapter.search("titanic", None))

    expected = base64.b64encode(f"someone:{KEY}".encode()).decode()
    assert asked[0].headers["authorization"] == f"Basic {expected}"
    assert KEY not in str(asked[0].url) and KEY not in repr(adapter)
    assert all(KEY not in json.dumps(f.payload) for f in found)


def test_without_credentials_it_sends_no_authorization() -> None:
    adapter, asked = answering(recorded(1), limit=5)

    list(adapter.search("titanic", None))

    assert "authorization" not in asked[0].headers


@pytest.mark.parametrize(("username", "key"), [("someone", None), (None, KEY)])
def test_credentials_are_both_or_neither(username: str | None, key: str | None) -> None:
    with pytest.raises(ValueError, match="give both"):
        Kaggle(username, key)


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, {}, "Kaggle refused the credentials"),
        (
            400,
            {"message": "Unrecognized DatasetSortBy"},
            r"Kaggle refused the query \(400\): Unrecognized",
        ),
        (503, {}, "Kaggle answered 503"),
        (200, {"datasets": []}, "isn't a list of datasets"),
    ],
    ids=["bad-credentials", "bad-query", "down", "not-a-list"],
)
def test_a_source_that_cant_be_searched_fails_the_search(
    status: int, body: Any, message: str
) -> None:
    adapter, _ = answering(body, status=status, credentials=("someone", KEY))

    with pytest.raises(SearchFailed, match=message) as failed:
        list(adapter.search("titanic", None))

    assert KEY not in str(failed.value)
