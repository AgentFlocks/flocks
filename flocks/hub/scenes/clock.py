"""When what the scene gate reads last changed.

Whether a suite's workspace and 立即使用 may serve now
(:func:`flocks.hub.scenes.service.runtime_block`) is read one piece after
another: which operation runs, the suite's instance, the catalog's state of its
parts, its workspaces' switches.  Every writer of one of those moves this clock
-- a version for each suite, and one for anything any suite's gate reads -- when
its change begins and again when it ends, and counts as under way in between; a
change made at once (an operation claimed, the catalog told of new content)
moves it once.

A reader takes the mark before reading and compares it after: the same mark,
taken while nothing was under way, means everything it read belongs to one
moment.  Operations run in this one server process, so the clock lives here.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator, NamedTuple, Optional

_LOCK = threading.Lock()
_VERSIONS: dict[Optional[str], int] = {}
_ACTIVE: dict[Optional[str], int] = {}


class Mark(NamedTuple):
    versions: tuple[int, int]
    busy: bool


def mark(suite_id: Optional[str] = None) -> Mark:
    """Where the clock stands for *suite_id* (None: only what every suite's gate reads)."""
    with _LOCK:
        return Mark(
            (_VERSIONS.get(None, 0), _VERSIONS.get(suite_id, 0) if suite_id is not None else 0),
            bool(_ACTIVE.get(None) or (suite_id is not None and _ACTIVE.get(suite_id))),
        )


def changed(suite_id: Optional[str] = None) -> None:
    """A change made at once: to the suite's state (None: to what every suite's gate reads)."""
    with _LOCK:
        _VERSIONS[suite_id] = _VERSIONS.get(suite_id, 0) + 1


@contextmanager
def changing(suite_id: Optional[str] = None) -> Iterator[None]:
    """Around a change that takes a while (a write awaited): under way until it ends, failed or not."""
    with _LOCK:
        _VERSIONS[suite_id] = _VERSIONS.get(suite_id, 0) + 1
        _ACTIVE[suite_id] = _ACTIVE.get(suite_id, 0) + 1
    try:
        yield
    finally:
        with _LOCK:
            left = _ACTIVE.get(suite_id, 1) - 1
            if left > 0:
                _ACTIVE[suite_id] = left
            else:
                _ACTIVE.pop(suite_id, None)
            _VERSIONS[suite_id] = _VERSIONS.get(suite_id, 0) + 1


__all__ = ["Mark", "changed", "changing", "mark"]
