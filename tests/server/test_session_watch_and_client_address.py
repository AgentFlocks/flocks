"""Long-lived connections end with their browser session (or once the account
is no longer what they were opened as); the client address behind a trusted
proxy is the forwarded one."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from starlette.datastructures import Headers

from flocks.auth.context import API_TOKEN_SERVICE_USER_ID
from flocks.server import client_address, session_watch
from flocks.server.client_address import request_client_ip


def _request(peer: str, forwarded: str = "") -> SimpleNamespace:
    headers = {"x-forwarded-for": forwarded} if forwarded else {}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


def _user(role: str = "admin", user_id: str = "usr_1", tenants=()) -> SimpleNamespace:
    return SimpleNamespace(id=user_id, role=role, tenant_ids=list(tenants), asset_groups=[])


def _answers(monkeypatch: pytest.MonkeyPatch, *answers):
    """session_user answers in turn: a user, None (no session) or an exception."""
    queue = list(answers)
    asked: list[str] = []

    async def _session_user(session_id: str):
        asked.append(session_id)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(session_watch, "session_user", _session_user)
    return asked


def test_a_request_is_taken_at_its_word_unless_it_comes_through_a_trusted_proxy(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(client_address.TRUSTED_PROXIES_ENV, raising=False)
    # Nobody trusted: a claimed forward means nothing.
    assert request_client_ip(_request("203.0.113.9", "10.9.9.9")) == "203.0.113.9"
    monkeypatch.setenv(client_address.TRUSTED_PROXIES_ENV, "127.0.0.1, 10.0.0.11, 10.0.0.12, fd00::/8")
    # Through the pair's proxy: the last hop that is not one of them.
    assert request_client_ip(_request("10.0.0.12", "198.51.100.7")) == "198.51.100.7"
    assert request_client_ip(_request("10.0.0.11", "1.2.3.4, 198.51.100.7, 10.0.0.12")) == "198.51.100.7"
    # Not through a trusted proxy: its own address, whatever it claims.
    assert request_client_ip(_request("198.51.100.20", "10.0.0.11")) == "198.51.100.20"
    # A malformed hop: nothing before it can be told apart.
    assert request_client_ip(_request("10.0.0.11", "1.2.3.4, not-an-address")) == "10.0.0.11"
    # No header at all: the proxy's own.
    assert request_client_ip(_request("10.0.0.11")) == "10.0.0.11"
    assert request_client_ip(_request("fd00::5", "2001:db8::1")) == "2001:db8::1"


def test_a_proxy_that_adds_its_own_header_is_read_after_the_clients(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(client_address.TRUSTED_PROXIES_ENV, "10.0.0.11, 10.0.0.12")
    # HAProxy's option forwardfor adds a header of its own after whatever the client sent.
    headers = Headers(raw=[(b"x-forwarded-for", b"6.6.6.6"), (b"x-forwarded-for", b"198.51.100.7")])
    request = SimpleNamespace(client=SimpleNamespace(host="10.0.0.11"), headers=headers)
    assert request_client_ip(request) == "198.51.100.7"
    headers = Headers(raw=[(b"x-forwarded-for", b"6.6.6.6, 7.7.7.7"), (b"x-forwarded-for", b"198.51.100.8, 10.0.0.12")])
    assert request_client_ip(SimpleNamespace(client=SimpleNamespace(host="10.0.0.11"), headers=headers)) == "198.51.100.8"


@pytest.mark.asyncio
async def test_a_watch_asks_at_most_every_so_often_and_reports_an_ended_session(monkeypatch: pytest.MonkeyPatch):
    asked = _answers(monkeypatch, _user(), None)
    watch = session_watch.SessionWatch("sess-1", identity=session_watch.identity_of(_user()), every=0.0)
    assert await watch.ended() is False
    assert await watch.ended() is True
    assert asked == ["sess-1", "sess-1"]
    slow = session_watch.SessionWatch("sess-2", every=3600)
    assert await slow.ended() is False and asked == ["sess-1", "sess-1"]


@pytest.mark.asyncio
async def test_a_changed_role_or_scope_ends_the_watch(monkeypatch: pytest.MonkeyPatch):
    opened_as = session_watch.identity_of(_user("admin", tenants=["t1", "t2"]))
    # The same account in another order of the same scope is the same.
    _answers(monkeypatch, _user("admin", tenants=["t2", "t1"]), _user("member", tenants=["t1", "t2"]))
    watch = session_watch.SessionWatch("sess-1", identity=opened_as, every=0.0)
    assert await watch.check() is False
    assert await watch.check() is True
    _answers(monkeypatch, _user("admin", tenants=["t1"]))
    assert await session_watch.SessionWatch("sess-1", identity=opened_as, every=0.0).check() is True


@pytest.mark.asyncio
async def test_unanswered_checks_keep_the_connection_only_for_a_while(monkeypatch: pytest.MonkeyPatch):
    down = RuntimeError("store unreachable")
    _answers(monkeypatch, down, down, _user(), down, down, down)
    watch = session_watch.SessionWatch("sess-1", identity=session_watch.identity_of(_user()), every=0.0)
    # A short outage: kept; an answer in between starts the count again.
    assert [await watch.check() for _ in range(3)] == [False, False, False]
    # A lasting one: the third unanswered check in a row ends it.
    assert [await watch.check() for _ in range(3)] == [False, False, True]


@pytest.mark.asyncio
async def test_a_socket_is_marked_ended_then_closed_once_its_session_is_gone(monkeypatch: pytest.MonkeyPatch):
    _answers(monkeypatch, _user(), None)
    events: list[str] = []
    ended = asyncio.Event()

    class Socket:
        async def close(self, code: int, reason: str) -> None:
            events.append(f"close:{code}:{'set' if ended.is_set() else 'unset'}")

    await asyncio.wait_for(
        session_watch.close_when_session_ends(
            Socket(), "sess-1", identity=session_watch.identity_of(_user()), ended=ended, every=0.01,
        ),
        timeout=2,
    )
    assert events == ["close:4401:set"]


def test_an_api_token_connection_is_not_watched():
    cookies = {"flocks_session": "sess-1"}
    connection = SimpleNamespace(cookies=cookies)
    assert session_watch.session_to_watch(connection, _user()) == "sess-1"
    assert session_watch.session_to_watch(connection, _user(user_id=API_TOKEN_SERVICE_USER_ID)) is None
    assert session_watch.session_to_watch(SimpleNamespace(cookies={}), _user()) is None


class _Request:
    def __init__(self, cookies: dict) -> None:
        self.cookies = cookies

    async def is_disconnected(self) -> bool:
        return False


def _stream_parts(monkeypatch: pytest.MonkeyPatch):
    from flocks.server.routes import event as event_routes

    async def _unsubscribe(_queue):
        return None

    monkeypatch.setattr(event_routes.EventBroadcaster.get(), "unsubscribe", _unsubscribe)
    return event_routes


@pytest.mark.asyncio
async def test_the_event_stream_ends_with_its_session(monkeypatch: pytest.MonkeyPatch):
    event_routes = _stream_parts(monkeypatch)
    _answers(monkeypatch, None)

    class Queue:
        async def get(self):
            await asyncio.sleep(0.01)
            return event_routes.create_event("session.updated", {})

    monkeypatch.setattr(
        event_routes, "SessionWatch",
        lambda session_id, identity=None: session_watch.SessionWatch(session_id, identity=identity, every=0.0),
    )
    chunks = []
    async for chunk in event_routes.sse_generator(Queue(), _Request({"flocks_session": "sess-1"}), user=_user()):
        chunks.append(chunk)
    assert "server.connected" in chunks[0] and "server.session_ended" in chunks[-1] and len(chunks) == 2


@pytest.mark.asyncio
async def test_an_event_that_arrives_once_a_check_is_due_waits_for_the_check(monkeypatch: pytest.MonkeyPatch):
    event_routes = _stream_parts(monkeypatch)
    _answers(monkeypatch, None)
    now = [0.0]
    watch = session_watch.SessionWatch("sess-1", identity=session_watch.identity_of(_user()), every=30.0, clock=lambda: now[0])

    class Queue:
        async def get(self):
            now[0] = 31.0  # the event comes in just after the check fell due
            return event_routes.create_event("session.updated", {"secret": "for the old identity"})

    monkeypatch.setattr(event_routes, "SessionWatch", lambda session_id, identity=None: watch)
    chunks = []
    async for chunk in event_routes.sse_generator(Queue(), _Request({"flocks_session": "sess-1"}), user=_user()):
        chunks.append(chunk)
    assert len(chunks) == 2 and "server.session_ended" in chunks[1]
    assert all("for the old identity" not in chunk for chunk in chunks)


@pytest.mark.asyncio
async def test_a_stream_without_a_browser_session_is_not_watched(monkeypatch: pytest.MonkeyPatch):
    event_routes = _stream_parts(monkeypatch)

    async def _session_user(_session_id: str):
        raise AssertionError("an API-token stream has no browser session to check")

    monkeypatch.setattr(session_watch, "session_user", _session_user)
    monkeypatch.setattr(
        event_routes, "SessionWatch",
        lambda session_id, identity=None: session_watch.SessionWatch(session_id, identity=identity, every=0.0),
    )

    class Queue:
        async def get(self):
            await asyncio.sleep(0.01)
            return event_routes.create_event("session.updated", {})

    for request, user in (
        (_Request({}), _user()),
        # A cookie that came along with an API token did not authorise the stream.
        (_Request({"flocks_session": "sess-1"}), _user(user_id=API_TOKEN_SERVICE_USER_ID)),
    ):
        chunks = []
        stream = event_routes.sse_generator(Queue(), request, user=user)
        async for chunk in stream:
            chunks.append(chunk)
            if len(chunks) == 3:
                break
        await stream.aclose()
        assert "server.connected" in chunks[0] and all("server.session_ended" not in c for c in chunks)


@pytest.mark.asyncio
async def test_a_terminal_takes_no_input_once_its_session_ended(monkeypatch: pytest.MonkeyPatch):
    from fastapi import WebSocketDisconnect

    from flocks.server.routes import pty as pty_routes

    admin = _user("admin")
    received: list[str] = []
    closed: list[int] = []

    async def _auth(_websocket):
        return None, None, admin

    guards = []

    async def _connect(_pty_id, _websocket, use_action_lifecycle=False, still_allowed=None):
        guards.append(still_allowed)

        async def _on_message(data):
            received.append(data)

        return {"onMessage": _on_message, "onClose": lambda: None}

    async def _ends_at_once(_websocket, _session_id, *, identity=None, ended=None, every=0.0):
        ended.set()

    class Socket:
        cookies = {"flocks_session": "sess-1"}
        state = SimpleNamespace()

        def __init__(self) -> None:
            self.frames = ["ls\n", "rm -rf /tmp/x\n"]

        async def accept(self) -> None:
            return None

        async def receive_text(self) -> str:
            await asyncio.sleep(0.01)  # the watcher runs while the read waits
            if not self.frames:
                raise WebSocketDisconnect(code=1000)
            return self.frames.pop(0)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            closed.append(code)

    monkeypatch.setattr(pty_routes, "apply_auth_for_request", _auth)
    monkeypatch.setattr(pty_routes, "require_admin", lambda _websocket: admin)
    monkeypatch.setattr(pty_routes, "declared_managed", lambda: False)
    monkeypatch.setattr(pty_routes.Pty, "get", staticmethod(lambda _pty_id: object()))
    monkeypatch.setattr(pty_routes.Pty, "connect", staticmethod(_connect))
    monkeypatch.setattr(pty_routes, "close_when_session_ends", _ends_at_once)
    monkeypatch.setattr(pty_routes, "clear_auth_context", lambda _token: None)
    await asyncio.wait_for(pty_routes.connect_session(Socket(), "pty_1"), timeout=2)
    assert received == []
    # The write itself is guarded too (input that waited on a policy decision).
    assert guards and guards[0] is not None and guards[0]() is False


@pytest.mark.asyncio
async def test_the_compatibility_stream_ends_for_a_demoted_subscriber(monkeypatch: pytest.MonkeyPatch):
    from flocks.server.routes import global_ as global_routes

    event_routes = _stream_parts(monkeypatch)
    admin = _user("admin")
    # Every check sees the account demoted: measured against who subscribed
    # (an administrator), not against the first answer.
    async def _demoted(_session_id: str):
        return _user("member")

    monkeypatch.setattr(session_watch, "session_user", _demoted)
    monkeypatch.setattr(
        event_routes, "SessionWatch",
        lambda session_id, identity=None: session_watch.SessionWatch(session_id, identity=identity, every=0.0),
    )

    class Queue:
        async def get(self):
            await asyncio.sleep(0.01)
            return event_routes.create_event("session.updated", {})

    async def _subscribe(user):
        assert user is admin
        return Queue()

    monkeypatch.setattr(global_routes, "require_user", lambda _request: admin)
    monkeypatch.setattr(global_routes.EventBroadcaster.get(), "subscribe", _subscribe)
    response = await global_routes.get_global_events(_Request({"flocks_session": "sess-1"}))

    async def _read():
        return [chunk async for chunk in response.body_iterator]

    chunks = await asyncio.wait_for(_read(), timeout=2)
    assert len(chunks) == 2 and "server.session_ended" in chunks[1]


@pytest.mark.asyncio
async def test_terminal_input_waiting_on_the_policy_is_not_written_once_the_session_ended(monkeypatch: pytest.MonkeyPatch):
    from flocks.hooks.contracts import HookDecisionAction
    from flocks.hooks.pipeline import HookPipeline
    from flocks.pty.pty import Pty, PtyInputRefused
    from flocks.session import tool_execution

    written: list[str] = []
    outcomes: list[dict] = []
    ended = asyncio.Event()
    patch: dict = {}

    async def _write_async(_pty_id: str, data: str) -> None:
        written.append(data)

    async def _payload(**_kwargs):
        return {}

    async def _gate(_payload, **_kwargs):
        # The policy decides while the session ends, then allows the input (as is, or patched).
        ended.set()
        return SimpleNamespace(decision=SimpleNamespace(action=HookDecisionAction.ALLOW, validated_input_patch=dict(patch) or None))

    async def _after(data):
        outcomes.append(data["outcome"])

    monkeypatch.setattr(Pty, "_write_async", classmethod(lambda cls, pty_id, data: _write_async(pty_id, data)))
    monkeypatch.setattr(tool_execution, "build_session_tool_execution_payload", _payload)
    monkeypatch.setattr("flocks.hooks.tool_gate.run_tool_gate", _gate)
    monkeypatch.setattr(HookPipeline, "run_tool_after", classmethod(lambda cls, data: _after(data)))
    for patch_with in ({}, {"data": "patched\n"}):
        patch.clear()
        patch.update(patch_with)
        ended.clear()
        with pytest.raises(PtyInputRefused):
            await Pty.write("pty_1", "ls\n", use_action_lifecycle=True, still_allowed=lambda: not ended.is_set())
    assert written == []
    # The lifecycle (and the audit trail after it) records the input as not done, not as a success.
    assert [o["status"] for o in outcomes] == ["error", "error"]
    assert {o["error_type"] for o in outcomes} == {"PtyInputRefused"}
    # Without a policy in between, the same check at the write.
    ended.set()
    with pytest.raises(PtyInputRefused):
        await Pty.write("pty_1", "ls\n", use_action_lifecycle=False, still_allowed=lambda: not ended.is_set())
    ended.clear()
    await Pty.write("pty_1", "ls\n", use_action_lifecycle=False, still_allowed=lambda: not ended.is_set())
    assert written == ["ls\n"]
