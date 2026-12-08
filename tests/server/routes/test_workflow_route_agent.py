"""The agent a workflow run over HTTP works as is not the caller's to pick freely.

``/api/workflow/{id}/run`` and ``/run-node`` took the request's ``agent`` for the
tool context of the workflow's tools, even for a session whose own agent is
another. Named ``self-improve`` (a hidden agent), a node's file tools reached the
host's skill directory from a sandbox (2026-11-30, review of the B02 fix).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from flocks.session.message import Message, MessageRole
from flocks.session.session import Session
from flocks.workflow.tool_context import cleanup_workflow_tool_context


async def _context(**kwargs):
    from flocks.server.routes.workflow import _build_workflow_tool_context

    return await _build_workflow_tool_context(workflow_id="wf-agent", action_name="run", **kwargs)


@pytest.mark.asyncio
async def test_a_sessions_workflow_runs_as_the_sessions_agent(tmp_path: Path):
    session = await Session.create(project_id="default", directory=str(tmp_path), title="s", agent="rex")
    message = await Message.create(session_id=session.id, role=MessageRole.USER, content="run", agent="rex")

    ctx = await _context(session_id=session.id, message_id=message.id, agent="self-improve")

    assert ctx.agent == "rex"


@pytest.mark.asyncio
async def test_without_a_session_a_hidden_agent_is_not_taken():
    ctx = await _context(agent="self-improve")
    try:
        assert ctx.agent == "rex"
    finally:
        await cleanup_workflow_tool_context(ctx)


@pytest.mark.asyncio
async def test_without_a_session_an_agent_a_member_may_pick_is_kept():
    from flocks.agent.registry import Agent

    agents = await Agent.list()
    visible = next(a.name for a in agents if not a.hidden and a.name != "rex")
    ctx = await _context(agent=visible)
    try:
        assert ctx.agent == visible
    finally:
        await cleanup_workflow_tool_context(ctx)


@pytest.mark.asyncio
async def test_a_session_bound_to_a_hidden_agent_is_refused_to_a_member(tmp_path: Path):
    # The agent test entry creates such a session, owned by whoever started the test.
    from fastapi import HTTPException

    from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user

    member = AuthUser(id="usr_member", username="member", role="member", status="active")
    admin = AuthUser(id="usr_admin", username="admin", role="admin", status="active")
    session = await Session.create(
        project_id="default", directory=str(tmp_path), title="[Test] self-improve", agent="self-improve",
        owner_user_id=member.id, owner_username=member.username,
    )
    message = await Message.create(session_id=session.id, role=MessageRole.USER, content="run", agent="self-improve")

    token = set_current_auth_user(member)
    try:
        with pytest.raises(HTTPException) as refused:
            await _context(session_id=session.id)
        assert refused.value.status_code == 403
        # Refused before anything was written into the session (no synthetic message).
        assert [m.id for m in await Message.list(session.id)] == [message.id]
    finally:
        reset_current_auth_user(token)

    # An admin's own such session runs as its agent.
    session = await Session.create(
        project_id="default", directory=str(tmp_path), title="[Test] self-improve", agent="self-improve",
        owner_user_id=admin.id, owner_username=admin.username,
    )
    message = await Message.create(session_id=session.id, role=MessageRole.USER, content="run", agent="self-improve")
    token = set_current_auth_user(admin)
    try:
        ctx = await _context(session_id=session.id, message_id=message.id)
        assert ctx.agent == "self-improve"
    finally:
        reset_current_auth_user(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("definition", ["disabled", "made visible"])
async def test_self_improve_stays_reserved_whatever_its_definition_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, definition: str,
):
    # Host paths open to it by name (flocks.tool.path_utils), not by its definition.
    from types import SimpleNamespace

    from fastapi import HTTPException

    from flocks.agent.registry import Agent, may_act_as
    from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user

    real_get = Agent.get

    async def get(name: str):
        if name == "self-improve":
            return None if definition == "disabled" else SimpleNamespace(name="self-improve", hidden=False)
        return await real_get(name)

    monkeypatch.setattr(Agent, "get", get)
    member = AuthUser(id="usr_member", username="member", role="member", status="active")
    admin = AuthUser(id="usr_admin", username="admin", role="admin", status="active")

    assert await may_act_as("self-improve", member) is False
    assert await may_act_as("self-improve", admin) is True
    assert await may_act_as("self-improve", None) is True

    token = set_current_auth_user(member)
    try:
        if definition == "made visible":
            with pytest.raises(HTTPException) as refused:
                await _context(agent="self-improve")
            assert refused.value.status_code == 403
        session = await Session.create(
            project_id="default", directory=str(tmp_path), title="old test session", agent="self-improve",
            owner_user_id=member.id, owner_username=member.username,
        )
        with pytest.raises(HTTPException) as refused:
            await _context(session_id=session.id)
        assert refused.value.status_code == 403
    finally:
        reset_current_auth_user(token)
