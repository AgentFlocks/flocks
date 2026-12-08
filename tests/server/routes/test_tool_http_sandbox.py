"""A tool run over HTTP in a session's context gets the session's sandbox.

The chat loop hands bash/read/write/edit the sandbox when sandbox mode applies;
``/api/tools/{name}/execute``, ``/batch`` and ``/{name}/test`` used to build a
context without it, so the same call ran on the host.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest
from httpx import AsyncClient

from flocks.session.message import Message, MessageRole
from flocks.session.session import Session
from flocks.tool.registry import Tool, ToolCategory, ToolInfo, ToolRegistry, ToolResult


@contextmanager
def _replace_tool(tool: Tool) -> Iterator[None]:
    ToolRegistry.init()
    existing = ToolRegistry._tools.get(tool.info.name)
    ToolRegistry.register(tool)
    try:
        yield
    finally:
        if existing is not None:
            ToolRegistry._tools[tool.info.name] = existing
        else:
            ToolRegistry._tools.pop(tool.info.name, None)


async def _session_and_message() -> tuple[str, str]:
    session = await Session.create(
        project_id="default", directory=str(Path.cwd()), title="http-sandbox", agent="rex",
    )
    message = await Message.create(
        session_id=session.id, role=MessageRole.USER, content="run", agent="rex",
    )
    return session.id, message.id


def _sandboxed(monkeypatch: pytest.MonkeyPatch, resolve) -> None:
    monkeypatch.setattr(
        "flocks.sandbox.runtime_status.resolve_sandbox_runtime_status",
        lambda **_kwargs: SimpleNamespace(sandboxed=True, tool_policy_metadata={"source": "test"}),
    )
    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", resolve)


def _capturing_bash(seen: list[dict]) -> Tool:
    async def handler(ctx, **_params) -> ToolResult:
        seen.append(dict(ctx.extra or {}))
        return ToolResult(success=True, output="ran")

    return Tool(
        info=ToolInfo(name="bash", description="test bash", category=ToolCategory.SYSTEM),
        handler=handler,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["execute", "test", "batch"])
async def test_http_call_carries_the_session_sandbox(client: AsyncClient, monkeypatch, endpoint) -> None:
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    async def ready(**kwargs):
        assert kwargs["session_key"] == session_id
        return SandboxContext(
            enabled=True,
            session_key=session_id,
            workspace_dir="/tmp/.flocks/sandboxes/http",
            agent_workspace_dir="/tmp",
            workspace_access="none",
            container_name="flocks-sbx-http",
            container_workdir="/workspace",
            docker=SandboxDockerConfig(env={}),
            tools=SandboxToolPolicy(allow=[], deny=[]),
        )

    _sandboxed(monkeypatch, ready)
    session_id, message_id = await _session_and_message()
    seen: list[dict] = []
    context = {"sessionID": session_id, "messageID": message_id, "agent": "rex"}
    with _replace_tool(_capturing_bash(seen)):
        if endpoint == "batch":
            response = await client.post(
                "/api/tools/batch",
                json={"calls": [{"name": "bash", "params": {}}], "parallel": False, **context},
            )
        else:
            response = await client.post(f"/api/tools/bash/{endpoint}", json={"params": {}, **context})

    assert response.status_code == 200, response.text
    assert seen and seen[0]["sandbox"]["container_name"] == "flocks-sbx-http"
    assert seen[0]["sandbox_tool_policy"] == {"source": "test"}


@pytest.mark.asyncio
async def test_http_call_is_refused_when_the_sandbox_cannot_start(client: AsyncClient, monkeypatch) -> None:
    async def docker_down(**_kwargs):
        raise RuntimeError("failed to connect to the docker API")

    _sandboxed(monkeypatch, docker_down)
    session_id, message_id = await _session_and_message()
    seen: list[dict] = []
    with _replace_tool(_capturing_bash(seen)):
        response = await client.post(
            "/api/tools/bash/execute",
            json={"params": {}, "sessionID": session_id, "messageID": message_id},
        )

    assert response.status_code == 409, response.text
    assert "not run on the host" in response.text
    assert seen == []


@pytest.mark.asyncio
async def test_http_call_without_sandbox_mode_runs_as_before(client: AsyncClient, monkeypatch) -> None:
    monkeypatch.setattr(
        "flocks.sandbox.runtime_status.resolve_sandbox_runtime_status",
        lambda **_kwargs: SimpleNamespace(sandboxed=False, tool_policy_metadata={}),
    )
    session_id, message_id = await _session_and_message()
    seen: list[dict] = []
    with _replace_tool(_capturing_bash(seen)):
        response = await client.post(
            "/api/tools/bash/execute",
            json={"params": {}, "sessionID": session_id, "messageID": message_id},
        )

    assert response.status_code == 200, response.text
    assert seen and "sandbox" not in seen[0] and "sandbox_tool_policy" not in seen[0]


@pytest.mark.asyncio
async def test_http_call_runs_as_the_messages_agent(client: AsyncClient, monkeypatch) -> None:
    """The request cannot pick an unsandboxed agent for a sandboxed agent's message."""
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    seen_agents: list[str] = []

    def runtime_for(**kwargs):
        seen_agents.append(kwargs["agent_id"])
        return SimpleNamespace(sandboxed=kwargs["agent_id"] == "secops", tool_policy_metadata={})

    async def ready(**kwargs):
        return SandboxContext(
            enabled=True, session_key=kwargs["session_key"], workspace_dir="/tmp/.flocks/sandboxes/agent",
            agent_workspace_dir="/tmp", workspace_access="none", container_name="flocks-sbx-secops",
            container_workdir="/workspace", docker=SandboxDockerConfig(env={}),
            tools=SandboxToolPolicy(allow=[], deny=[]),
        )

    monkeypatch.setattr("flocks.sandbox.runtime_status.resolve_sandbox_runtime_status", runtime_for)
    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", ready)
    session = await Session.create(
        project_id="default", directory=str(Path.cwd()), title="agent-bound", agent="secops",
    )
    message = await Message.create(session_id=session.id, role=MessageRole.USER, content="run", agent="secops")
    seen: list[dict] = []
    with _replace_tool(_capturing_bash(seen)):
        for agent_field in ({}, {"agent": "rex"}):
            response = await client.post(
                "/api/tools/bash/execute",
                json={"params": {}, "sessionID": session.id, "messageID": message.id, **agent_field},
            )
            assert response.status_code == 200, response.text
    assert seen_agents == ["secops", "secops"]
    assert all(extra["sandbox"]["container_name"] == "flocks-sbx-secops" for extra in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("parallel", [True, False])
async def test_batch_refuses_before_any_call_runs(client: AsyncClient, monkeypatch, parallel) -> None:
    """A batch whose second call needs an unavailable sandbox runs none of its calls."""
    async def docker_down(**_kwargs):
        raise RuntimeError("docker missing")

    _sandboxed(monkeypatch, docker_down)
    session_id, message_id = await _session_and_message()
    ran: list[str] = []

    async def plain_handler(ctx, **_params) -> ToolResult:
        ran.append("plain")
        return ToolResult(success=True, output="ok")

    plain = Tool(
        info=ToolInfo(name="http_batch_plain_tool", description="no host reach", category=ToolCategory.SYSTEM),
        handler=plain_handler,
    )
    seen: list[dict] = []
    with _replace_tool(plain), _replace_tool(_capturing_bash(seen)):
        response = await client.post(
            "/api/tools/batch",
            json={
                "calls": [{"name": "http_batch_plain_tool", "params": {}}, {"name": "bash", "params": {}}],
                "parallel": parallel,
                "sessionID": session_id,
                "messageID": message_id,
            },
        )
    assert response.status_code == 409, response.text
    assert ran == [] and seen == []
