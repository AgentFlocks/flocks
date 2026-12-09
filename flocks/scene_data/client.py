"""
How scene code calls the scene data service.

In the server process (tools, pages, workflows) a call runs directly on the
installation's store.  Anywhere else -- a script a skill runs, a command in a
terminal -- it goes to the server over HTTP: ``POST <server>/api/scene-data/rpc``
with ``{"method": ..., "params": {...}}`` and the service's token, both taken
from ``FLOCKS_SCENE_DATA_URL`` / ``FLOCKS_SCENE_DATA_TOKEN`` (set for every
process the server starts) or from ``<data dir>/scene_data_endpoint.json``.
The calls and their answers are the same either way.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from .protocol import (
    Conflict,
    Forbidden,
    InternalError,
    InvalidArgument,
    SceneDataError,
    Store,
    TooLarge,
    Unauthenticated,
    Unavailable,
    METHODS,
    check_scene,
    dispatch,
    error_from,
    now_ms,
)

TOKEN_ENV = "FLOCKS_SCENE_DATA_TOKEN"
URL_ENV = "FLOCKS_SCENE_DATA_URL"
RPC_PATH = "/api/scene-data/rpc"
ENDPOINT_FILE = "scene_data_endpoint.json"
DEFAULT_TIMEOUT = 60.0

_local_store: Optional[Store] = None


def set_local_store(store: Optional[Store]) -> None:
    """Make calls in this process run on *store* directly (the server, at startup; tests)."""
    global _local_store
    _local_store = store


def local_store() -> Optional[Store]:
    return _local_store


def endpoint_file() -> Path:
    from flocks.db_backend import data_dir

    return data_dir() / ENDPOINT_FILE


class LocalTransport:
    def __init__(self, store: Store) -> None:
        self.store = store

    def call(self, method: str, params: dict) -> Any:
        return dispatch(self.store, method, params)


_opener: Optional[urllib.request.OpenerDirector] = None


def _direct_opener() -> urllib.request.OpenerDirector:
    """The opener every call over HTTP uses, built once: it never goes through a proxy.

    Building one makes an HTTPS context, which loads the CA certificates: several
    milliseconds, more than a whole call to the service on this machine.
    """
    global _opener
    if _opener is None:
        _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return _opener


class HttpTransport:
    """Calls over the server's HTTP endpoint, never through a proxy."""

    def __init__(self, url: str, token: str, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.url = url
        self.token = token
        self.timeout = timeout

    def call(self, method: str, params: dict) -> Any:
        # Checked here as an in-process call is checked, so what JSON would change on the way (the key 1
        # sent as "1", a date sent as text) is refused before it is sent, never stored changed.
        spec = METHODS.get(method)
        if spec is not None:
            spec.prepare(params, now_ms())
        try:
            body = json.dumps({"method": method, "params": params}, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise InvalidArgument(f"{method}: the call is not JSON ({exc})") from None
        request = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        try:
            with _direct_opener().open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except (ValueError, OSError):
                raise Unavailable(f"the scene data service at {self.url} answered HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise Unavailable(
                f"cannot reach the scene data service at {self.url} ({exc}); is Flocks running?"
            ) from None
        if not isinstance(payload, dict):
            raise Unavailable(f"the scene data service at {self.url} answered something else")
        error = payload.get("error")
        if error is not None:
            if isinstance(error, dict):
                raise error_from(error.get("code"), error.get("message"))
            raise error_from("internal", error)
        return payload.get("result")


def http_endpoint() -> tuple[str, str]:
    """The service's (URL, token) for a process outside the server."""
    url = os.environ.get(URL_ENV, "").strip()
    token = os.environ.get(TOKEN_ENV, "").strip()
    if url and token:
        return url, token
    path = endpoint_file()
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Unavailable(
            f"the scene data service is not known to this process: no {URL_ENV} / {TOKEN_ENV} "
            f"and no {path} (is Flocks running?)"
        ) from None
    except (OSError, ValueError) as exc:
        raise Unavailable(f"cannot read {path}: {exc}") from None
    url, token = (info.get("url") or "", info.get("token") or "") if isinstance(info, dict) else ("", "")
    if not url or not token:
        raise Unavailable(f"{path} names no address for the scene data service")
    return url, token


def default_transport() -> Any:
    store = _local_store
    if store is not None:
        return LocalTransport(store)
    url, token = http_endpoint()
    return HttpTransport(url, token)


class _Errors:
    """The service's errors, for code that cannot import flocks (a page's handlers import only the
    standard library): ``except ctx.services.scene_data.Conflict:``."""

    Error = SceneDataError
    InvalidArgument = InvalidArgument
    Unauthenticated = Unauthenticated
    Forbidden = Forbidden
    Conflict = Conflict
    TooLarge = TooLarge
    Unavailable = Unavailable
    InternalError = InternalError


class SceneDataClient(_Errors):
    """The service's calls, each naming the scene first.

    ``scene_data.find("my-scene", "alerts", {"status": "open"}, order_by="-score")``;
    ``scene_data.scene("my-scene")`` gives the calls of one scene (:class:`SceneData`).
    """

    def __init__(self, transport: Any = None) -> None:
        self._transport = transport

    def _call(self, method: str, **params: Any) -> Any:
        transport = self._transport if self._transport is not None else default_transport()
        return transport.call(method, {key: value for key, value in params.items() if value is not None})

    def insert(self, scene: str, collection: str, records: Any) -> Any:
        """Add a record (returns its id) or a list of records (returns their ids), all or none."""
        return self._call("insert", scene=scene, collection=collection, records=records)

    def get(self, scene: str, collection: str, id: str) -> Optional[dict]:
        return self._call("get", scene=scene, collection=collection, id=id)

    def find(self, scene: str, collection: str, where: Optional[dict] = None, *, order_by: Any = None,
             limit: Optional[int] = None, offset: Optional[int] = None, fields: Any = None) -> list[dict]:
        return self._call("find", scene=scene, collection=collection, where=where, order_by=order_by,
                          limit=limit, offset=offset, fields=fields)

    def count(self, scene: str, collection: str, where: Optional[dict] = None, *, group_by: Optional[str] = None) -> Any:
        return self._call("count", scene=scene, collection=collection, where=where, group_by=group_by)

    def update(self, scene: str, collection: str, id: str, *, set: Optional[dict] = None, unset: Any = None,
               inc: Optional[dict] = None, where: Optional[dict] = None) -> Optional[dict]:
        """Change one record; the record as it is now, or None (no such id, or *where* does not match it)."""
        return self._call("update", scene=scene, collection=collection, id=id, set=set, unset=unset, inc=inc,
                          where=where)

    def update_many(self, scene: str, collection: str, where: dict, *, set: Optional[dict] = None,
                    unset: Any = None, inc: Optional[dict] = None) -> int:
        return self._call("update_many", scene=scene, collection=collection, where=where, set=set, unset=unset,
                          inc=inc)

    def upsert(self, scene: str, collection: str, record: dict) -> dict:
        """Store *record* (which has an ``id``) whole, adding it or replacing the one with that id."""
        return self._call("upsert", scene=scene, collection=collection, record=record)

    def delete(self, scene: str, collection: str, id: str) -> bool:
        return self._call("delete", scene=scene, collection=collection, id=id)

    def delete_many(self, scene: str, collection: str, where: dict) -> int:
        """Delete the records *where* matches (``{}``: all of the collection); how many."""
        return self._call("delete_many", scene=scene, collection=collection, where=where)

    def batch(self, scene: str, ops: list[dict], *, answer_limit: Optional[int] = None) -> list[Any]:
        """Run several calls in one transaction: ``[{"method": "insert", "collection": ..., ...}, ...]``.

        All or nothing, its answer included: when the answer would be over *answer_limit* bytes
        (64 MiB unless given) nothing is done and the call raises ``TooLarge``.
        """
        return self._call("batch", scene=scene, ops=ops, answer_limit=answer_limit)

    def collections(self, scene: str) -> list[dict]:
        return self._call("collections", scene=scene)

    def scene(self, scene: str) -> "SceneData":
        return SceneData(scene, client=self)


class SceneData(_Errors):
    """One scene's data: ``SceneData("my-scene").insert("alerts", {...})``."""

    def __init__(self, scene: str, *, client: Optional[SceneDataClient] = None) -> None:
        self.scene = check_scene(scene)
        self._client = client if client is not None else scene_data

    def __repr__(self) -> str:
        return f"SceneData({self.scene!r})"

    def insert(self, collection: str, records: Any) -> Any:
        return self._client.insert(self.scene, collection, records)

    def get(self, collection: str, id: str) -> Optional[dict]:
        return self._client.get(self.scene, collection, id)

    def find(self, collection: str, where: Optional[dict] = None, **options: Any) -> list[dict]:
        return self._client.find(self.scene, collection, where, **options)

    def count(self, collection: str, where: Optional[dict] = None, **options: Any) -> Any:
        return self._client.count(self.scene, collection, where, **options)

    def update(self, collection: str, id: str, **changes: Any) -> Optional[dict]:
        return self._client.update(self.scene, collection, id, **changes)

    def update_many(self, collection: str, where: dict, **changes: Any) -> int:
        return self._client.update_many(self.scene, collection, where, **changes)

    def upsert(self, collection: str, record: dict) -> dict:
        return self._client.upsert(self.scene, collection, record)

    def delete(self, collection: str, id: str) -> bool:
        return self._client.delete(self.scene, collection, id)

    def delete_many(self, collection: str, where: dict) -> int:
        return self._client.delete_many(self.scene, collection, where)

    def batch(self, ops: list[dict], **options: Any) -> list[Any]:
        return self._client.batch(self.scene, ops, **options)

    def collections(self) -> list[dict]:
        return self._client.collections(self.scene)


class WorkflowSceneData(SceneDataClient):
    """``scene_data`` in a workflow's python nodes (an isolated node calls it through the runtime)."""

    exposed_methods = (
        "insert", "get", "find", "count", "update", "update_many", "upsert", "delete", "delete_many", "batch",
        "collections",
    )
    rpc_timeout_s = DEFAULT_TIMEOUT
    #: An isolated node checks its arguments before they cross to the host, as the service checks them:
    #: what JSON would change on the way is refused, not stored changed.
    rpc_strict_json = True
    #: The most a batch here answers with: an isolated node gets the answer through the runtime's bridge
    #: (2 MiB a message, written with spaces, up to 1.5 times the size), and a batch whose answer would not
    #: fit is not done at all.  The same in every kind of node, so a workflow does not change with how it runs;
    #: lower where the workflow lowers its isolated nodes' bridge (``response_limit``).
    batch_answer_limit = 1_310_720
    #: What a bridge's message takes besides the answer (type, token, id), at most.
    bridge_envelope_bytes = 256

    def __init__(
        self, cancel_checker: Optional[Callable[[], bool]] = None, *, response_limit: Optional[int] = None,
    ) -> None:
        super().__init__()
        self.cancel_checker = cancel_checker
        if response_limit is not None:  # the bytes one message of the bridge carries
            fits = (response_limit - self.bridge_envelope_bytes) * 2 // 3
            self.batch_answer_limit = max(1, min(self.batch_answer_limit, fits))

    def _call(self, method: str, **params: Any) -> Any:
        if self.cancel_checker is not None and self.cancel_checker():
            raise RuntimeError("Workflow cancelled before the scene data call")
        return super()._call(method, **params)

    def batch(self, scene: str, ops: list[dict], *, answer_limit: Optional[int] = None) -> list[Any]:
        if answer_limit is None or (type(answer_limit) is int and answer_limit > self.batch_answer_limit):
            answer_limit = self.batch_answer_limit
        return super().batch(scene, ops, answer_limit=answer_limit)


#: The service's calls, scene first (``ctx.services.scene_data`` in a page).
scene_data = SceneDataClient()


__all__ = [
    "DEFAULT_TIMEOUT",
    "ENDPOINT_FILE",
    "HttpTransport",
    "LocalTransport",
    "RPC_PATH",
    "SceneData",
    "SceneDataClient",
    "SceneDataError",
    "TOKEN_ENV",
    "URL_ENV",
    "WorkflowSceneData",
    "default_transport",
    "endpoint_file",
    "http_endpoint",
    "local_store",
    "scene_data",
    "set_local_store",
]
