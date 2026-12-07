"""A message keeps the reasoning effort picked for its turn (its ``variant``).

The chat composer sends the level with each message; the runner reads it back
from the stored user message.  Only the reasoning levels are kept.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from flocks.auth.context import API_TOKEN_SERVICE_USER_ID, AuthUser
from flocks.input.events import UserInputEvent
from flocks.server.routes import session as routes
from flocks.session.message import Message, MessageRole
from flocks.session.session import Session


async def _stored_variant(client: AsyncClient, session_id: str, text: str, variant) -> object:
    payload = {"parts": [{"type": "text", "text": text}], "noReply": True}
    if variant is not ...:
        payload["variant"] = variant
    resp = await client.post(f"/api/session/{session_id}/message", json=payload)
    assert resp.status_code == 200, resp.text
    stored = [
        message for message in await Message.list(session_id)
        if message.role == "user" and await Message.get_text_content(message) == text
    ]
    assert len(stored) == 1
    return stored[0].variant


@pytest.mark.asyncio
@pytest.mark.parametrize(("variant", "stored"), [
    ("xhigh", "xhigh"),
    (" Max ", "max"),
    ("turbo", None),
    ("", None),
    (None, None),
    (..., None),
])
async def test_a_message_keeps_only_a_reasoning_level(client: AsyncClient, session_id: str, variant, stored):
    assert await _stored_variant(client, session_id, f"hello {variant!r}", variant) == stored


@pytest.mark.asyncio
async def test_a_variant_that_is_not_text_is_refused_without_a_server_error(client: AsyncClient, session_id: str):
    resp = await client.post(
        f"/api/session/{session_id}/message",
        json={"parts": [{"type": "text", "text": "hi"}], "noReply": True, "variant": {"level": "max"}},
    )
    assert resp.status_code == 422
    assert "Traceback" not in resp.text


@pytest.fixture
async def control_session(monkeypatch):
    user = AuthUser(id=API_TOKEN_SERVICE_USER_ID, username=API_TOKEN_SERVICE_USER_ID, role="admin", status="active")
    monkeypatch.setattr(routes, "require_user", lambda _: user)
    return await Session.create("proj_effort_controls", "/tmp", title="Main")


@pytest.mark.asyncio
async def test_insert_sends_the_picked_level_with_its_message(control_session, monkeypatch):
    direct = AsyncMock(return_value={"status": "queued"})
    scheduled = []
    monkeypatch.setattr(routes, "send_session_message", direct)
    monkeypatch.setattr(routes, "_schedule_background_coro", lambda coro, **_: scheduled.append(coro))
    await routes.send_session_command(
        control_session.id,
        routes.CommandRequest(command="insert", arguments="also check B", variant="low"),
        object(),
    )
    for coro in scheduled:
        await coro
    assert direct.call_args.args[1].variant == "low"


@pytest.mark.asyncio
async def test_steer_queues_the_picked_level_with_its_message(control_session, monkeypatch):
    enqueue = AsyncMock(return_value={"queueID": "queue-1"})
    monkeypatch.setattr(routes, "enqueue_prompt", enqueue)
    monkeypatch.setattr(
        routes, "run_prompt_queue_item_now",
        AsyncMock(return_value={"status": "accepted", "queueID": "queue-1"}),
    )
    await routes.send_session_command(
        control_session.id,
        routes.CommandRequest(command="steer", arguments="do C instead", variant="low"),
        object(),
    )
    assert enqueue.call_args.args[1].variant == "low"


@pytest.mark.asyncio
async def test_a_direct_command_message_keeps_the_picked_level(monkeypatch):
    """/tools answers without the model, but it is still the user's latest
    message: a sub-agent report that arrives after it runs with its level."""
    created = AsyncMock()

    async def write_now(_session_id, write, *, expected_generation=None, expected_agent=None):
        del expected_generation, expected_agent
        return await write()

    async def answer(event, sink):
        await sink.publish_direct_response(event, "Available Tools")

    monkeypatch.setattr("flocks.input.dispatcher.dispatch_user_input", answer)
    monkeypatch.setattr("flocks.session.message.Message.create", created)
    monkeypatch.setattr("flocks.server.routes.event.publish_event", AsyncMock())
    monkeypatch.setattr(routes, "_persist_active_session_write", write_now)
    monkeypatch.setattr(routes, "_publish_context_usage_update", AsyncMock())
    monkeypatch.setattr(routes.Session, "lifecycle_generation", lambda _session_id: 0)
    event = UserInputEvent(
        source_type="webui", sessionID="ses_effort_direct", text="/tools", display_text="/tools", variant=" LOW ",
    )

    await routes._dispatch_sse_input("ses_effort_direct", SimpleNamespace(id="ses_effort_direct"), event, "/tmp/project")

    user_messages = [call for call in created.await_args_list if call.kwargs["role"] == MessageRole.USER]
    assert len(user_messages) == 1
    assert user_messages[0].kwargs.get("variant") == "low"
