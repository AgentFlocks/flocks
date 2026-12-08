"""BTW uses ordinary sessions and request-time source context, never forked history."""
from unittest.mock import AsyncMock

import pytest

from flocks.provider.provider import ChatMessage, Provider
from flocks.session.live_context import assemble_live_context, get_or_create_side_session, source_transcript
from flocks.session.message import Message, MessageRole
from flocks.session.session import Session
from flocks.session.agent_inbox import AgentInbox


async def complete(session_id, text):
    msg = await Message.create(session_id, MessageRole.ASSISTANT, content=text)
    await Message.update(session_id, msg.id, finish="stop")
    return msg


@pytest.mark.asyncio
async def test_btw_reuses_child_without_copying_or_reporting():
    parent = await Session.create("proj_btw", "/tmp", title="Main")
    await Message.create(parent.id, MessageRole.USER, content="main task")
    first = await get_or_create_side_session(parent)
    second = await get_or_create_side_session(parent)
    assert first.id == second.id
    assert first.parent_id == parent.id
    assert first.metadata["contextSource"]["sessionID"] == parent.id
    assert not first.memory_enabled
    assert await Message.list(first.id) == []
    assert not AgentInbox.has_pending_reports(parent.id)
    assert await get_or_create_side_session(first) == first


@pytest.mark.asyncio
async def test_new_question_refreshes_source_but_retry_stays_frozen(monkeypatch):
    from flocks.server.routes import event
    monkeypatch.setattr(event, "publish_event", AsyncMock())
    monkeypatch.setattr(Provider, "resolve_model_info", lambda *_: (32000, 4096, None))
    parent = await Session.create("proj_btw_refresh", "/tmp")
    await complete(parent.id, "phase one")
    child = await get_or_create_side_session(parent)
    cache = {}
    local = [ChatMessage(role="user", content="What is happening?")]
    async def request(mid):
        return await assemble_live_context(child, mid, local, provider_id="test", model_id="test", cache=cache)
    first = await request("question1")
    await complete(parent.id, "phase two")
    retry = await request("question1")
    second = await request("question2")
    assert first == retry
    assert "phase two" not in str(first)
    assert "phase two" in str(second)
    assert await Message.list(child.id) == []
    assert len(await Message.list(parent.id)) == 2


@pytest.mark.asyncio
async def test_source_skips_streaming_and_archived_history():
    parent = await Session.create("proj_btw_boundary", "/tmp")
    old = await complete(parent.id, "archived secret")
    await Message.update(parent.id, old.id, compacted=True)
    boundary = await complete(parent.id, "current summary")
    await Message.create(parent.id, MessageRole.ASSISTANT, content="incomplete stream")
    text, last = await source_transcript(parent.id, 8000)
    assert "current summary" in text
    assert "incomplete stream" not in text
    assert "archived secret" not in text
    assert last == boundary.id


@pytest.mark.asyncio
async def test_source_access_checked_on_cached_retry(monkeypatch):
    from flocks.server.routes import event
    monkeypatch.setattr(event, "publish_event", AsyncMock())
    monkeypatch.setattr(Provider, "resolve_model_info", lambda *_: (32000, 4096, None))
    parent = await Session.create("proj_btw_access", "/tmp")
    child = await get_or_create_side_session(parent)
    cache = {}
    await assemble_live_context(child, "q", [], provider_id="x", model_id="x", cache=cache)
    monkeypatch.setattr(Session, "_is_accessible_to_current_user", lambda _: False)
    with pytest.raises(ValueError, match="access was revoked"):
        await assemble_live_context(child, "q", [], provider_id="x", model_id="x", cache=cache)


@pytest.mark.asyncio
async def test_fork_includes_selected_reply_preserves_state_and_ignores_stream():
    parent = await Session.create("proj_btw_fork", "/tmp", title="Original")
    await Message.create(parent.id, MessageRole.USER, content="question")
    selected = await complete(parent.id, "selected answer")
    await complete(parent.id, "later answer")
    await Message.create(parent.id, MessageRole.ASSISTANT, content="unfinished")
    fork = await Session.fork(parent.project_id, parent.id, selected.id, inclusive=True, completed_only=True)
    copied = await Message.list(fork.id)
    assert len(copied) == 2
    assert fork.title == "Original · fork"
    assert copied[-1].finish == "stop"
    assert "completed" not in copied[-1].time
    assert await Message.get_text_content(copied[-1]) == "selected answer"
    full = await Session.fork(parent.project_id, parent.id, completed_only=True)
    assert len(await Message.list(full.id)) == 3
    legacy = await Session.fork(parent.project_id, parent.id, selected.id)
    assert len(await Message.list(legacy.id)) == 1


@pytest.mark.asyncio
async def test_btw_tool_schema_is_empty_even_if_agent_has_tools():
    from flocks.session.runner import SessionRunner
    from types import SimpleNamespace
    runner = object.__new__(SessionRunner)
    runner.session = SimpleNamespace(metadata={"contextSource": {"mode": "live"}})
    assert await runner._build_callable_tool_schema(SimpleNamespace(), []) == []


@pytest.mark.asyncio
async def test_fork_preserves_reasoning_then_final_text_order():
    from flocks.session.message import ReasoningPart, TextPart
    parent = await Session.create("proj_fork_order", "/tmp")
    msg = await complete(parent.id, "")
    await Message.store_part(parent.id, msg.id, ReasoningPart(
        sessionID=parent.id, messageID=msg.id, text="thinking", time={"start": 1, "end": 2}))
    await Message.store_part(parent.id, msg.id, TextPart(
        sessionID=parent.id, messageID=msg.id, text="final answer"))
    original = await Message.parts(msg.id, parent.id)
    fork = await Session.fork(parent.project_id, parent.id)
    copied = (await Message.list(fork.id))[0]
    parts = await Message.parts(copied.id, fork.id)
    assert [(p.type, getattr(p, "text", None)) for p in parts] == [
        (p.type, getattr(p, "text", None)) for p in original]


@pytest.mark.asyncio
async def test_insert_ack_only_clears_messages_read_in_this_step(monkeypatch):
    from flocks.session.runner import SessionRunner
    from flocks.server.routes import event
    publish = AsyncMock()
    monkeypatch.setattr(event, 'publish_event', publish)
    session = await Session.create('proj_insert_ack', '/tmp')
    first = await Message.create(session.id, MessageRole.USER, content='first', part_metadata={'insertPending': True})
    snapshot = list(await Message.parts(first.id, session.id))
    later = await Message.create(session.id, MessageRole.USER, content='later', part_metadata={'insertPending': True})
    runner = object.__new__(SessionRunner)
    runner.session = session
    from flocks.session.runner import RunnerCallbacks
    runner.callbacks = RunnerCallbacks(event_publish_callback=publish)
    runner._pending_insert_parts = snapshot
    await runner._mark_insert_messages_read()
    part = (await Message.parts(first.id, session.id))[0]
    assert part.metadata['insertPending'] is False
    assert part.metadata['insertReadAt'] > 0
    assert (await Message.parts(later.id, session.id))[0].metadata['insertPending'] is True
    acknowledgements = [call for call in publish.await_args_list if call.args[0] == 'message.part.updated']
    assert len(acknowledgements) == 1
    assert acknowledgements[0].args[1]['part']['metadata']['insertPending'] is False


@pytest.mark.asyncio
async def test_btw_uses_shared_projection_past_interrupted_history():
    from flocks.session.message import ToolPart
    parent = await Session.create("proj_btw_projection", "/tmp")
    await Message.create(parent.id, MessageRole.ASSISTANT, content="unfinished")
    await Message.create(parent.id, MessageRole.USER, content="ignored secret", ignored=True)
    latest = await complete(parent.id, "phase three")
    await Message.store_part(parent.id, latest.id, ToolPart(
        sessionID=parent.id, messageID=latest.id, callID="read1", tool="read",
        state={"status": "completed", "input": {}, "output": "old raw secret", "title": "read",
               "time": {"start": 1, "end": 2}, "metadata": {"context_compact_placeholder": "[compacted result]"}}))
    text, boundary = await source_transcript(parent.id, 8000)
    assert boundary == latest.id
    assert "phase three" in text and "[compacted result]" in text
    assert "ignored secret" not in text and "old raw secret" not in text and "unfinished" not in text
