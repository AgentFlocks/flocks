"""Where the plugin rules live: the application's key-value storage.

Kept in :class:`flocks.storage.Storage` (SQLite in the open edition, the
edition's own database otherwise), next to the rest of the deployment's data.

Rules, user groups and settings form one record with a version: one read
answers every check, and the version tells a cache (or another node) that it
is behind.  Requests are one record each, as they accumulate.

Every change runs under one in-process lock and re-reads the record first, so
two changes in this process never lose each other.  Two nodes changing it in
the same instant keep the later one (rules change by hand, rarely); each node
re-reads the record at most ``_CACHE_TTL_S`` after another one changed it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional, TypeVar

from flocks.plugin_access.models import AccessRequest, AccessState, plugin_key
from flocks.storage.storage import Storage
from flocks.utils.log import Log

log = Log.create(service="plugin_access.store")

STATE_KEY = "plugin_access/state"
REQUEST_PREFIX = "plugin_access/requests/"
_CACHE_TTL_S = 2.0

T = TypeVar("T")


def now_ms() -> int:
    return int(time.time() * 1000)


class AccessStore:
    _state: Optional[AccessState] = None
    _loaded_at: float = 0.0
    _reviews: Optional[frozenset[str]] = None
    _reviews_at: float = 0.0
    _locks: dict[int, asyncio.Lock] = {}
    _listeners: list[Callable[[], None]] = []

    # -- reading -------------------------------------------------------------

    @classmethod
    async def _read(cls) -> AccessState:
        raw = await Storage.get(STATE_KEY)
        if raw is None:
            return AccessState()
        try:
            return AccessState.model_validate(raw)
        except Exception as exc:
            # A record this version cannot read must not open everything up:
            # keep the last good one when there is one.
            log.error("plugin_access.state_unreadable", {"error": str(exc)})
            if cls._state is not None:
                return cls._state
            raise

    @classmethod
    async def state(cls, *, fresh: bool = False) -> AccessState:
        """The current record; re-read when older than the cache's lifetime (or *fresh*)."""
        if (
            not fresh
            and cls._state is not None
            and time.monotonic() - cls._loaded_at < _CACHE_TTL_S
        ):
            return cls._state
        state = await cls._read()
        cls._remember(state)
        return state

    @classmethod
    def cached(cls) -> Optional[AccessState]:
        """The record as last read, for code that cannot await (None: never read)."""
        return cls._state

    @classmethod
    def _remember(cls, state: AccessState) -> None:
        previous = cls._state
        cls._state = state
        cls._loaded_at = time.monotonic()
        if previous is None or previous.version != state.version:
            for listener in list(cls._listeners):
                try:
                    listener()
                except Exception as exc:  # pragma: no cover - a listener's own failure
                    log.warning("plugin_access.listener_failed", {"error": str(exc)})

    @classmethod
    def on_change(cls, listener: Callable[[], None]) -> None:
        """*listener* runs whenever a newer record is read or written in this process."""
        if listener not in cls._listeners:
            cls._listeners.append(listener)

    # -- writing -------------------------------------------------------------

    @classmethod
    def _lock(cls) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = cls._locks.get(id(loop))
        if lock is None:
            lock = cls._locks[id(loop)] = asyncio.Lock()
        return lock

    @classmethod
    async def mutate(cls, change: Callable[[AccessState], T]) -> T:
        """Apply *change* to the latest record and store it with the next version.

        *change* edits the record it is given (a copy) and returns what the
        caller wants back; raising leaves the stored record as it was.
        """
        async with cls._lock():
            current = await cls._read()
            draft = current.model_copy(deep=True)
            result = change(draft)
            draft.version = current.version + 1
            await Storage.set(STATE_KEY, draft.model_dump(mode="json"))
            cls._remember(draft)
            return result

    # -- requests ------------------------------------------------------------

    @classmethod
    async def put_request(cls, request: AccessRequest) -> None:
        await Storage.set(REQUEST_PREFIX + request.id, request.model_dump(mode="json"))
        cls._reviews = None

    @classmethod
    async def get_request(cls, request_id: str) -> Optional[AccessRequest]:
        raw = await Storage.get(REQUEST_PREFIX + request_id)
        if raw is None:
            return None
        try:
            return AccessRequest.model_validate(raw)
        except Exception as exc:
            log.warning("plugin_access.request_unreadable", {"id": request_id, "error": str(exc)})
            return None

    @classmethod
    async def list_requests(cls) -> list[AccessRequest]:
        requests: list[AccessRequest] = []
        for key, raw in await Storage.list_entries(REQUEST_PREFIX):
            try:
                requests.append(AccessRequest.model_validate(raw))
            except Exception as exc:
                log.warning("plugin_access.request_unreadable", {"key": key, "error": str(exc)})
        requests.sort(key=lambda item: item.created_at, reverse=True)
        return requests

    @classmethod
    async def reviewing(cls) -> frozenset[str]:
        """Plugins (``type:id``) whose owner asked to share them, waiting for an admin.

        Admins' checks ask on every list and page: kept as long as the record,
        and dropped whenever this process writes a request.
        """
        if cls._reviews is not None and time.monotonic() - cls._reviews_at < _CACHE_TTL_S:
            return cls._reviews
        keys = frozenset(
            plugin_key(request.type, request.plugin_id)
            for request in await cls.list_requests()
            if request.status == "pending" and request.kind == "share"
        )
        cls._reviews, cls._reviews_at = keys, time.monotonic()
        return keys

    @classmethod
    def _reset_for_testing(cls) -> None:
        cls._state = None
        cls._loaded_at = 0.0
        cls._reviews = None
        cls._reviews_at = 0.0
        cls._locks.clear()


def dump(value: Any) -> Any:
    """JSON-ready copy of a model (or a list of them)."""
    if isinstance(value, list):
        return [dump(item) for item in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value
