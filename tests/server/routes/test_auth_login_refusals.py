"""The login route with an account backend that counts failed sign-ins and
limits sessions itself (an installed extension's): it stands aside for the
backend's lockout, passes the sign-in's context on, and answers the backend's
refusals in the shape the login page acts on."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from flocks.auth.context import LoginContext, get_current_login_context
from flocks.auth.errors import LoginLocked, SessionLimitReached

pytestmark = pytest.mark.asyncio


def _user(username: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="usr_1", username=username, role="member", status="active", must_reset_password=False,
        created_at=None, updated_at=None, last_login_at=None,
    )


@pytest.fixture
def routes(monkeypatch: pytest.MonkeyPatch):
    from flocks.server.routes import auth as auth_routes

    auth_routes._login_rate_limiter.reset()
    emitted: list[tuple[str, dict]] = []

    async def _emit(event_type: str, payload: dict):
        emitted.append((event_type, payload))

    monkeypatch.setattr(auth_routes, "_emit_auth_audit", _emit)
    monkeypatch.setattr(auth_routes, "should_use_secure_cookie", lambda _request: False)
    monkeypatch.setattr(auth_routes, "set_session_cookie", lambda _response, _session_id, secure=False: None)
    auth_routes.emitted = emitted
    yield auth_routes
    auth_routes._login_rate_limiter.reset()


def _counting_backend(monkeypatch, routes, counts: bool):
    backend = SimpleNamespace(manages_login_attempts=counts)
    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: backend))


def _request():
    return SimpleNamespace(client=SimpleNamespace(host="10.0.0.9"))


async def test_the_sign_in_context_reaches_the_backend(routes, monkeypatch: pytest.MonkeyPatch):
    seen: list[LoginContext] = []

    async def _login(username: str, _password: str):
        seen.append(get_current_login_context())
        return _user(username), "sess_1"

    monkeypatch.setattr(routes.AuthService, "login", _login)
    payload = routes.LoginRequest(username="mia", password="pw-123456", replace_oldest_session=True, sessions_to_end=3)  # secret-guard: allow 误报：测试用的假口令
    await routes.login(payload, Response(), _request())
    # The number of sessions the person agreed to end goes along with the agreement.
    assert seen == [LoginContext(client_ip="10.0.0.9", replace_oldest_session=True, sessions_to_end=3)]
    # Outside a sign-in it is empty again.
    assert get_current_login_context() == LoginContext()


async def test_a_backend_lockout_answers_429_and_this_limiter_stands_aside(routes, monkeypatch: pytest.MonkeyPatch):
    # This process's own bucket for the name and address is locked: a counting backend is asked anyway.
    for _ in range(routes._LOGIN_MAX_FAILURES_PER_USER_AND_IP + 1):
        routes._login_rate_limiter.record_failure(username="mia", ip="10.0.0.9")
    assert routes._login_rate_limiter.check(username="mia", ip="10.0.0.9") is not None
    calls = {"login": 0}

    async def _login(_username: str, _password: str):
        calls["login"] += 1
        if calls["login"] <= 8:
            raise ValueError("用户名或密码错误")
        raise LoginLocked("尝试次数过多，请 15 分钟后再试", retry_after=900)

    monkeypatch.setattr(routes.AuthService, "login", _login)
    _counting_backend(monkeypatch, routes, counts=True)
    payload = routes.LoginRequest(username="mia", password="bad")
    # More failures than this process's own limit: the backend's policy decides, not it.
    for _ in range(8):
        with pytest.raises(HTTPException) as caught:
            await routes.login(payload, Response(), _request())
        assert caught.value.status_code == 400
    with pytest.raises(HTTPException) as caught:
        await routes.login(payload, Response(), _request())
    assert caught.value.status_code == 429
    assert caught.value.headers["Retry-After"] == "900"
    assert caught.value.detail == "尝试次数过多，请 15 分钟后再试"
    assert routes.emitted[-1][0] == "account.login_rate_limited" and routes.emitted[-1][1]["retry_after"] == 900
    assert calls["login"] == 9


async def test_the_context_is_gone_by_the_time_the_audit_runs(routes, monkeypatch: pytest.MonkeyPatch):
    seen: list[LoginContext] = []

    async def _login(_username: str, _password: str):
        raise ValueError("用户名或密码错误")

    async def _emit(event_type: str, payload: dict):
        seen.append(get_current_login_context())

    monkeypatch.setattr(routes.AuthService, "login", _login)
    monkeypatch.setattr(routes, "_emit_auth_audit", _emit)
    with pytest.raises(HTTPException):
        await routes.login(routes.LoginRequest(username="mia", password="bad", replace_oldest_session=True), Response(), _request())
    assert seen == [LoginContext()]


async def test_a_session_limit_answers_409_with_its_code(routes, monkeypatch: pytest.MonkeyPatch):
    async def _login(_username: str, _password: str):
        raise SessionLimitReached("当前账号的登录会话已达到上限")

    monkeypatch.setattr(routes.AuthService, "login", _login)
    with pytest.raises(HTTPException) as caught:
        await routes.login(routes.LoginRequest(username="mia", password="pw-123456"), Response(), _request())  # secret-guard: allow 误报：测试用的假口令
    assert caught.value.status_code == 409
    assert caught.value.detail == {"code": "session_limit", "message": "当前账号的登录会话已达到上限", "sessions_to_end": 1}
    assert routes.emitted[-1][1]["reason"] == "session_limit"
    # Not a guess: no failure counted.
    assert routes._login_rate_limiter._failures == {}


async def test_without_a_counting_backend_this_limiter_still_locks(routes, monkeypatch: pytest.MonkeyPatch):
    async def _login(_username: str, _password: str):
        raise ValueError("用户名或密码错误")

    monkeypatch.setattr(routes.AuthService, "login", _login)
    payload = routes.LoginRequest(username="mia", password="bad")
    codes = []
    for _ in range(routes._LOGIN_MAX_FAILURES_PER_USER_AND_IP + 1):
        with pytest.raises(HTTPException) as caught:
            await routes.login(payload, Response(), _request())
        codes.append(caught.value.status_code)
    assert codes[-1] == 429 and codes[:-1] == [400] * routes._LOGIN_MAX_FAILURES_PER_USER_AND_IP


async def test_a_session_limit_says_how_many_sessions_would_end(routes, monkeypatch: pytest.MonkeyPatch):
    async def _login(_username: str, _password: str):
        raise SessionLimitReached("当前账号的登录会话已达到上限", sessions_to_end=3)

    monkeypatch.setattr(routes.AuthService, "login", _login)
    with pytest.raises(HTTPException) as caught:
        await routes.login(routes.LoginRequest(username="mia", password="pw-123456"), Response(), _request())  # secret-guard: allow 误报：测试用的假口令
    assert caught.value.detail["sessions_to_end"] == 3


async def test_activity_reaches_a_backend_that_records_it(routes, monkeypatch: pytest.MonkeyPatch):
    recorded: list[str] = []

    class Backend:
        @staticmethod
        async def record_activity(session_id: str) -> None:
            recorded.append(session_id)

    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: Backend))
    monkeypatch.setattr(routes, "require_user", lambda request: SimpleNamespace(id="usr_1"))
    request = SimpleNamespace(cookies={"flocks_session": "sess-1"}, client=SimpleNamespace(host="10.0.0.9"))
    response = await routes.record_activity(request)
    assert response.status_code == 204 and recorded == ["sess-1"]
    # A backend that keeps no activity: nothing to do, still 204.
    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: SimpleNamespace()))
    assert (await routes.record_activity(request)).status_code == 204


async def test_activity_survives_a_failing_backend_and_needs_a_signed_in_user(routes, monkeypatch: pytest.MonkeyPatch):
    class Backend:
        @staticmethod
        async def record_activity(_session_id: str) -> None:
            raise RuntimeError("core unreachable")

    monkeypatch.setattr(routes.AuthService, "get_backend", classmethod(lambda cls: Backend))
    request = SimpleNamespace(
        cookies={"flocks_session": "sess-1"}, client=SimpleNamespace(host="10.0.0.9"), state=SimpleNamespace(),
    )
    # Nobody signed in on this request: refused before the backend is asked.
    with pytest.raises(HTTPException) as caught:
        await routes.record_activity(request)
    assert caught.value.status_code == 401
    monkeypatch.setattr(routes, "require_user", lambda _request: SimpleNamespace(id="usr_1"))
    # A missed beat is not the page's problem.
    assert (await routes.record_activity(request)).status_code == 204


async def test_a_password_check_before_a_reset_is_counted_as_a_sign_in(routes, monkeypatch: pytest.MonkeyPatch):
    """dev's reset routes ask the acting account for its password first: with a
    backend that counts failed sign-ins, its lockout decides (from the request's
    address) and this process's limiter stands aside, as at sign-in."""
    user = _user("mia")
    monkeypatch.setattr(routes, "require_user", lambda _request: user)
    for _ in range(routes._LOGIN_MAX_FAILURES_PER_USER_AND_IP + 1):
        routes._login_rate_limiter.record_failure(username="mia", ip="10.0.0.9")
    seen: list[LoginContext] = []
    answers = iter([None, ValueError("当前密码错误"), LoginLocked("尝试次数过多，请 15 分钟后再试", retry_after=900)])

    async def _verify(_user, *, current_password: str):
        seen.append(get_current_login_context())
        answer = next(answers)
        if answer is not None:
            raise answer

    monkeypatch.setattr(routes.AuthService, "verify_current_password", _verify)
    _counting_backend(monkeypatch, routes, counts=True)
    # This process's bucket for the name and address is locked: not asked.
    await routes.require_current_password(_request(), "pw-123456")  # secret-guard: allow 误报：测试用的假口令
    with pytest.raises(HTTPException) as caught:
        await routes.require_current_password(_request(), "bad")
    assert (caught.value.status_code, caught.value.detail) == (400, "当前密码错误")
    with pytest.raises(HTTPException) as caught:
        await routes.require_current_password(_request(), "bad")
    assert caught.value.status_code == 429 and caught.value.headers["Retry-After"] == "900"
    assert caught.value.detail == "尝试次数过多，请 15 分钟后再试"
    assert seen == [LoginContext(client_ip="10.0.0.9")] * 3
    assert get_current_login_context() == LoginContext()

    # Without a counting backend this process's limiter still answers first.
    _counting_backend(monkeypatch, routes, counts=False)
    with pytest.raises(HTTPException) as caught:
        await routes.require_current_password(_request(), "pw-123456")  # secret-guard: allow 误报：测试用的假口令
    assert caught.value.status_code == 429 and len(seen) == 3
