"""The fetcher's network policy: no internal addresses, on any hop, and an allowlist (ADR 12)."""

import ipaddress
from collections.abc import Callable

import httpx
import pytest
from pydantic import ValidationError

from watchbook.evidence import Fetcher, FetchFailed
from watchbook.evidence.guard import GuardedTransport, NetworkPolicy, forbidden
from watchbook.schema.models import EvidenceConfig

PUBLIC = "93.184.216.34"
OTHER_PUBLIC = "93.184.216.35"


def resolver(table: dict[str, list[str]]) -> Callable[[str, int], list[str]]:
    return lambda host, port: table[host]


def page(text: str = "A page of public text, long enough to quote.") -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/plain"}, content=text.encode())


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "::ffff:10.0.0.1",
        "2002:a00:1::1",
        "64:ff9b::a00:1",
        "::7f00:1",  # IPv4-compatible: carries 127.0.0.1
        "fec0::1",  # site-local (deprecated)
        "::ffff:169.254.169.254",
        "198.18.0.1",
        "192.0.2.1",
        "255.255.255.255",
    ],
)
def test_internal_addresses_are_forbidden(address: str) -> None:
    assert forbidden(ipaddress.ip_address(address)) is not None


@pytest.mark.parametrize("address", [PUBLIC, "1.1.1.1", "2606:4700::1111", "2002:101:101::1"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert forbidden(ipaddress.ip_address(address)) is None


def test_a_redirect_to_an_internal_host_is_refused_on_the_second_hop() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"location": "http://internal.example/secret"})
        return page("INTERNAL ADMIN TOKEN: do not leak this")

    names = resolver({"public.example": [PUBLIC], "internal.example": ["10.0.0.5"]})
    with (
        Fetcher(transport=httpx.MockTransport(serve), resolver=names) as fetcher,
        pytest.raises(FetchFailed) as refused,
    ):
        fetcher.fetch("http://public.example/")

    assert str(refused.value) == (
        "the page's address 10.0.0.5 (internal.example) is a private network address, which "
        "Watchbook doesn't fetch; add the host or its network to evidence.allow_hosts to allow it"
    )


def test_a_redirect_to_a_loopback_literal_is_refused_without_dns() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8765/secret"})
        return page()

    with (
        Fetcher(transport=httpx.MockTransport(serve)) as fetcher,
        pytest.raises(FetchFailed, match=r"127\.0\.0\.1 is a loopback address"),
    ):
        fetcher.fetch("http://public.example/")


@pytest.mark.parametrize(
    "url",
    ["http://localhost/", "http://api.localhost/", "http://[::1]/", "http://169.254.169.254/"],
)
def test_the_local_machine_and_metadata_addresses_are_refused(url: str) -> None:
    with (
        Fetcher(transport=httpx.MockTransport(lambda request: page())) as fetcher,
        pytest.raises(FetchFailed, match=r"evidence\.allow_hosts"),
    ):
        fetcher.fetch(url)


def test_a_host_with_any_internal_address_is_refused() -> None:
    names = resolver({"mixed.example": [PUBLIC, "192.168.0.10"]})
    with (
        Fetcher(transport=httpx.MockTransport(lambda request: page()), resolver=names) as fetcher,
        pytest.raises(FetchFailed, match=r"192\.168\.0\.10"),
    ):
        fetcher.fetch("https://mixed.example/")


@pytest.mark.parametrize(
    "entry", ["internal.example", "INTERNAL.example", ".example", "10.0.0.0/8"]
)
def test_the_allowlist_opens_an_internal_host(entry: str) -> None:
    names = resolver({"internal.example": ["10.0.0.5"]})
    policy = NetworkPolicy.from_config([entry.lower()])
    transport = httpx.MockTransport(lambda request: page())
    with Fetcher(transport=transport, resolver=names, policy=policy) as fetcher:
        assert fetcher.fetch("http://internal.example/").body.startswith(b"A page")


def test_pinning_connects_to_a_checked_address_and_keeps_the_name() -> None:
    seen: list[tuple[str, str, object]] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(
            (str(request.url), request.headers["host"], request.extensions.get("sni_hostname"))
        )
        if request.url.host == PUBLIC:
            raise httpx.ConnectError("connection refused", request=request)
        return page()

    names = resolver({"site.example": [PUBLIC, "2606:4700::1111"]})
    guard = GuardedTransport(httpx.MockTransport(serve), NetworkPolicy(), names, pin=True)
    with httpx.Client(transport=guard) as client:
        response = client.get("https://site.example/a?b=1")

    assert response.status_code == 200
    assert seen == [
        (f"https://{PUBLIC}/a?b=1", "site.example", "site.example"),
        ("https://[2606:4700::1111]/a?b=1", "site.example", "site.example"),
    ]


def test_an_address_that_times_out_moves_on_to_the_next_with_a_share_of_the_time() -> None:
    connect_timeouts: list[object] = []

    def serve(request: httpx.Request) -> httpx.Response:
        connect_timeouts.append(request.extensions["timeout"]["connect"])
        if request.url.host == "2606:4700::1111":
            raise httpx.ConnectTimeout("timed out", request=request)
        return page()

    names = resolver({"site.example": ["2606:4700::1111", PUBLIC]})
    guard = GuardedTransport(httpx.MockTransport(serve), NetworkPolicy(), names, pin=True)
    with httpx.Client(transport=guard, timeout=10) as client:
        assert client.get("https://site.example/").status_code == 200

    assert connect_timeouts == [5.0, 5.0]


@pytest.mark.parametrize("carried", ["::ffff:10.0.0.5", "64:ff9b::a00:5"])
def test_the_allowlist_opens_the_ipv6_forms_of_an_allowed_ipv4_address(carried: str) -> None:
    names = resolver({"internal.example": [carried]})
    policy = NetworkPolicy.from_config(["10.0.0.0/8"])
    transport = httpx.MockTransport(lambda request: page())
    with Fetcher(transport=transport, resolver=names, policy=policy) as fetcher:
        assert fetcher.fetch("http://internal.example/").body.startswith(b"A page")


def test_every_address_failing_to_connect_is_a_fetch_failure() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    names = resolver({"site.example": [PUBLIC, OTHER_PUBLIC]})
    guard = GuardedTransport(httpx.MockTransport(serve), NetworkPolicy(), names, pin=True)
    with httpx.Client(transport=guard) as client, pytest.raises(httpx.ConnectError):
        client.get("https://site.example/")


def test_the_config_reads_allowed_hosts_and_refuses_urls() -> None:
    config = EvidenceConfig(allow_hosts=["Wiki.Example.org", ".corp.example", "10.1.2.3/8"])

    assert config.allow_hosts == ["wiki.example.org", ".corp.example", "10.0.0.0/8"]
    for bad in ["https://wiki.example.org", "wiki.example.org:8080", "wiki/path", ""]:
        with pytest.raises(ValidationError, match="isn't a host name"):
            EvidenceConfig(allow_hosts=[bad])
