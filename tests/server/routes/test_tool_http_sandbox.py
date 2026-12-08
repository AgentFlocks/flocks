"""A tool run over HTTP in a session's context gets the session's sandbox.

The chat loop hands bash/read/write/edit the sandbox when sandbox mode applies;
``/api/tools/{name}/execute``, ``/batch`` and ``/{name}/test`` used to build a
context without it, so the same call ran on the host. With sandbox mode on and
no sandbox -- or no telling whether sandbox mode applies -- the call is refused
(a failed tool result), never run on the host. See also
``test_tool_routes_sandbox.py`` (B02).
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


def _result(response) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    return body["results"][0] if "results" in body else body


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
        raise RuntimeError("failed to connect to the docker API at unix:///var/run/docker.sock")

    _sandboxed(monkeypatch, docker_down)
    session_id, message_id = await _session_and_message()
    seen: list[dict] = []
    with _replace_tool(_capturing_bash(seen)):
        response = await client.post(
            "/api/tools/bash/execute",
            json={"params": {}, "sessionID": session_id, "messageID": message_id},
        )

    result = _result(response)
    assert result["success"] is False
    assert "not run on the host" in result["error"]
    # Docker's failure is named in words of our own, not by its output.
    assert "Cannot connect to the Docker daemon" in result["error"]
    assert "docker.sock" not in result["error"]
    assert seen == []


@pytest.mark.asyncio
async def test_http_call_is_refused_when_whether_the_sandbox_applies_is_unknown(
    client: AsyncClient, monkeypatch
) -> None:
    def malformed(**_kwargs):
        raise TypeError("sandbox.docker.env must be a mapping, got 'sk-live-123'")  # secret-guard: allow (test data)

    monkeypatch.setattr("flocks.sandbox.runtime_status.resolve_sandbox_runtime_status", malformed)
    session_id, message_id = await _session_and_message()
    seen: list[dict] = []
    with _replace_tool(_capturing_bash(seen)):
        response = await client.post(
            "/api/tools/bash/execute",
            json={"params": {}, "sessionID": session_id, "messageID": message_id},
        )

    result = _result(response)
    assert result["success"] is False and "TypeError" in result["error"]
    assert "sk-live-123" not in result["error"]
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
@pytest.mark.parametrize("parallel", [True, False])
async def test_batch_runs_no_sandboxed_call_on_the_host(client: AsyncClient, monkeypatch, parallel) -> None:
    """In a batch the call that needs an unavailable sandbox is refused; a tool with no host reach runs."""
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
    assert response.status_code == 200, response.text
    plain_result, bash_result = response.json()["results"]
    assert plain_result["success"] is True and ran == ["plain"]
    assert bash_result["success"] is False and "not run on the host" in bash_result["error"]
    assert seen == []
