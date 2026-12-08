"""The completion the chat routes publish when the loop ends in an error (BUG-4b1ac481).

A compaction that fails now ends the loop as ``action="error"``.  The loop may
have finished a reply before that (a goal step, a queued message taken after
it): the reply keeps its own finish and the failure gets a completion of its
own.  A failed step's own message (it carries the error) keeps its id.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import flocks.server.routes.event as event_routes
from flocks.provider.provider import Provider
from flocks.server.routes import session as session_routes
from flocks.session.lifecycle.revert import SessionRevert
from flocks.session.message import Message
from flocks.session.session_loop import LoopResult, SessionLoop

FINISHED_REPLY = SimpleNamespace(
    id="msg_reply_done", finish="stop", error=None, tokens=None, providerID="p", modelID="m", time={"created": 1},
)
FAILED_STEP = SimpleNamespace(
    id="msg_step_failed", finish="error", error={"name": "APIError", "data": {"message": "boom"}},
    tokens=None, providerID="p", modelID="m", time={"created": 1},
)


@pytest.mark.asyncio
@pytest.mark.parametrize("last_message, reuses_id", [
    (None, False),
    (FINISHED_REPLY, False),
    (FAILED_STEP, True),
])
async def test_replay_publishes_the_failure_as_its_own_error_completion(monkeypatch, last_message, reuses_id):
    published = []

    async def publish(event_type, properties=None, directory=None):
        published.append((event_type, properties))

    monkeypatch.setattr(event_routes, "publish_event", publish)
    monkeypatch.setattr(SessionRevert, "cleanup", AsyncMock(return_value=None))
    monkeypatch.setattr(Message, "get_text_content", AsyncMock(return_value="text"))
    monkeypatch.setattr(session_routes, "_publish_context_usage_update", AsyncMock(return_value=None))
    monkeypatch.setattr(SessionLoop, "run", AsyncMock(return_value=LoopResult(
        action="error", error="Compaction failed", last_message=last_message,
    )))

    response = await session_routes._run_existing_user_message(
        "ses_replay_error",
        SimpleNamespace(id="ses_replay_error"),
        SimpleNamespace(id="msg_user_replay"),
        "/tmp",
        runtime={"agent_name": "rex", "provider_id": "test-provider", "model_id": "test-model"},
    )

    assert response["finish"] == "error"
    completions = [props["info"] for name, props in published if name == "message.updated"]
    assert len(completions) == 1
    assert completions[0]["finish"] == "error"
    assert completions[0]["parentID"] == "msg_user_replay"
    if reuses_id:
        assert completions[0]["id"] == last_message.id
    else:
        assert completions[0]["id"] not in {FINISHED_REPLY.id, FAILED_STEP.id}


@pytest.mark.asyncio
async def test_chat_route_does_not_relabel_a_reply_the_loop_finished_before_failing(client, monkeypatch):
    published = []

    async def publish(event_type, properties=None, directory=None):
        published.append((event_type, properties))

    monkeypatch.setattr(event_routes, "publish_event", publish)
    monkeypatch.setattr(Message, "get_text_content", AsyncMock(return_value="text"))
    monkeypatch.setattr(session_routes, "_publish_context_usage_update", AsyncMock(return_value=None))
    run = AsyncMock(return_value=LoopResult(action="error", error="Compaction failed", last_message=FINISHED_REPLY))
    monkeypatch.setattr(SessionLoop, "run", run)
    monkeypatch.setattr(Provider, "apply_config", AsyncMock(return_value=None))
    monkeypatch.setattr(Provider, "get", classmethod(lambda _cls, provider_id: SimpleNamespace(id=provider_id)))
    created = await client.post("/api/session", json={"title": "loop error"})
    session_id = created.json()["id"]

    response = await client.post(
        f"/api/session/{session_id}/message",
        json={"parts": [{"type": "text", "text": "继续"}], "model": {"providerID": "p", "modelID": "m"}},
    )

    assert response.status_code == 200, response.text
    run.assert_awaited_once()
    assert response.json()["info"]["finish"] == "error"
    completions = [
        props["info"] for name, props in published
        if name == "message.updated" and props["info"].get("role") == "assistant"
    ]
    assert completions[-1]["finish"] == "error"
    assert completions[-1]["id"] != FINISHED_REPLY.id
