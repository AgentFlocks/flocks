"""Where the scene manager keeps its records: the application's key-value storage.

Kept in :class:`flocks.storage.Storage` (SQLite in the open edition, the
edition's own database otherwise) rather than next to the hub files: a
suite's configuration and each user's groups belong to the deployment's data,
and survive a reinstall of the files.

Each read-modify-write of one key runs under that key's lock; the scene
manager is the only writer of these keys.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from contextlib import nullcontext
from typing import Any, Awaitable, Callable, ContextManager, Optional, TypeVar

from pydantic import BaseModel

from flocks.hub.scenes import clock
from flocks.hub.scenes.models import (
    SceneConfigStore,
    SceneGroups,
    SceneInstance,
    SceneOperationRecord,
    ScenePins,
)
from flocks.storage.storage import Storage
from flocks.utils.log import Log

log = Log.create(service="hub.scenes.store")

_PREFIX = "hub_scenes"
MAX_RECORDS_PER_SUITE = 100
MAX_CONFIG_VERSIONS = 20
_SAFE_PART = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_LOCKS: dict[str, asyncio.Lock] = {}

T = TypeVar("T", bound=BaseModel)


def now_ms() -> int:
    return int(time.time() * 1000)


def _part(value: str) -> str:
    """A key segment: ids pass as they are, anything else is hashed."""
    if _SAFE_PART.match(value or ""):
        return value
    return "h-" + hashlib.sha256((value or "").encode("utf-8")).hexdigest()[:32]


def _key(kind: str, *parts: str) -> str:
    return "/".join([_PREFIX, kind, *(_part(part) for part in parts)])


def _lock(key: str) -> asyncio.Lock:
    lock = _LOCKS.get(key)
    if lock is None:
        lock = _LOCKS[key] = asyncio.Lock()
    return lock


async def _read(key: str, model: type[T]) -> Optional[T]:
    raw = await Storage.get(key)
    if raw is None:
        return None
    try:
        return model.model_validate(raw)
    except Exception as exc:
        # A record this version cannot read is reported and ignored, not fatal.
        log.warning("hub.scenes.record_unreadable", {"key": key, "error": str(exc)})
        return None


async def _mutate(
    key: str,
    model: type[T],
    default: Callable[[], T],
    change: Callable[[T], Awaitable[T] | T],
    around: Callable[[], ContextManager[Any]] = nullcontext,
) -> T:
    async with _lock(key):
        # *around* spans the read, the change and the write (not the wait for the key's lock).
        with around():
            current = await _read(key, model) or default()
            result = change(current)
            if asyncio.iscoroutine(result):
                result = await result
            await Storage.set(key, result)
            return result


# ── instances ────────────────────────────────────────────────────────────────


async def get_instance(suite_id: str) -> Optional[SceneInstance]:
    return await _read(_key("instance", suite_id), SceneInstance)


class RecordUnreadable(Exception):
    """A scene record is there but cannot be read (not the same as no record at all)."""


async def get_instance_strict(suite_id: str) -> Optional[SceneInstance]:
    """The suite's instance; None only when there is none (a suite installed before instances
    existed), RecordUnreadable when one is stored but cannot be read."""
    key = _key("instance", suite_id)
    raw = await Storage.get(key)
    if raw is None:
        return None
    try:
        return SceneInstance.model_validate(raw)
    except Exception as exc:
        log.warning("hub.scenes.record_unreadable", {"key": key, "error": str(exc)})
        raise RecordUnreadable(key) from exc


async def list_instances() -> dict[str, SceneInstance]:
    prefix = _key("instance") + "/"
    result: dict[str, SceneInstance] = {}
    for key in await Storage.list_keys(prefix):
        instance = await _read(key, SceneInstance)
        if instance is not None:
            result[instance.suiteId] = instance
    return result


async def update_instance(
    suite_id: str,
    change: Callable[[SceneInstance], SceneInstance | Awaitable[SceneInstance]],
) -> SceneInstance:
    async def run(current: SceneInstance) -> SceneInstance:
        result = change(current)
        if asyncio.iscoroutine(result):
            result = await result
        result.updatedAt = now_ms()
        return result

    # What the scene gate reads (configState, enabled) changes here: under way until written.
    return await _mutate(
        _key("instance", suite_id), SceneInstance, lambda: SceneInstance(suiteId=suite_id), run,
        around=lambda: clock.changing(suite_id),
    )


async def delete_instance(suite_id: str) -> None:
    key = _key("instance", suite_id)
    async with _lock(key):
        with clock.changing(suite_id):
            await Storage.delete(key)


# ── configuration ────────────────────────────────────────────────────────────


async def get_config(suite_id: str) -> SceneConfigStore:
    return await _read(_key("config", suite_id), SceneConfigStore) or SceneConfigStore(suiteId=suite_id)


async def update_config(
    suite_id: str,
    change: Callable[[SceneConfigStore], SceneConfigStore | Awaitable[SceneConfigStore]],
) -> SceneConfigStore:
    async def run(current: SceneConfigStore) -> SceneConfigStore:
        result = change(current)
        if asyncio.iscoroutine(result):
            result = await result
        # Keep the newest versions; the current one is never dropped.
        if len(result.versions) > MAX_CONFIG_VERSIONS:
            keep = sorted(result.versions, key=lambda item: item.version)[-MAX_CONFIG_VERSIONS:]
            if result.current and all(item.version != result.current for item in keep):
                current_version = next(item for item in result.versions if item.version == result.current)
                keep = [current_version, *keep[1:]]
            result.versions = sorted(keep, key=lambda item: item.version)
        return result

    return await _mutate(_key("config", suite_id), SceneConfigStore, lambda: SceneConfigStore(suiteId=suite_id), run)


# ── operation records ────────────────────────────────────────────────────────


class _RecordList(BaseModel):
    records: list[SceneOperationRecord] = []


async def list_records(suite_id: str) -> list[SceneOperationRecord]:
    stored = await _read(_key("records", suite_id), _RecordList)
    records = stored.records if stored else []
    return sorted(records, key=lambda record: record.startedAt, reverse=True)


async def put_record(record: SceneOperationRecord) -> SceneOperationRecord:
    """Add a record, or replace the one with the same id (an attempt is recorded once)."""

    def change(current: _RecordList) -> _RecordList:
        records = [item for item in current.records if item.id != record.id]
        records.append(record)
        records.sort(key=lambda item: item.startedAt)
        current.records = records[-MAX_RECORDS_PER_SUITE:]
        return current

    await _mutate(_key("records", record.suiteId), _RecordList, _RecordList, change)
    return record


# ── groups ───────────────────────────────────────────────────────────────────


async def get_groups(user_id: str) -> SceneGroups:
    return await _read(_key("groups", user_id), SceneGroups) or SceneGroups()


async def update_groups(
    user_id: str,
    change: Callable[[SceneGroups], SceneGroups | Awaitable[SceneGroups]],
) -> SceneGroups:
    return await _mutate(_key("groups", user_id), SceneGroups, SceneGroups, change)


# ── pins ─────────────────────────────────────────────────────────────────────


async def get_pins(user_id: str) -> Optional[ScenePins]:
    """The user's pins; None until the user first chooses them (the default applies until then)."""
    return await _read(_key("pins", user_id), ScenePins)


async def update_pins(user_id: str, change: Callable[[Optional[ScenePins]], ScenePins]) -> ScenePins:
    """*change* gets the stored pins, None when the user never chose any."""
    key = _key("pins", user_id)
    async with _lock(key):
        result = change(await _read(key, ScenePins))
        await Storage.set(key, result)
        return result


# ── one-off intents ──────────────────────────────────────────────────────────


class _Intent(BaseModel):
    value: str
    expiresAt: int


async def remember_intent(scope: str, intent_id: str, value: str, ttl_seconds: int = 900) -> None:
    await Storage.set(_key("intent", scope, intent_id), _Intent(value=value, expiresAt=now_ms() + ttl_seconds * 1000))


async def recall_intent(scope: str, intent_id: str) -> Optional[str]:
    stored = await _read(_key("intent", scope, intent_id), _Intent)
    if stored is None or stored.expiresAt < now_ms():
        return None
    return stored.value


async def forget_intent(scope: str, intent_id: str) -> None:
    await Storage.delete(_key("intent", scope, intent_id))
