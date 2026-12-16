"""
Authentication context helpers for request-scoped user identity.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass
from typing import Optional

from pydantic import BaseModel, Field


API_TOKEN_SERVICE_USER_ID = "api-token-service"


class AuthUser(BaseModel):
    """Current authenticated local user."""

    id: str
    username: str
    role: str = Field(..., description="admin or member")
    status: str = Field("active", description="active or disabled")
    must_reset_password: bool = False
    #: Why the password must be changed before anything else (an account
    #: backend's word: temporary, first_login, expired; None when it gives none).
    password_change_reason: Optional[str] = None
    tenant_ids: tuple[str, ...] = Field(default_factory=tuple)
    asset_groups: tuple[str, ...] = Field(default_factory=tuple)


_current_auth_user: contextvars.ContextVar[Optional[AuthUser]] = contextvars.ContextVar(
    "current_auth_user",
    default=None,
)


def set_current_auth_user(user: Optional[AuthUser]) -> contextvars.Token:
    """Set current request user in context."""

    return _current_auth_user.set(user)


def reset_current_auth_user(token: contextvars.Token) -> None:
    """Reset request user context."""

    _current_auth_user.reset(token)


def get_current_auth_user() -> Optional[AuthUser]:
    """Get current request user from context."""

    return _current_auth_user.get()


_current_auth_session: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "current_auth_session",
    default=None,
)


def set_current_auth_session(session_id: Optional[str]) -> contextvars.Token:
    """Set the login session the current request was authenticated with."""

    return _current_auth_session.set(session_id)


def reset_current_auth_session(token: contextvars.Token) -> None:
    _current_auth_session.reset(token)


def get_current_auth_session() -> Optional[str]:
    """The browser login session behind the current request, if it came with one.

    None for API-token requests and work outside a request.  An account
    backend that keeps its accounts elsewhere passes it on, so the place that
    keeps them can tell who asks for a change rather than take this process's
    word for it.
    """

    return _current_auth_session.get()


@dataclass(frozen=True)
class LoginContext:
    """What a sign-in request says beyond its credentials.

    The login route sets it around ``AuthService.login``; an account backend
    that counts failed sign-ins or limits sessions reads it, and one that does
    neither ignores it.
    """

    #: The address the sign-in came from (as the server sees it).
    client_ip: Optional[str] = None
    #: What this request asks for: end the account's oldest session if the
    #: account is at its session limit. Only an intent (nothing vouches that a
    #: refusal came before): a backend checks the credentials first, then
    #: whether the account is at its limit now, and ends the oldest session
    #: and opens the new one in one step.
    replace_oldest_session: bool = False
    #: With ``replace_oldest_session``: how many of the oldest sessions the
    #: person agreed to end (the number the refusal named). A backend that
    #: would have to end more now refuses again with its new number. 0 is
    #: read as one (what a page that sends no number asked about).
    sessions_to_end: int = 0


_current_login_context: contextvars.ContextVar[Optional[LoginContext]] = contextvars.ContextVar(
    "current_login_context",
    default=None,
)


def set_current_login_context(context: Optional[LoginContext]) -> contextvars.Token:
    return _current_login_context.set(context)


def reset_current_login_context(token: contextvars.Token) -> None:
    _current_login_context.reset(token)


def get_current_login_context() -> LoginContext:
    """The sign-in under way (an empty context outside one)."""

    return _current_login_context.get() or LoginContext()
