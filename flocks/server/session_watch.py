"""
Long-lived connections end with the browser session that opened them.

An event stream, a terminal socket or a voice stream is authorised once, when
it opens; the session behind it can end while it is open (signed out,
replaced at the account's session limit, idle or past its lifetime under an
account backend's policy, the account disabled), and the account can change
under it (its role or scope, an administrator demoted by hand or by a
directory group). These helpers check the session again every so often and
end the connection once it no longer signs the account in as it did when the
connection opened. A connection opened with an API token (no browser session)
is left alone.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional

from flocks.auth.context import API_TOKEN_SERVICE_USER_ID
from flocks.utils.log import Log

log = Log.create(service="server.session_watch")

#: How often a long-lived connection asks whether its session still stands.
CHECK_EVERY_SECONDS = 30.0
#: Checks in a row that cannot be answered (the account store unreachable)
#: before the connection ends anyway: a short outage keeps every open
#: connection, a lasting one does not keep them serving unchecked.
MAX_UNANSWERED_CHECKS = 3

_SESSION_COOKIE = "flocks_session"

#: What a connection was authorised as: the account, its role and its scope.
Identity = tuple[str, str, tuple[str, ...], tuple[str, ...]]


def browser_session_of(connection: Any) -> Optional[str]:
    """The browser session a request or WebSocket came with, if any."""
    cookies = getattr(connection, "cookies", None) or {}
    session_id = (cookies.get(_SESSION_COOKIE) or "").strip()
    return session_id or None


def session_to_watch(connection: Any, user: Any) -> Optional[str]:
    """The browser session that authorised ``connection`` as ``user``; None
    for an API token's (a cookie that came along did not authorise it)."""
    if user is not None and getattr(user, "id", None) == API_TOKEN_SERVICE_USER_ID:
        return None
    return browser_session_of(connection)


def identity_of(user: Any) -> Optional[Identity]:
    """What ``user`` is authorised as, compared between checks."""
    if user is None:
        return None
    return (
        str(getattr(user, "id", "") or ""),
        str(getattr(user, "role", "") or ""),
        tuple(sorted(str(v) for v in (getattr(user, "tenant_ids", None) or ()))),
        tuple(sorted(str(v) for v in (getattr(user, "asset_groups", None) or ()))),
    )


async def session_user(session_id: str) -> Any:
    """The account the session signs in now (None: none); raises when the
    account store cannot tell."""
    from flocks.auth.service import AuthService

    return await AuthService.get_user_by_session_id(session_id)


class SessionWatch:
    """Asks at most every ``every`` seconds whether a session still signs its
    account in as ``identity`` (when not given: as the first answer said)."""

    def __init__(
        self,
        session_id: str,
        identity: Optional[Identity] = None,
        every: float = CHECK_EVERY_SECONDS,
        max_unanswered: int = MAX_UNANSWERED_CHECKS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.session_id = session_id
        self.identity = identity
        self.every = every
        self.max_unanswered = max_unanswered
        self._clock = clock
        self._unanswered = 0
        self._checked = clock()

    def due_in(self) -> float:
        """Seconds until the next check is due (0: due now)."""
        return max(0.0, self.every - (self._clock() - self._checked))

    async def ended(self) -> bool:
        """Whether the connection must end, asking only when a check is due."""
        if self.due_in() > 0:
            return False
        return await self.check()

    async def check(self) -> bool:
        """Ask now: True once the session is gone, signs the account in
        differently, or has gone unanswered too many times in a row."""
        self._checked = self._clock()
        try:
            user = await session_user(self.session_id)
        except Exception as exc:  # noqa: BLE001
            self._unanswered += 1
            log.warn("session_watch.check_failed", {"error": str(exc), "unanswered": self._unanswered})
            return self._unanswered >= self.max_unanswered
        self._unanswered = 0
        if user is None:
            return True
        current = identity_of(user)
        if self.identity is None:
            self.identity = current
            return False
        return current != self.identity


async def close_when_session_ends(
    websocket: Any,
    session_id: str,
    *,
    identity: Optional[Identity] = None,
    ended: Optional[asyncio.Event] = None,
    every: float = CHECK_EVERY_SECONDS,
) -> None:
    """Close ``websocket`` (4401) once its session no longer stands; run as a
    task beside the socket's loop.

    ``ended`` is set before the socket closes: the loop drops what it reads
    after that (a read already under way may still hand over a frame the
    browser sent before).
    """
    watch = SessionWatch(session_id, identity=identity, every=every)
    while True:
        await asyncio.sleep(every)
        if not await watch.check():
            continue
        if ended is not None:
            ended.set()
        try:
            await websocket.close(code=4401, reason="session ended")
        except Exception:  # noqa: BLE001 - already closing
            pass
        return
