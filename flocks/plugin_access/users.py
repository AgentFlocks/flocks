"""Who asks: the users Flocks knows, as the plugin rules see them.

Plugin rules only mean something where there are several users: the edition
whose account backend creates users.  A single-user install (the open
edition's local backend has its one admin) keeps everything as it was, and
the settings pages do not show the rules.  ``FLOCKS_PLUGIN_ACCESS=on|off``
overrides that, for tests and for turning the rules off.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Optional

from flocks.utils.log import Log

log = Log.create(service="plugin_access.users")

_USER_TTL_S = 10.0


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    role: str = "member"
    active: bool = True

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


#: The id a scheduled task's run nobody is recorded for is judged by
#: (flocks.plugin_access.hook.UNATTENDED): no account, so no account's grants.
UNATTENDED_ID = "unattended-task"


def enabled() -> bool:
    flag = os.environ.get("FLOCKS_PLUGIN_ACCESS", "").strip().lower()
    if flag in {"1", "on", "true", "yes"}:
        return True
    if flag in {"0", "off", "false", "no"}:
        return False
    try:
        from flocks.auth.service import AuthService

        return callable(getattr(AuthService.get_backend(), "create_user", None))
    except Exception:
        return False


def principal_of(user: Any) -> Optional[Principal]:
    """A request's user (``AuthUser``) or an account (``LocalUser``) as a principal."""
    if user is None:
        return None
    user_id = str(getattr(user, "id", "") or "")
    if not user_id:
        return None
    return Principal(
        id=user_id,
        name=str(getattr(user, "username", "") or user_id),
        role=str(getattr(user, "role", "member") or "member"),
        active=str(getattr(user, "status", "active") or "active") == "active",
    )


def current() -> Optional[Principal]:
    """The signed-in user of the request being served (None outside a request)."""
    from flocks.auth.context import get_current_auth_user

    return principal_of(get_current_auth_user())


_one: dict[str, tuple[float, Optional[Principal]]] = {}
_all: tuple[float, dict[str, Principal]] = (0.0, {})


async def list_users(*, fresh: bool = False) -> dict[str, Principal]:
    """Every account by id (cached for a few seconds: checks run on every turn)."""
    global _all
    stamp, cached = _all
    if not fresh and cached and time.monotonic() - stamp < _USER_TTL_S:
        return cached
    from flocks.auth.service import AuthService

    try:
        accounts = await AuthService.list_users()
    except Exception as exc:
        log.warning("plugin_access.list_users_failed", {"error": str(exc)})
        return cached
    users = {p.id: p for p in (principal_of(a) for a in accounts) if p is not None}
    _all = (time.monotonic(), users)
    return users


async def get_user(user_id: Optional[str]) -> Optional[Principal]:
    """One account (None: no such account)."""
    if not user_id:
        return None
    stamp, cached = _all
    if cached and time.monotonic() - stamp < _USER_TTL_S and user_id in cached:
        return cached[user_id]
    hit = _one.get(user_id)
    if hit is not None and time.monotonic() - hit[0] < _USER_TTL_S:
        return hit[1]
    from flocks.auth.service import AuthService

    try:
        principal = principal_of(await AuthService.get_user_by_id(user_id))
    except Exception as exc:
        log.warning("plugin_access.get_user_failed", {"user": user_id, "error": str(exc)})
        return hit[1] if hit is not None else None
    _one[user_id] = (time.monotonic(), principal)
    return principal


def forget() -> None:
    """Drop the cached accounts (after a change to them)."""
    global _all
    _all = (0.0, {})
    _one.clear()
