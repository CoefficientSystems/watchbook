"""Asking a source politely: waiting out its rate limit, or failing the search."""

from collections.abc import Iterator
from email.utils import parsedate_to_datetime

import httpx
import pytest

from watchbook.sources import SearchFailed
from watchbook.sources import http as source_http

NOW = 1_800_000_000.0  # a Unix time


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """The waits asked for, instead of waiting, with the clock stopped at NOW."""
    waited: list[float] = []
    monkeypatch.setattr(source_http, "_sleep", waited.append)
    monkeypatch.setattr(source_http, "_now", lambda: NOW)
    yield waited


def answers(*responses: httpx.Response) -> tuple[httpx.Client, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return responses[len(asked) - 1]

    return source_http.open_client(httpx.MockTransport(serve)), asked


LIMITED = {
    "retry-after seconds": {"retry-after": "7"},
    "retry-after date": {"retry-after": "Fri, 15 Jan 2027 08:00:07 GMT"},
    "reset time (GitHub)": {"x-ratelimit-reset": str(int(NOW) + 7)},
    "reset seconds (OpenAlex)": {"x-ratelimit-reset": "7"},
    "RateLimit (Hugging Face)": {"ratelimit": '"api";r=0;t=7'},
}


@pytest.mark.parametrize("headers", LIMITED.values(), ids=LIMITED.keys())
def test_a_short_limit_is_waited_out_and_the_request_asked_again(
    waits: list[float], headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    if not headers.get("retry-after", "7").isdigit():  # a date: seven seconds after now
        at = parsedate_to_datetime(headers["retry-after"]).timestamp()
        monkeypatch.setattr(source_http, "_now", lambda: at - 7)
    client, asked = answers(httpx.Response(429, headers=headers), httpx.Response(200))

    response = source_http.get(client, "https://source.example/", source="Source")

    assert response.status_code == 200
    assert len(asked) == 2
    assert waits == [7.0]


def test_github_spending_its_limit_answers_403_and_is_waited_out(waits: list[float]) -> None:
    spent = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW) + 30)}
    client, _ = answers(httpx.Response(403, headers=spent), httpx.Response(200))

    assert source_http.get(client, "https://api.github.com/", source="GitHub").status_code == 200
    assert waits == [30.0]


def test_a_403_that_isnt_a_limit_is_the_adapters_to_judge(waits: list[float]) -> None:
    client, asked = answers(httpx.Response(403, headers={"x-ratelimit-remaining": "12"}))

    assert source_http.get(client, "https://source.example/", source="Source").status_code == 403
    assert (len(asked), waits) == (1, [])


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({"retry-after": "600"}, r"Source is limiting requests \(429\); try again in 600 seconds"),
        ({}, r"Source is limiting requests \(429\); try again later; get a key"),
    ],
    ids=["too-long", "unsaid"],
)
def test_a_limit_too_long_or_unsaid_fails_the_search_at_once(
    waits: list[float], headers: dict[str, str], message: str
) -> None:
    client, asked = answers(httpx.Response(429, headers=headers))

    with pytest.raises(SearchFailed, match=message):
        source_http.get(client, "https://source.example/", source="Source", hint="; get a key")
    assert (len(asked), waits) == (1, [])


def test_a_source_still_limiting_after_every_attempt_fails_the_search(waits: list[float]) -> None:
    limited = httpx.Response(429, headers={"retry-after": "5"})
    client, asked = answers(*[limited] * source_http.ATTEMPTS)

    with pytest.raises(SearchFailed, match="try again in 5 seconds"):
        source_http.get(client, "https://source.example/", source="Source")
    assert len(asked) == source_http.ATTEMPTS
    assert waits == [5.0] * (source_http.ATTEMPTS - 1)


def test_an_unreachable_source_fails_the_search(waits: list[float]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    client = source_http.open_client(httpx.MockTransport(refuse))

    with pytest.raises(SearchFailed, match="Source couldn't be reached: no route"):
        source_http.get(client, "https://source.example/", source="Source")


def test_the_client_names_watchbook() -> None:
    client, asked = answers(httpx.Response(200))

    source_http.get(client, "https://source.example/", source="Source")

    assert asked[0].headers["user-agent"].startswith("watchbook/")
