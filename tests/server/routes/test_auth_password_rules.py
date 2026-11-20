"""The password a session must change first, and the rules a new one follows:
an account backend's word where it has one, the runtime's own otherwise."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from flocks.auth.context import AuthUser

pytestmark = pytest.mark.asyncio


@pytest.fixture
def routes():
    from flocks.server.routes import auth as auth_routes

    return auth_routes


def _stored(**fields) -> SimpleNamespace:
    values = dict(id="usr_1", username="mia", role="member", status="active", must_reset_password=False,
                  password_change_reason=None, created_at=None, updated_at=None, last_login_at=None)
    values.update(fields)
    return SimpleNamespace(**values)


async def test_me_says_what_the_session_must_do_first(routes, monkeypatch: pytest.MonkeyPatch):
    async def _by_id(_user_id):
        return _stored()

    monkeypatch.setattr(routes.AuthService, "get_user_by_id", _by_id)
    # The account itself must change nothing; the session it came through must (the policy's first sign-in).
    signed_in = AuthUser(id="usr_1", username="mia", role="member", must_reset_password=True,
                         password_change_reason="first_login")  # secret-guard: allow 误报：改密原因代码，不是口令
    monkeypatch.setattr(routes, "require_user", lambda _request: signed_in)
    me = await routes.me(SimpleNamespace())
    assert (me.must_reset_password, me.password_change_reason) == (True, "first_login")
    monkeypatch.setattr(routes, "require_user", lambda _request: AuthUser(id="usr_1", username="mia", role="member"))
    me = await routes.me(SimpleNamespace())
    assert (me.must_reset_password, me.password_change_reason) == (False, None)


async def test_the_password_rules_are_the_backends_or_the_runtimes(routes, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(routes, "require_user", lambda _request: AuthUser(id="usr_1", username="mia", role="member"))
    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: SimpleNamespace()))
    rules = await routes.password_rules(SimpleNamespace())
    assert rules.model_dump() == {"min_length": 8, "require_lower": False, "require_digit": False,
                                  "require_upper": False, "require_special": False}

    class Backend:
        @staticmethod
        async def password_rules():
            return {"min_length": 12, "require_lower": True, "require_digit": True, "require_upper": True,
                    "require_special": False}

    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: Backend))
    assert (await routes.password_rules(SimpleNamespace())).min_length == 12

    class Broken:
        @staticmethod
        async def password_rules():
            raise RuntimeError("backend unreachable")

    # The backend checks every password it is given anyway: the page falls back to the runtime's rule.
    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: Broken))
    assert (await routes.password_rules(SimpleNamespace())).min_length == 8

    class Unkeepable:
        @staticmethod
        async def password_rules():
            # Longer than a new password may be (ChangePasswordRequest takes 128 at most).
            return {"min_length": 129, "require_lower": True, "require_digit": True, "require_upper": False,
                    "require_special": False}

    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: Unkeepable))
    assert (await routes.password_rules(SimpleNamespace())).model_dump()["min_length"] == 8


def test_a_session_that_must_change_its_password_may_read_the_rules():
    from flocks.server.auth import password_reset_exempt

    assert password_reset_exempt("/api/auth/password-rules")
    assert not password_reset_exempt("/api/session")
