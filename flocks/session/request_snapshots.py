"""Recorded model requests, kept apart from the message parts.

A request snapshot (``build_request_snapshot``) is up to a million characters
per model request.  Kept inside the step-start part, it was read with every
load of the session, rewritten with every timing update, and outlived the
messages it copies.  Here each request is one storage document, read only when
someone opens that request; the step-start part keeps the snapshot without its
``payload``.  A session keeps its newest ``MAX_PER_SESSION`` requests, and a
request goes when a message it may contain is removed (deleted, cleared or
expired by retention): every request recorded since that message was created.

A step-start written before this module (11-29 to 11-30 dev builds) carries
the payload inline.  It is not served: the removals above do not reach it.
"""

from __future__ import annotations

from typing import Any, Optional

from flocks.storage.storage import Storage
from flocks.utils.log import Log

log = Log.create(service="session.request_snapshots")

PREFIX = "request_snapshot"
MAX_PER_SESSION = 50


def session_prefix(session_id: str) -> str:
    return f"{PREFIX}:{session_id}:"


def _key(session_id: str, recorded_at: Any, part_id: str) -> str:
    return f"{session_prefix(session_id)}{int(recorded_at or 0):013d}:{part_id}"


def _recorded_at(key: str, prefix: str) -> int:
    return int(key[len(prefix):].split(":", 1)[0])


def describe(snapshot: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """What the step-start part keeps of a request: everything but the payload."""
    if snapshot is None:
        return None
    return {key: value for key, value in snapshot.items() if key != "payload"}


async def save(session_id: str, part_id: str, snapshot: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Store the request's payload, dropping the oldest past the cap in the same write."""
    key = _key(session_id, snapshot.get("recordedAt"), part_id)
    keys = sorted(set(await Storage.list_keys(session_prefix(session_id))) | {key})
    await Storage.mutate_many(
        set_entries=[(key, snapshot.get("payload"), "json")],
        delete_keys=keys[:-MAX_PER_SESSION] if len(keys) > MAX_PER_SESSION else [],
    )
    return describe(snapshot)


async def load(session_id: str, part_id: str, recorded: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The whole request for a step-start's ``requestInput``; None once it is gone."""
    if "payload" in recorded:
        return None  # inline, from before requests were kept apart: see the module notes
    payload = await Storage.get(_key(session_id, recorded.get("recordedAt"), part_id))
    if payload is None:
        return None
    return {**recorded, "payload": payload}


async def copy(source_session: str, source_part: str, session_id: str, part_id: str,
               recorded: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A forked step-start's request, stored under the fork's ids; None once it is gone."""
    whole = await load(source_session, source_part, recorded)
    if whole is None:
        return None
    return await save(session_id, part_id, whole)


async def kept(session_id: str) -> set[str]:
    """Part ids whose request is still stored."""
    return {key.rsplit(":", 1)[1] for key in await Storage.list_keys(session_prefix(session_id))}


async def forget_since(session_id: str, since: Optional[int]) -> int:
    """Remove the requests recorded at or after ``since`` (all of them for None).

    A request copies the conversation up to it, so one recorded after a message
    was created may hold that message: it goes when the message goes.  Called
    after the message is removed; a failure is logged, the removal stands.
    """
    prefix = session_prefix(session_id)
    try:
        keys = await Storage.list_keys(prefix)
        if since is not None:
            keys = [key for key in keys if _recorded_at(key, prefix) >= since]
        if keys:
            await Storage.mutate_many(delete_keys=keys)
        return len(keys)
    except Exception as exc:
        log.error("request_snapshot.forget_failed", {"session_id": session_id, "since": since, "error": str(exc)})
        return 0


def earliest_created(messages: Any) -> Optional[int]:
    """The earliest ``time.created`` among message infos (objects or dicts); 0 if one has none."""
    earliest = None
    for message in messages:
        time = message.get("time") if isinstance(message, dict) else getattr(message, "time", None)
        created = time.get("created") if isinstance(time, dict) else None
        created = int(created) if isinstance(created, (int, float)) else 0
        earliest = created if earliest is None else min(earliest, created)
    return earliest
