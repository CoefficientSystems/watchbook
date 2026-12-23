"""The Hugging Face adapters, replaying the Hub's recorded answers (see fixtures/sources)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources.huggingface import HuggingFaceDatasets, HuggingFaceModels

FIXTURES = Path(__file__).parent / "fixtures" / "sources" / "huggingface"
TOKEN = "hf_test_token_not_real"


def recorded(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def answering(
    *pages: list[dict[str, Any]],
    adapter: type[HuggingFaceDatasets | HuggingFaceModels] = HuggingFaceDatasets,
    status: int = 200,
    token: str | None = None,
    limit: int = 5,
) -> tuple[HuggingFaceDatasets | HuggingFaceModels, list[httpx.Request]]:
    """An adapter whose requests get ``pages`` in turn, each but the last linking the next."""
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        n = len(asked)
        more = n < len(pages)
        link = (
            {"link": f'<https://huggingface.co/api/next?cursor=c{n}>; rel="next"'} if more else {}
        )
        return httpx.Response(status, json=pages[n - 1] if pages else {}, headers=link)

    return adapter(token, limit=limit, transport=httpx.MockTransport(serve)), asked


def test_each_dataset_is_found_at_its_hub_page_with_its_kind_in_its_id() -> None:
    adapter, asked = answering(recorded("datasets"))

    found = list(adapter.search("squad", None))

    assert [f.title for f in found] == [
        "isaacbo03/squad-es",
        "RiCoVii/squad-es",
        "clara-rn/squad-es",
        "PauLL17/squad-es",
        "diiamar/squad-es",
    ]
    tagged = found[3]
    assert tagged.url == "https://huggingface.co/datasets/PauLL17/squad-es"
    assert dict(tagged.external_ids) == {"huggingface": "datasets/PauLL17/squad-es"}
    assert (tagged.date, tagged.licence) == ("2026-12-02", "cc-by-4.0")  # from its license: tag
    assert tagged.snippet is not None and tagged.snippet.startswith("SQuAD-es")
    assert found[1].licence is None  # no license: tag
    [request] = asked
    assert request.url.path == "/api/datasets"
    assert dict(request.url.params) == {
        "search": "squad",
        "sort": "createdAt",
        "direction": "-1",
        "limit": "5",
        "full": "true",
    }


def test_a_model_is_found_at_its_hub_page_without_a_kind() -> None:
    adapter, asked = answering(recorded("models"), adapter=HuggingFaceModels, limit=3)

    found = list(adapter.search("whisper", None))

    tagged = found[2]
    assert tagged.url == "https://huggingface.co/johmeijer10/whisper-small-fy-NL-onnx"
    assert dict(tagged.external_ids) == {"huggingface": "johmeijer10/whisper-small-fy-NL-onnx"}
    assert tagged.licence == "apache-2.0"
    assert asked[0].url.path == "/api/models"


def test_a_search_follows_the_next_link_up_to_its_limit() -> None:
    page = recorded("datasets")
    adapter, asked = answering(page, page, page, limit=8)

    found = list(adapter.search("squad", None))

    assert len(asked) == 2
    assert asked[1].url == "https://huggingface.co/api/next?cursor=c1"  # the cursor, as given
    assert len(found) == 8


def test_paging_stops_at_the_first_repository_created_before_since() -> None:
    adapter, asked = answering(recorded("datasets"), recorded("datasets"), limit=50)

    found = list(adapter.search("squad", datetime(2026, 12, 5, tzinfo=UTC)))

    assert [f.title for f in found] == ["isaacbo03/squad-es"]  # 2026-12-09; the next is 12-02
    assert len(asked) == 1


def test_a_search_stopped_by_since_still_keeps_to_its_limit() -> None:
    # The second page passes the limit before reaching a repository older than since.
    older = [*recorded("datasets")[:4], {**recorded("datasets")[4], "createdAt": "2026-11-01"}]
    adapter, _ = answering(recorded("datasets"), older, limit=6)

    found = list(adapter.search("squad", datetime(2026, 12, 2, tzinfo=UTC)))

    assert len(found) == 6


def test_a_repository_with_no_date_fails_the_search_rather_than_ending_it() -> None:
    undated = recorded("datasets")[:2]
    del undated[1]["createdAt"]
    adapter, _ = answering(undated, limit=50)

    with pytest.raises(SearchFailed, match=r"RiCoVii/squad-es.*no 'createdAt'"):
        list(adapter.search("squad", datetime(2026, 12, 5, tzinfo=UTC)))


def test_a_next_link_to_another_host_isnt_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        elsewhere = {"link": '<https://elsewhere.example/api/datasets?cursor=x>; rel="next"'}
        return httpx.Response(200, json=recorded("datasets")[:1], headers=elsewhere)

    adapter = HuggingFaceDatasets(TOKEN, limit=5, transport=httpx.MockTransport(serve))

    found = list(adapter.search("squad", None))

    assert len(found) == 1
    assert [r.url.host for r in asked] == ["huggingface.co"]  # the token never left the Hub


def test_the_token_goes_in_a_header_and_nowhere_else() -> None:
    adapter, asked = answering(recorded("datasets"), token=TOKEN)

    found = list(adapter.search("squad", None))

    assert asked[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in str(asked[0].url) and TOKEN not in repr(adapter)
    assert all(TOKEN not in json.dumps(f.payload) for f in found)


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, [], "Hugging Face refused the token"),
        (503, [], "Hugging Face answered 503"),
        (200, {"error": "no"}, "isn't a list of datasets"),
    ],
    ids=["bad-token", "down", "not-a-list"],
)
def test_a_source_that_cant_be_searched_fails_the_search(
    status: int, body: Any, message: str
) -> None:
    adapter, _ = answering(body, status=status, token=TOKEN)

    with pytest.raises(SearchFailed, match=message) as failed:
        list(adapter.search("squad", None))

    assert TOKEN not in str(failed.value)
