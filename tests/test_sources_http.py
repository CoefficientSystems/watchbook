"""Asking a source: its answer read and judged one way for every adapter, and credentials."""

from collections.abc import Iterator
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
import pytest

from watchbook.evidence import USER_AGENT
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

    source_http.get(client, "https://source.example/", source="Source")

    assert len(asked) == 2
    assert waits == [7.0]


def test_github_spending_its_limit_answers_403_and_is_waited_out(waits: list[float]) -> None:
    spent = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW) + 30)}
    client, _ = answers(httpx.Response(403, headers=spent), httpx.Response(200))

    source_http.get(client, "https://api.github.com/", source="GitHub")
    assert waits == [30.0]


def test_github_secondary_limit_answers_403_with_retry_after_and_is_waited_out(
    waits: list[float],
) -> None:
    secondary = {"x-ratelimit-remaining": "25", "retry-after": "20"}
    client, _ = answers(httpx.Response(403, headers=secondary), httpx.Response(200))

    source_http.get(client, "https://api.github.com/", source="GitHub", credential="the token")
    assert waits == [20.0]


@pytest.mark.parametrize(
    ("response", "settings", "message"),
    [
        (
            httpx.Response(403, headers={"x-ratelimit-remaining": "12"}),
            {"credential": "the token"},
            r"^Source refused the token \(403\)$",
        ),
        (httpx.Response(401), {}, r"^Source refused the request \(401\)$"),
        (
            httpx.Response(422, json={"message": "Validation\n  Failed"}),
            {"query_errors": (422,)},
            r"^Source refused the query \(422\): Validation Failed$",
        ),
        (httpx.Response(422, json={}), {}, r"^Source answered 422$"),
        (httpx.Response(503), {}, r"^Source answered 503$"),
    ],
    ids=["refused-token", "refused-request", "refused-query", "other", "down"],
)
def test_an_answer_other_than_200_fails_the_search_at_once(
    waits: list[float], response: httpx.Response, settings: dict[str, Any], message: str
) -> None:
    client, asked = answers(response)

    with pytest.raises(SearchFailed, match=message):
        source_http.get(client, "https://source.example/", source="Source", **settings)
    assert (len(asked), waits) == (1, [])


def test_a_redirect_is_followed_without_a_credential() -> None:
    moved = httpx.Response(301, headers={"location": "https://moved.example/feed"})
    client, asked = answers(moved, httpx.Response(200, text="the feed"))

    answer = source_http.get(client, "http://source.example/feed", source="Source")

    assert answer.content == b"the feed"
    assert [str(r.url) for r in asked] == [
        "http://source.example/feed",
        "https://moved.example/feed",
    ]


def test_a_redirect_fails_the_search_with_a_credential() -> None:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(301, headers={"location": "https://elsewhere.example/"})

    headers = {"authorization": "Bearer SECRET"}
    client = source_http.open_client(httpx.MockTransport(serve), headers)

    with pytest.raises(SearchFailed, match=r"^Source answered 301$"):
        source_http.get(client, "https://source.example/", source="Source")
    assert len(asked) == 1  # the credential never went elsewhere


def test_too_many_redirects_fail_the_search() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": f"{request.url}x"})

    client = source_http.open_client(httpx.MockTransport(serve))

    with pytest.raises(SearchFailed, match=r"reached: it redirected more than 5 times$"):
        source_http.get(client, "https://source.example/", source="Source")


def test_a_redirect_to_an_internal_address_is_refused() -> None:
    client, asked = answers(httpx.Response(302, headers={"location": "http://127.0.0.1/admin"}))

    with pytest.raises(SearchFailed, match=r"its address 127\.0\.0\.1 is .*doesn't fetch$"):
        source_http.get(client, "https://source.example/", source="Source")
    assert len(asked) == 1  # the internal address was never asked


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


def test_the_sources_reason_for_limiting_is_given(waits: list[float]) -> None:
    budget = httpx.Response(429, json={"reason": "daily_budget"}, headers={"retry-after": "86400"})
    client, _ = answers(budget)

    with pytest.raises(SearchFailed, match=r"limiting requests \(429, daily_budget\); try again"):
        source_http.get(client, "https://source.example/", source="Source")


@pytest.mark.parametrize(
    ("error", "why"),
    [
        (httpx.ConnectError, "no connection could be made"),
        (httpx.ReadTimeout, "it didn't answer in time"),
        (httpx.LocalProtocolError, r"the request failed \(LocalProtocolError\)"),
    ],
    ids=["connect", "timeout", "protocol"],
)
def test_an_unreachable_source_fails_the_search_without_the_errors_text(
    waits: list[float], error: type[httpx.TransportError], why: str
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        # An HTTP library's error can quote a header: h11 quotes one it refuses.
        raise error("Illegal header value b'Bearer SECRET'", request=request)

    client = source_http.open_client(httpx.MockTransport(refuse))

    with pytest.raises(SearchFailed, match=f"Source couldn't be reached: {why}$") as failed:
        source_http.get(client, "https://source.example/", source="Source")
    assert "SECRET" not in str(failed.value)


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "streamed"])
def test_an_answer_past_the_size_cap_fails_the_search(
    monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    monkeypatch.setattr(source_http, "MAX_BYTES", 10)
    body = b"x" * 11
    response = (
        httpx.Response(200, content=body)
        if declared
        else httpx.Response(200, content=iter([body[:6], body[6:]]))  # no content-length
    )
    client, _ = answers(response)

    with pytest.raises(SearchFailed, match="Source's answer is larger than the 10-byte limit"):
        source_http.get(client, "https://source.example/", source="Source")


def test_a_200_answer_is_read_in_full() -> None:
    client, _ = answers(httpx.Response(200, json={"results": [1, 2]}, headers={"link": "next"}))

    answer = source_http.get(client, "https://source.example/", source="Source")

    assert answer.json() == {"results": [1, 2]}
    assert answer.headers["link"] == "next"


def test_the_client_names_watchbook() -> None:
    client, asked = answers(httpx.Response(200))

    source_http.get(client, "https://source.example/", source="Source")

    assert asked[0].headers["user-agent"] == USER_AGENT


# Credentials


def test_a_secret_is_stripped_and_never_shown() -> None:
    token = source_http.Secret("  ghp_example  ", what="GitHub token")

    assert token.reveal() == "ghp_example"
    assert "ghp_example" not in f"{token!r} {token} {[token]}"


@pytest.mark.parametrize(
    "value",
    ["SECRET\nKEY", "SECRET KEY", "SECRET\x00", "SECRÉT"],
    ids=["newline", "space", "nul", "accent"],
)
def test_a_secret_that_cant_be_a_header_is_refused_without_showing_it(value: str) -> None:
    with pytest.raises(ValueError, match="printable ASCII with no spaces") as refused:
        source_http.Secret(value, what="API key")
    assert "SECRET" not in str(refused.value)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_no_credential_is_none(value: str | None) -> None:
    assert source_http.secret(value, what="API key") is None
