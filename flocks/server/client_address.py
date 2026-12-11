"""
The address a request came from, as sign-in limits and the audit trail name it.

Behind a reverse proxy every request reaches the server from the proxy. The
proxies a deployment runs are listed in ``FLOCKS_TRUSTED_PROXIES`` (addresses
or networks, comma-separated; a high-availability pair sets its machines): a
request from one of them is taken to come from the last address in its
``X-Forwarded-For`` headers (every one of them, in the order they came) that
is not one of them. A request from anywhere else is taken at its word,
whatever it claims to have been forwarded for.
"""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache
from typing import Any, Optional

TRUSTED_PROXIES_ENV = "FLOCKS_TRUSTED_PROXIES"

_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@lru_cache(maxsize=8)
def _networks(spec: str) -> tuple[_Network, ...]:
    networks = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _address(value: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _trusted(address: ipaddress.IPv4Address | ipaddress.IPv6Address, networks: tuple[_Network, ...]) -> bool:
    return any(address in network for network in networks if address.version == network.version)


def _forwarded_hops(headers: Any) -> list[str]:
    """Every X-Forwarded-For hop, in the order the headers came.

    A proxy may add its own header instead of extending the client's (HAProxy's
    ``option forwardfor`` does): what the client claimed then comes first, and
    the proxy's word last, so every header counts, not only the first.
    """
    if not headers:
        return []
    getlist = getattr(headers, "getlist", None)
    values = getlist("x-forwarded-for") if callable(getlist) else [headers.get("x-forwarded-for") or ""]
    return [hop.strip() for value in values for hop in (value or "").split(",") if hop.strip()]


def request_client_ip(request: Any) -> Optional[str]:
    """The client's address: the peer's, or behind a trusted proxy the forwarded one."""
    peer = getattr(getattr(request, "client", None), "host", None)
    networks = _networks(os.environ.get(TRUSTED_PROXIES_ENV, ""))
    peer_address = _address(peer or "")
    if peer_address is None or not networks or not _trusted(peer_address, networks):
        return peer
    hops = _forwarded_hops(getattr(request, "headers", None))
    for hop in reversed(hops):
        address = _address(hop)
        if address is None:
            # A hop that is not an address: nothing before it can be told apart.
            return peer
        if not _trusted(address, networks):
            return str(address)
    return str(_address(hops[0])) if hops else peer
