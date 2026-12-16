"""
The scene data service in the server process: its store, its HTTP endpoint and its token.

``install()`` runs at startup: it picks the store (SQLite's own file, or what
another backend provides through ``flocks.coordination.scene_data_store``),
lets calls in this process run on it directly, and makes a token for the
endpoint.  The token and the endpoint's URL are put in this process's
environment, so every process the server starts can call the service, and in
``<data dir>/scene_data_endpoint.json`` (readable by this account only) for a
command run by hand.  A new token is made at every start.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import secrets
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from flocks.utils.log import Log

from . import client
from .backend import default_store, on_sqlite
from .protocol import (
    MAX_REQUEST_BYTES,
    Forbidden,
    InternalError,
    InvalidArgument,
    SceneDataError,
    Store,
    TooLarge,
    Unauthenticated,
    Unavailable,
    dispatch,
)

log = Log.create(service="scene-data")

MAX_BODY_BYTES = MAX_REQUEST_BYTES + (1 << 20)
_STATUS = {
    "invalid_argument": 400,
    "unauthenticated": 401,
    "forbidden": 403,
    "conflict": 409,
    "too_large": 413,
    "unavailable": 503,
    "internal": 500,
}

_LOOPBACK = ipaddress.ip_address("127.0.0.1")
_token: Optional[str] = None
router = APIRouter()


def server_url() -> Optional[str]:
    """The endpoint's URL, ``http://127.0.0.1:<port>``: the only address it answers calls made to.

    None when the server does not listen on 127.0.0.1 (``flocks serve`` started on one
    interface's address, or on ``::``, which takes no IPv4) or its port is not known.
    """
    port = os.environ.get("_FLOCKS_SERVER_PORT", "").strip()
    if port.isdigit():
        host = os.environ.get("_FLOCKS_SERVER_HOST", "").strip() or "127.0.0.1"
        return f"http://127.0.0.1:{port}{client.RPC_PATH}" if host in ("0.0.0.0", "localhost", "127.0.0.1") else None
    explicit = urlsplit(os.environ.get("FLOCKS_SERVER_URL", "").strip())
    try:
        explicit_port = explicit.port
    except ValueError:
        return None
    if explicit.scheme == "http" and explicit.hostname == "127.0.0.1" and explicit_port:
        return f"http://127.0.0.1:{explicit_port}{explicit.path.rstrip('/')}{client.RPC_PATH}"
    return None


def _write_endpoint(url: Optional[str], token: str) -> None:
    path = client.endpoint_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"url": url, "token": token, "pid": os.getpid()}, handle)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def current_token() -> Optional[str]:
    return _token


async def install() -> Store:
    """Start the service in this process (the server's startup); the store it runs on."""
    global _token
    store = await asyncio.to_thread(default_store)
    client.set_local_store(store)
    token = secrets.token_urlsafe(32)
    _token = token
    url = server_url()
    os.environ[client.TOKEN_ENV] = token
    if url:
        os.environ[client.URL_ENV] = url
    else:
        os.environ.pop(client.URL_ENV, None)
    try:
        await asyncio.to_thread(_write_endpoint, url, token)
    except OSError as exc:
        log.warning("scene_data.endpoint_file.failed", {"error": str(exc)})
    log.info("scene_data.installed", {"store": type(store).__name__, "url": url})
    return store


def _error(exc: SceneDataError) -> JSONResponse:
    return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=_STATUS.get(exc.code, 500))


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise TooLarge(f"the call is over the {MAX_BODY_BYTES} byte limit")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise TooLarge(f"the call is over the {MAX_BODY_BYTES} byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _from_this_machine(request: Request) -> bool:
    """Whether a program on this machine made the call straight to 127.0.0.1.

    Both ends of the connection must be 127.0.0.1 (an IPv4-mapped IPv6 address counts
    as its IPv4 address). A call carrying a reverse proxy's forwarding headers came
    from elsewhere, even though the proxy itself connects from 127.0.0.1.
    """
    if any(name in ("forwarded", "x-real-ip") or name.startswith("x-forwarded-") for name in request.headers.keys()):
        return False
    local = request.scope.get("server")
    peer = request.client.host if request.client else None
    return _address(peer) == _LOOPBACK and _address(local[0] if local else None) == _LOOPBACK


def _address(text: Any) -> Any:
    """``text`` as an IP address (an IPv4-mapped IPv6 address as IPv4), or None."""
    try:
        address = ipaddress.ip_address(str(text).strip("[]")) if text else None
    except ValueError:
        return None
    if address is not None and address.version == 6 and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _authorized(request: Request) -> bool:
    token = _token
    supplied = request.headers.get("authorization", "")
    scheme, _, value = supplied.partition(" ")
    if not token or scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(value.strip().encode("utf-8"), token.encode("utf-8"))


@router.post("/scene-data/rpc")
async def scene_data_rpc(request: Request) -> JSONResponse:
    """One call of the scene data service, for a program on this machine calling 127.0.0.1 with the service's token."""
    if not _from_this_machine(request):
        return _error(Forbidden("the scene data service answers only calls made straight to 127.0.0.1 on this machine"))
    if not _authorized(request):
        return _error(Unauthenticated(f"send the service's token: Authorization: Bearer ${client.TOKEN_ENV}"))
    try:
        body = await _body(request)
        try:
            payload = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            raise InvalidArgument(f"the call is not JSON: {exc}") from None
        if not isinstance(payload, dict) or set(payload) - {"method", "params"}:
            raise InvalidArgument('the call is {"method": ..., "params": {...}}')
        store = client.local_store()
        if store is None:
            raise Unavailable("the scene data service is not running in this server")
        result = await asyncio.to_thread(dispatch, store, payload.get("method"), payload.get("params", {}))
    except SceneDataError as exc:
        return _error(exc)
    except Exception as exc:
        log.error("scene_data.rpc.failed", {"error": f"{type(exc).__name__}: {exc}"})
        return _error(InternalError("the scene data service failed; see the server log"))
    return JSONResponse({"result": result})


__all__ = [
    "current_token",
    "default_store",
    "install",
    "on_sqlite",
    "router",
    "server_url",
]
