"""
Sign-in refusals an account backend raises for the login page to act on.

Kept apart from ``flocks.auth.service``: an edition may replace that module
whole, and the login route and the backends must still share these.
"""

from __future__ import annotations


class LoginRefused(ValueError):
    """A sign-in refused for a reason the login page acts on, not bad credentials.

    A ``ValueError`` like every other refusal, so a route that does not know
    the reason still answers it as a failed sign-in.
    """

    code = "refused"


class LoginLocked(LoginRefused):
    """Too many failed sign-ins: refused until ``retry_after`` seconds pass.

    Raised by an account backend that counts failed sign-ins itself
    (``manages_login_attempts``); the login route answers it with 429.
    """

    code = "locked"

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))


class SessionLimitReached(LoginRefused):
    """The account has as many sessions as it may: signing in again with
    ``LoginContext.replace_oldest_session`` ends its ``sessions_to_end``
    oldest (more than one when the limit was lowered under open sessions)."""

    code = "session_limit"

    def __init__(self, message: str, sessions_to_end: int = 1) -> None:
        super().__init__(message)
        self.sessions_to_end = max(1, int(sessions_to_end or 1))
