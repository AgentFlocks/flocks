from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from flocks.auth.context import AuthUser, API_TOKEN_SERVICE_USER_ID
from flocks.server.routes import session as routes
from flocks.session.session import Session
from flocks.session.message import Message


@pytest.fixture
async def parent(monkeypatch):
    user = AuthUser(id=API_TOKEN_SERVICE_USER_ID, username=API_TOKEN_SERVICE_USER_ID, role="admin", status="active")
    monkeypatch.setattr(routes, "require_user", lambda _: user)
    return await Session.create("proj_controls", "/tmp", title="Main")


@pytest.mark.asyncio
async def test_insert_uses_direct_message_path_not_prompt_queue(parent, monkeypatch):
    direct = AsyncMock(return_value={"status": "queued"})
    queue = AsyncMock()
    scheduled = []
    monkeypatch.setattr(routes, "send_session_message", direct)
    monkeypatch.setattr(routes, "enqueue_prompt", queue)
    monkeypatch.setattr(routes, "_schedule_background_coro", lambda coro, **_: scheduled.append(coro))
    response = await routes.send_session_command(parent.id, routes.CommandRequest(command="insert", arguments="new direction"), object())
    for coro in scheduled:
        await coro
    assert response["action"] == "insert"
    direct.assert_awaited_once()
    assert direct.call_args.args[1].parts[0]["text"] == "new direction"
    queue.assert_not_awaited()


@pytest.mark.asyncio
async def test_steer_enqueues_then_runs_exact_item(parent, monkeypatch):
    calls = []
    async def enqueue(*_):
        calls.append("enqueue")
        return {"queueID": "queue-123"}
    async def run_now(sid, qid, request):
        calls.append((sid, qid))
        return {"status": "accepted", "queueID": qid}
    monkeypatch.setattr(routes, "enqueue_prompt", enqueue)
    monkeypatch.setattr(routes, "run_prompt_queue_item_now", run_now)
    response = await routes.send_session_command(parent.id, routes.CommandRequest(command="steer", arguments="replacement"), object())
    assert calls == ["enqueue", (parent.id, "queue-123")]
    assert response["action"] == "steer"


@pytest.mark.asyncio
async def test_btw_reopens_and_only_sends_to_child(parent, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(routes, "send_session_message_async", send)
    opened = await routes.send_session_command(parent.id, routes.CommandRequest(command="btw"), object())
    asked = await routes.send_session_command(parent.id, routes.CommandRequest(command="btw", arguments="why?"), object())
    assert opened["sessionID"] == asked["sessionID"] != parent.id
    assert send.await_count == 1
    assert send.call_args.args[0] == opened["sessionID"]
    assert await Message.list(parent.id) == []


@pytest.mark.asyncio
async def test_fork_command_uses_existing_fork(parent, monkeypatch):
    fork = AsyncMock(return_value=SimpleNamespace(id="fork-id"))
    monkeypatch.setattr(routes, "fork_session", fork)
    result = await routes.send_session_command(parent.id, routes.CommandRequest(command="fork"), object())
    assert result["sessionID"] == "fork-id"
    assert fork.call_args.args[2].completedOnly is True


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["insert", "steer"])
async def test_control_requires_text(parent, command):
    with pytest.raises(HTTPException) as exc:
        await routes.send_session_command(parent.id, routes.CommandRequest(command=command), object())
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_queue_drain_does_not_borrow_stopped_execution_lease(parent, monkeypatch):
    from flocks.session.ownership import SessionExecutionLease, current_lease
    from flocks.session.interaction_queue import InteractionQueue
    from flocks.project.instance import Instance

    await InteractionQueue.enqueue(parent.id, parts=[{"type": "text", "text": "replacement"}])
    monkeypatch.setattr(routes, "_publish_prompt_queue", AsyncMock())
    monkeypatch.setattr(routes, "_prepare_session_agent_before_bootstrap", AsyncMock(return_value=(parent, None)))
    monkeypatch.setattr(routes, "_resolve_session_working_directory", AsyncMock(return_value="/tmp"))
    async def provide(*, directory, init, fn):
        await fn()
    async def dispatch(*args):
        assert current_lease(parent.id) is None
        fresh = await SessionExecutionLease.acquire(parent.id)
        assert fresh is not None
        async with fresh:
            fresh.require_owned()
    monkeypatch.setattr(Instance, "provide", provide)
    dispatched = AsyncMock(side_effect=dispatch)
    monkeypatch.setattr(routes, "_dispatch_sse_input", dispatched)
    old = await SessionExecutionLease.acquire(parent.id)
    async with old:
        await old.release()
        assert current_lease(parent.id) is old
        assert await routes._drain_prompt_queue_locked(parent.id, "/tmp")
    dispatched.assert_awaited_once()


@pytest.mark.asyncio
async def test_fork_endpoint_creates_visible_independent_session(parent):
    result = await routes.fork_session(parent.id, object(), routes.ForkRequest(completedOnly=True))
    fork = await Session.get_by_id(result.id)
    assert fork.parent_id is None
    assert fork.metadata['forkedFrom']['sessionID'] == parent.id
    user = AuthUser(id=API_TOKEN_SERVICE_USER_ID, username=API_TOKEN_SERVICE_USER_ID, role='admin', status='active')
    visible, _ = routes._eligible_session_list(
        [fork], user, {parent.project_id}, set(), session_status='active', roots=True, manager=True)
    assert [s.id for s in visible] == [fork.id]


@pytest.mark.asyncio
async def test_btw_preserves_selected_model_when_opened_before_question(parent):
    opened = await routes.send_session_command(parent.id, routes.CommandRequest(command='btw', model='test-provider/test-model'), object())
    side = await Session.get_by_id(opened['sessionID'])
    assert (side.provider, side.model, side.model_pinned) == ('test-provider', 'test-model', True)
    assert await Message.list(side.id) == []
