"""TLS of the HTTP clients that reach a device.

A device's 「校验 SSL 证书」 off (``verify_ssl: false``) skips the certificate
and host name checks, and also lets the client speak the older handshakes
on-premises appliances often still do: RSA key exchange and CBC-SHA1 suites,
TLS 1.0 and 1.1, servers without secure renegotiation.  Turning the checks off
in aiohttp (``ssl=False``), requests (``verify=False``) or the standard library
(``ssl._create_unverified_context()``) keeps the interpreter's own handshake
rules, and the packaged Python keeps CPython's, stricter than the system
Python older installs ran on: such a device failed the handshake there with
the checks off.  These helpers give the client the context model providers
use with their checks off (:func:`flocks.provider.tls.compat_context`).
With the checks on nothing changes.
"""

from __future__ import annotations

import ssl
from functools import lru_cache
from typing import TYPE_CHECKING, Optional, Union

from flocks.provider.tls import compat_context

if TYPE_CHECKING:
    import requests


def unverified_context() -> ssl.SSLContext:
    """A new context for a device whose certificate is not checked."""
    return compat_context()


@lru_cache(maxsize=1)
def _shared_unverified_context() -> ssl.SSLContext:
    # aiohttp uses a context it is given as it is, and shares its own
    # unverified one the same way.
    return compat_context()


def aiohttp_ssl(verify_ssl: bool) -> Union[bool, ssl.SSLContext]:
    """The ``ssl`` argument of an aiohttp request or ``TCPConnector``."""
    return True if verify_ssl else _shared_unverified_context()


def requests_session(verify_ssl: bool, session: Optional["requests.Session"] = None) -> "requests.Session":
    """A requests session (*session*, or a new one) that reaches a device.

    With the checks off it also accepts the older handshakes.  A request that
    passes ``verify=`` must pass the same value: the older handshakes are only
    for a device whose certificate is not checked.
    """
    import requests
    from requests.adapters import HTTPAdapter

    class _UnverifiedAdapter(HTTPAdapter):
        # urllib3 sets the context's verify_mode from the request, so each
        # adapter has a context of its own.
        def init_poolmanager(self, *args, **kwargs):
            kwargs["ssl_context"] = unverified_context()
            return super().init_poolmanager(*args, **kwargs)

        def proxy_manager_for(self, proxy, **proxy_kwargs):
            proxy_kwargs["ssl_context"] = unverified_context()
            return super().proxy_manager_for(proxy, **proxy_kwargs)

    if session is None:
        session = requests.Session()
    session.verify = bool(verify_ssl)
    if not verify_ssl:
        session.mount("https://", _UnverifiedAdapter())
    return session


__all__ = ["aiohttp_ssl", "requests_session", "unverified_context"]
