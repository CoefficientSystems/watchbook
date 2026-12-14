"""The Google News adapter, replaying a recorded search (tests/fixtures/sources/record.py)."""

from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources import googlenews as googlenews_module
from watchbook.sources import http as source_http
from watchbook.sources.googlenews import GoogleNews

RECORDED = Path(__file__).parent / "fixtures" / "sources" / "googlenews" / "deepfake.xml"


def answering(
    body: bytes | None = None, status: int = 200, **settings: object
) -> tuple[GoogleNews, list[httpx.Request]]:
    asked: list[httpx.Request] = []
    content = RECORDED.read_bytes() if body is None else body

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, content=content)

    return GoogleNews(transport=httpx.MockTransport(serve), **settings), asked  # pyright: ignore[reportArgumentType]


def test_each_story_is_found_with_its_publisher_and_without_its_suffix() -> None:
    adapter, asked = answering()

    found = list(adapter.search("deepfake", None))

    assert len(found) == 100
    dates = [f.date or "" for f in found]
    assert dates == sorted(dates, reverse=True)  # newest first
    first = found[0]
    # Google ends the title with " - 94.7 WCSX"; the snippet names the publisher instead.
    assert first.title.startswith("Oakland County Brings First Deepfake")
    assert not first.title.endswith("94.7 WCSX")
    assert first.snippet == "94.7 WCSX (https://wcsx.com)"
    assert first.url.startswith("https://news.google.com/rss/articles/")
    assert first.external_ids["googlenews"] in first.url
    [request] = asked
    assert dict(request.url.params) == {"q": "deepfake", "hl": "en-GB", "gl": "GB", "ceid": "GB:en"}


def test_editions_fan_out_and_the_same_story_is_kept_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paused: list[float] = []
    monkeypatch.setattr(source_http, "_sleep", paused.append)
    adapter, asked = answering(editions=("GB:en", "US:en", "BR:pt-419"))

    found = list(adapter.search("deepfake", None))

    assert paused == [1, 1]  # between the requests, not before the first

    assert [(r.url.params["hl"], r.url.params["ceid"]) for r in asked] == [
        ("en-GB", "GB:en"),
        ("en-US", "US:en"),
        ("pt-419", "BR:pt-419"),
    ]
    assert len(found) == 100  # every edition answered with the same stories


def test_since_fans_out_across_date_slices_and_leaves_out_older_stories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(googlenews_module, "_today", lambda: date(2026, 12, 10))
    monkeypatch.setattr(source_http, "_sleep", lambda seconds: None)
    adapter, asked = answering(slice_days=2)

    found = list(adapter.search("deepfake", datetime(2026, 12, 6, 12, 0, tzinfo=UTC)))

    assert [r.url.params["q"] for r in asked] == [
        "deepfake after:2026-12-05 before:2026-12-08",
        "deepfake after:2026-12-07 before:2026-12-10",
        "deepfake after:2026-12-09 before:2026-12-12",
    ]
    assert found and all((f.date or "") >= "2026-12-06" for f in found)


def test_one_edition_can_be_given_as_a_string() -> None:
    adapter, asked = answering(editions="US:en")

    list(adapter.search("deepfake", None))

    assert adapter.editions == ("US:en",)
    assert [r.url.params["ceid"] for r in asked] == ["US:en"]


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"editions": ()}, "at least one edition"),
        ({"editions": ("en-GB",)}, "isn't an edition"),
        ({"slice_days": 0}, "slice_days must be at least 1"),
    ],
    ids=["no-editions", "bad-edition", "no-slice"],
)
def test_settings_that_cant_work_are_refused(settings: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        GoogleNews(**settings)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [(503, b"", "Google News answered 503"), (200, b"<html>consent", "isn't a feed it can read")],
    ids=["down", "not-a-feed"],
)
def test_a_search_google_news_cant_answer_fails(status: int, body: bytes, message: str) -> None:
    adapter, _ = answering(body, status)

    with pytest.raises(SearchFailed, match=message):
        list(adapter.search("deepfake", None))
