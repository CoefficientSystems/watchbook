"""What the quote check may fetch: no internal addresses (ADR 12).

A proposer chooses the URL the quote check fetches, and the page's text comes
back to them and goes into the store and the snapshot. So the fetcher refuses
the machine's and the network's internal addresses: loopback, private,
link-local (cloud metadata included), shared, unique-local, multicast,
unspecified and reserved, in IPv4 and IPv6, and IPv4 addresses carried inside
IPv6 ones. It checks the first URL and every redirect, because httpx sends each
hop through the transport. A host with any internal address is refused.

``GuardedTransport`` resolves a host, checks every address, then connects to a
checked address (keeping the host name for TLS), so a second DNS answer can't
send it elsewhere. ``evidence.allow_hosts`` lists the internal hosts, domains
and networks a project may cite.
"""

import ipaddress
import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import httpx

type Address = ipaddress.IPv4Address | ipaddress.IPv6Address
type Network = ipaddress.IPv4Network | ipaddress.IPv6Network
type Resolver = Callable[[str, int], list[str]]
"""Resolves a host and port to its addresses, as text."""

_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
# IPv4-compatible IPv6 addresses (deprecated, RFC 4291): ::a.b.c.d carries a.b.c.d.
_IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")
_SHARED = ipaddress.IPv4Network("100.64.0.0/10")
_MIN_CONNECT_SECONDS = 2.0
"""The least connect time each resolved address gets when a host has several."""


class AddressRefused(httpx.TransportError):
    """The page's address is one the quote check doesn't fetch: ``where``, as ``why`` says."""

    def __init__(self, where: str, why: str) -> None:
        super().__init__(
            f"the page's address {where} is {why}, which Watchbook doesn't fetch; add the host "
            "or its network to evidence.allow_hosts to allow it"
        )
        self.where = where
        self.why = why


def _carried(address: Address) -> Address:
    """The IPv4 address an IPv6 address carries (mapped, compatible, 6to4 or NAT64), else itself.

    ``::`` and ``::1`` are left as they are: they are IPv6's own unspecified and
    loopback addresses.
    """
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address.sixtofour is not None:
            return address.sixtofour
        if address in _NAT64 or (address in _IPV4_COMPATIBLE and int(address) > 1):
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def forbidden(address: Address) -> str | None:
    """Why the quote check won't fetch from ``address``, or None when it may."""
    address = _carried(address)
    if address.is_loopback:
        return "a loopback address"
    if address.is_link_local:
        return "a link-local address"
    if address.is_multicast:
        return "a multicast address"
    if address.is_unspecified:
        return "an unspecified address"
    if address.is_private or (isinstance(address, ipaddress.IPv6Address) and address.is_site_local):
        return "a private network address"
    if isinstance(address, ipaddress.IPv4Address) and address in _SHARED:
        return "a shared (carrier-grade NAT) address"
    if not address.is_global:
        return "a reserved address"
    return None


@dataclass(frozen=True)
class NetworkPolicy:
    """The internal hosts, domains and networks a project allows (``evidence.allow_hosts``)."""

    names: frozenset[str] = frozenset()
    domains: tuple[str, ...] = ()
    networks: tuple[Network, ...] = ()

    @classmethod
    def from_config(cls, entries: Iterable[str]) -> "NetworkPolicy":
        names: set[str] = set()
        domains: list[str] = []
        networks: list[Network] = []
        for entry in entries:
            try:
                networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                if entry.startswith("."):
                    domains.append(entry.lower())
                else:
                    names.add(entry.lower())
        return cls(frozenset(names), tuple(domains), tuple(networks))

    def allows_host(self, host: str) -> bool:
        host = host.lower()
        return host in self.names or any(
            host.endswith(domain) or host == domain[1:] for domain in self.domains
        )

    def allows_address(self, address: Address) -> bool:
        """Whether a listed network holds ``address``, or the IPv4 address it carries."""
        carried = _carried(address)
        return any(address in network or carried in network for network in self.networks)


def system_resolve(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to, in the order the system gives, without repeats."""
    found: list[str] = []
    for *_, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        address = str(sockaddr[0]).split("%")[0]  # drop an IPv6 scope ID
        if address not in found:
            found.append(address)
    return found


class GuardedTransport(httpx.BaseTransport):
    """Checks each request's address before ``inner`` sends it.

    With ``pin``, the request goes to a checked address (the URL's host
    rewritten to it, the host name kept for the Host header and TLS), trying
    the next one if a connection fails or times out. Without a ``resolver`` only IP literals
    and ``localhost`` are checked: recorded pages and tests do no DNS.
    """

    def __init__(
        self,
        inner: httpx.BaseTransport,
        policy: NetworkPolicy,
        resolver: Resolver | None,
        *,
        pin: bool,
    ) -> None:
        self._inner = inner
        self._policy = policy
        self._resolver = resolver
        self._pin = pin

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        addresses = self._checked_addresses(host, port)
        if not self._pin or not addresses:
            return self._inner.handle_request(request)
        extensions = {**request.extensions, "sni_hostname": host}
        timeout = extensions.get("timeout")
        if len(addresses) > 1 and isinstance(timeout, dict) and timeout.get("connect"):
            # Each address gets a share of the connect timeout, so one that
            # doesn't answer leaves time to try the others.
            share = max(timeout["connect"] / len(addresses), _MIN_CONNECT_SECONDS)
            extensions["timeout"] = {**timeout, "connect": min(share, timeout["connect"])}
        failure: httpx.ConnectError | httpx.ConnectTimeout | None = None
        for address in addresses:
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions=extensions,
            )
            try:
                return self._inner.handle_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                failure = error
        assert failure is not None
        raise failure

    def close(self) -> None:
        self._inner.close()

    def _checked_addresses(self, host: str, port: int) -> list[str]:
        """The addresses to connect to, all checked; empty to let ``inner`` connect by name."""
        name = host.lower().rstrip(".")
        if self._policy.allows_host(name):
            return []
        if name == "localhost" or name.endswith(".localhost"):
            raise AddressRefused(name, "the local machine")
        try:
            literal = ipaddress.ip_address(name)
        except ValueError:
            literal = None
        if literal is not None:
            self._refuse(name, literal)
            return []
        if self._resolver is None:
            return []
        try:
            found = self._resolver(name, port)
        except OSError as error:
            raise httpx.ConnectError(f"can't find the address of {name} ({error})") from None
        if not found:
            raise httpx.ConnectError(f"can't find the address of {name}")
        for text in found:
            self._refuse(name, ipaddress.ip_address(text))
        return found

    def _refuse(self, host: str, address: Address) -> None:
        if self._policy.allows_address(address):
            return
        why = forbidden(address)
        if why is not None:
            shown = str(address) if host == str(address) else f"{address} ({host})"
            raise AddressRefused(shown, why)
