"""HTTP client for outbound channel media given by URL.

A message's ``media_url`` can come from a model's tool call, so the fetch must
not become a way to read a cloud metadata service and post the answer into a
chat.  Every request the client makes -- the first one and each redirect --
is checked: only http(s), and never to a link-local or cloud metadata address.
Private and loopback networks stay reachable (media is often served from an
intranet file server or a local service).
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

# Metadata endpoints outside the link-local ranges: Alibaba Cloud, and the
# IPv6 instance metadata addresses of AWS (EC2, EKS pod identity) and GCE.
_METADATA_ADDRESSES = frozenset(
    ipaddress.ip_address(address)
    for address in ("100.100.100.200", "fd00:ec2::254", "fd00:ec2::23", "fd20:ce::254")
)


class MediaFetchBlocked(ValueError):
    """A media request was refused before it was sent."""


def blocked_media_address(address: str) -> bool:
    """Whether *address* (an IP literal) is a link-local or metadata target."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip in _METADATA_ADDRESSES


async def check_media_request(request: httpx.Request) -> None:
    """httpx request hook: refuse a media request to a forbidden target."""
    url = request.url
    if url.scheme not in ("http", "https"):
        raise MediaFetchBlocked(f"Media URL must use http:// or https:// (got {url.scheme}://)")
    host = url.host
    if not host:
        raise MediaFetchBlocked("Media URL is missing a host")
    if blocked_media_address(host):
        raise MediaFetchBlocked(f"Media URL points at a link-local or metadata address ({host}); not fetched")
    port = url.port or (443 if url.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return  # unresolvable: the request itself reports the failure
    for info in infos:
        address = str(info[4][0])
        if blocked_media_address(address):
            raise MediaFetchBlocked(
                f"Media URL host {host} resolves to a link-local or metadata address ({address}); not fetched"
            )


def media_http_client(**kwargs: Any) -> httpx.AsyncClient:
    """An ``httpx.AsyncClient`` whose every request passes :func:`check_media_request`."""
    hooks = dict(kwargs.pop("event_hooks", None) or {})
    hooks["request"] = [check_media_request, *hooks.get("request", [])]
    return httpx.AsyncClient(event_hooks=hooks, **kwargs)


_WINDOWS_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def local_media_path(media_url: str) -> Optional[Path]:
    """The host file *media_url* names, or None for anything else (a URL, a key).

    Accepts a plain path -- a Windows one with a drive letter too, which a
    URL parser would take for a scheme -- and a ``file://`` URI, including
    ``file:///C:/...`` on Windows.
    """
    value = str(media_url or "").strip()
    if not value:
        return None
    if _WINDOWS_DRIVE_PATH.match(value):
        return Path(value)
    try:
        scheme = urlparse(value).scheme.lower()
    except ValueError:
        return None
    if scheme == "file":
        from flocks.session.utils.file_extractor import file_url_to_path

        try:
            return Path(file_url_to_path(value))
        except ValueError:
            return None
    if scheme:
        return None
    return Path(value)


__all__ = [
    "MediaFetchBlocked",
    "blocked_media_address",
    "check_media_request",
    "local_media_path",
    "media_http_client",
]
