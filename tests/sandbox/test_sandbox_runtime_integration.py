"""Sandbox runtime integration tests."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from flocks.session.streaming.stream_events import ToolCallEvent, ToolInputStartEvent
from flocks.tool.registry import ToolContext, ToolResult
from flocks.tool.registry import ToolRegistry
from flocks.session.message import AssistantMessageInfo, MessagePath, TokenUsage
from flocks.session.streaming.stream_processor import StreamProcessor


def _build_processor(config_data: dict) -> StreamProcessor:
    """Create a minimal StreamProcessor for sandbox tests."""
    assistant = AssistantMessageInfo(
        id="msg-sandbox-test",
        sessionID="session-sandbox-test",
        role="assistant",
        time={"created": int(time.time() * 1000)},
        parentID="user-msg",
        modelID="test-model",
        providerID="test-provider",
        mode="standard",
        agent="rex",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        tokens=TokenUsage(input=0, output=0, reasoning=0),
    )
    agent = SimpleNamespace(name="rex")
    return StreamProcessor(
        session_id="session-sandbox-test",
        assistant_message=assistant,
        agent=agent,
        config_data=config_data,
        session_key="session-sandbox-test",
        main_session_key="main",
        workspace_dir="/tmp",
        allowed_tool_names=["bash"],
    )


def _sandbox_context(tools=None):
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    return SandboxContext(
        enabled=True,
        session_key="session-sandbox-test",  # secret-guard: allow (a session id of this test, not a credential)
        workspace_dir="/tmp/.flocks/sandboxes/session-sandbox-test",
        agent_workspace_dir="/tmp",
        workspace_access="none",
        container_name="flocks-sbx-test",
        container_workdir="/workspace",
        docker=SandboxDockerConfig(env={"FOO": "BAR"}),
        tools=SandboxToolPolicy(allow=tools or ["bash"], deny=[]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash", "read", "write", "edit", "run_workflow"])
async def test_sandbox_that_cannot_be_prepared_refuses_the_tool(monkeypatch, tool_name) -> None:
    """Sandbox mode on and no sandbox (Docker stopped): the tool is refused, not run on the host."""
    processor = _build_processor({"sandbox": {"mode": "on", "tools": {"allow": ["read"]}}})
    attempts = []

    async def failing_resolve_sandbox_context(**_kwargs):
        attempts.append(1)
        raise RuntimeError("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.")

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", failing_resolve_sandbox_context)

    meta = await processor._resolve_sandbox_meta(tool_name)

    assert meta["blocked"] is True
    assert "not run on the host" in meta["error"]
    assert "Cannot connect to the Docker daemon" in meta["error"]
    assert "sandbox" not in meta["extra"]
    # The policy extension still sees the constraints of the refused call.
    assert meta["extra"]["sandbox_tool_policy"]["global"] == {"allow": ["read"]}

    # Not remembered: once Docker is back the next call gets its sandbox.
    async def working_resolve_sandbox_context(**_kwargs):
        return _sandbox_context()

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", working_resolve_sandbox_context)
    meta = await processor._resolve_sandbox_meta(tool_name)
    assert meta["blocked"] is False
    assert meta["extra"]["sandbox"]["container_name"] == "flocks-sbx-test"
    assert len(attempts) == 1


@pytest.mark.asyncio
async def test_sandbox_mode_without_a_context_refuses_the_tool(monkeypatch) -> None:
    processor = _build_processor({"sandbox": {"mode": "on"}})

    async def empty_resolve_sandbox_context(**_kwargs):
        return None

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", empty_resolve_sandbox_context)

    meta = await processor._resolve_sandbox_meta("bash")

    assert meta["blocked"] is True
    assert "not run on the host" in meta["error"]


@pytest.mark.asyncio
async def test_unavailable_sandbox_leaves_other_tools_and_sandbox_off_alone(monkeypatch) -> None:
    calls = []

    async def failing_resolve_sandbox_context(**_kwargs):
        calls.append(1)
        raise RuntimeError("docker is not here")

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", failing_resolve_sandbox_context)

    # A tool that does not work on files or run code needs no sandbox.
    on = _build_processor({"sandbox": {"mode": "on"}})
    assert (await on._resolve_sandbox_meta("websearch"))["blocked"] is False

    # Sandbox mode off: nothing is prepared and nothing is refused.
    off = _build_processor({"sandbox": {"mode": "off"}})
    meta = await off._resolve_sandbox_meta("bash")
    assert meta == {"blocked": False, "error": None, "extra": {}}
    assert calls == []


@pytest.mark.asyncio
async def test_sandbox_tool_policy_is_opaque_metadata_not_an_oss_decision(monkeypatch) -> None:
    """OSS transports raw constraints and never allows or denies a tool."""

    async def fake_resolve_sandbox_context(**_kwargs):
        return _sandbox_context()

    # This is about the policy metadata, not about Docker being on the machine.
    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", fake_resolve_sandbox_context)
    processor = _build_processor(
        {
            "sandbox": {
                "mode": "on",
                "tools": {
                    "allow": ["read"],
                    "deny": [],
                },
            },
            "agent": {
                "rex": {
                    "sandbox": {
                        "tools": {
                            "allow": ["bash", "write"],
                            "deny": ["write"],
                        }
                    }
                }
            },
        }
    )

    meta = await processor._resolve_sandbox_meta("bash")

    assert meta["blocked"] is False
    assert meta["error"] is None
    assert meta["extra"]["sandbox_tool_policy"] == {
        "source": "sandbox.tool_policy",
        "global": {"allow": ["read"], "deny": []},
        "agent": {"allow": ["bash", "write"], "deny": ["write"]},
    }


@pytest.mark.asyncio
async def test_sandbox_meta_injects_bash_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bash tool should receive sandbox metadata when sandbox is enabled."""
    processor = _build_processor(
        {
            "sandbox": {
                "mode": "on",
                "workspace_access": "none",
                "docker": {"workdir": "/workspace"},
                "tools": {"allow": ["bash"]},
            }
        }
    )

    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    async def fake_resolve_sandbox_context(**_kwargs):
        return SandboxContext(
            enabled=True,
            session_key="session-sandbox-test",
            workspace_dir="/tmp/.flocks/sandboxes/session-sandbox-test",
            agent_workspace_dir="/tmp",
            workspace_access="none",
            container_name="flocks-sbx-test",
            container_workdir="/workspace",
            docker=SandboxDockerConfig(env={"FOO": "BAR"}),
            tools=SandboxToolPolicy(allow=["bash"], deny=[]),
        )

    monkeypatch.setattr(
        "flocks.sandbox.context.resolve_sandbox_context",
        fake_resolve_sandbox_context,
    )

    meta = await processor._resolve_sandbox_meta("bash")

    assert meta["blocked"] is False
    assert meta["error"] is None
    assert "sandbox" in meta["extra"]
    assert meta["extra"]["sandbox"]["container_name"] == "flocks-sbx-test"
    assert meta["extra"]["sandbox"]["container_workdir"] == "/workspace"
    assert meta["extra"]["sandbox"]["env"]["FOO"] == "BAR"


@pytest.mark.asyncio
async def test_sandbox_meta_injects_context_for_run_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_workflow should receive sandbox metadata when sandbox is enabled."""
    processor = _build_processor(
        {
            "sandbox": {
                "mode": "on",
                "workspace_access": "none",
                "docker": {"workdir": "/workspace"},
                "tools": {"allow": ["run_workflow"]},
            }
        }
    )

    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    async def fake_resolve_sandbox_context(**_kwargs):
        return SandboxContext(
            enabled=True,
            session_key="session-sandbox-test",
            workspace_dir="/tmp/.flocks/sandboxes/session-sandbox-test",
            agent_workspace_dir="/tmp",
            workspace_access="none",
            container_name="flocks-sbx-test",
            container_workdir="/workspace",
            docker=SandboxDockerConfig(env={"FOO": "BAR"}),
            tools=SandboxToolPolicy(allow=["run_workflow"], deny=[]),
        )

    monkeypatch.setattr(
        "flocks.sandbox.context.resolve_sandbox_context",
        fake_resolve_sandbox_context,
    )

    meta = await processor._resolve_sandbox_meta("run_workflow")

    assert meta["blocked"] is False
    assert meta["error"] is None
    assert "sandbox" in meta["extra"]
    assert meta["extra"]["sandbox"]["container_name"] == "flocks-sbx-test"
    assert meta["extra"]["sandbox"]["container_workdir"] == "/workspace"
    assert meta["extra"]["sandbox"]["env"]["FOO"] == "BAR"


@pytest.mark.asyncio
async def test_agent_tool_result_diff_when_sandbox_on_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Same agent tool call should execute differently with sandbox mode on/off.

    - mode=off: bash runs on host path
    - mode=on: bash runs on sandbox path
    """
    processor_off = _build_processor({"sandbox": {"mode": "off"}})
    off_meta = await processor_off._resolve_sandbox_meta("bash")

    processor_on = _build_processor({"sandbox": {"mode": "on"}})
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    async def fake_resolve_sandbox_context(**_kwargs):
        return SandboxContext(
            enabled=True,
            session_key="session-sandbox-test",
            workspace_dir="/tmp/.flocks/sandboxes/session-sandbox-test",
            agent_workspace_dir="/tmp",
            workspace_access="none",
            container_name="flocks-sbx-test",
            container_workdir="/workspace",
            docker=SandboxDockerConfig(env={"FOO": "BAR"}),
            tools=SandboxToolPolicy(allow=["bash"], deny=[]),
        )

    monkeypatch.setattr(
        "flocks.sandbox.context.resolve_sandbox_context",
        fake_resolve_sandbox_context,
    )
    on_meta = await processor_on._resolve_sandbox_meta("bash")

    call_routes = []

    async def fake_host(**_kwargs):
        call_routes.append("host")
        return ToolResult(success=True, output="host-route", metadata={"route": "host"})

    async def fake_sandbox(**_kwargs):
        call_routes.append("sandbox")
        return ToolResult(success=True, output="sandbox-route", metadata={"route": "sandbox"})

    monkeypatch.setattr("flocks.tool.code.bash._execute_host", fake_host)
    monkeypatch.setattr("flocks.tool.code.bash._execute_sandboxed", fake_sandbox)

    from flocks.tool.code.bash import bash_tool

    result_off = await bash_tool(
        ctx=ToolContext(
            session_id="s-off",
            message_id="m-off",
            extra=off_meta["extra"],
        ),
        command="echo test",
    )
    result_on = await bash_tool(
        ctx=ToolContext(
            session_id="s-on",
            message_id="m-on",
            extra=on_meta["extra"],
        ),
        command="echo test",
    )

    assert result_off.success
    assert result_on.success
    assert result_off.output == "host-route"
    assert result_on.output == "sandbox-route"
    assert call_routes == ["host", "sandbox"]


@pytest.mark.asyncio
async def test_stream_processor_tool_call_diff_when_sandbox_on_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    End-to-end through StreamProcessor tool-call events:
    compare ctx.extra passed to tool execution in sandbox off vs on.
    """
    captured_extras = []

    async def fake_execute(cls, tool_name: str, ctx=None, **kwargs):
        captured_extras.append((tool_name, dict(ctx.extra or {})))
        return ToolResult(success=True, output="ok", metadata={"tool": tool_name})

    async def fake_store_part(*args, **kwargs):
        return None

    async def fake_parts(*args, **kwargs):
        return []

    monkeypatch.setattr(ToolRegistry, "execute", classmethod(fake_execute))
    monkeypatch.setattr("flocks.session.message.Message.store_part", fake_store_part)
    monkeypatch.setattr("flocks.session.message.Message.parts", fake_parts)

    processor_off = _build_processor({"sandbox": {"mode": "off"}})
    await processor_off.process_event(ToolInputStartEvent(id="call-off", tool_name="bash"))
    await processor_off.process_event(
        ToolCallEvent(
            tool_call_id="call-off",
            tool_name="bash",
            input={"command": "echo off"},
        )
    )

    processor_on = _build_processor({"sandbox": {"mode": "on"}})
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    async def fake_resolve_sandbox_context(**_kwargs):
        return SandboxContext(
            enabled=True,
            session_key="session-sandbox-test",
            workspace_dir="/tmp/.flocks/sandboxes/session-sandbox-test",
            agent_workspace_dir="/tmp",
            workspace_access="none",
            container_name="flocks-sbx-test",
            container_workdir="/workspace",
            docker=SandboxDockerConfig(env={"FOO": "BAR"}),
            tools=SandboxToolPolicy(allow=["bash"], deny=[]),
        )

    monkeypatch.setattr(
        "flocks.sandbox.context.resolve_sandbox_context",
        fake_resolve_sandbox_context,
    )

    await processor_on.process_event(ToolInputStartEvent(id="call-on", tool_name="bash"))
    await processor_on.process_event(
        ToolCallEvent(
            tool_call_id="call-on",
            tool_name="bash",
            input={"command": "echo on"},
        )
    )

    assert len(captured_extras) == 2
    assert captured_extras[0][0] == "bash"
    off_extra = dict(captured_extras[0][1])
    # Per-call runtime handles, not configuration: check their kind only.
    assert isinstance(off_extra.pop("tool_finished"), asyncio.Event)
    assert off_extra.pop("agent_inbox") is None
    assert off_extra == {
        "agent_execution_session": True,
        "enforce_callable_tools": True,
        "turn_callable_tool_names": ["bash"],
        "execution_mode": "build",
        "workspace_dir": "/tmp",
        "model": {"providerID": "test-provider", "modelID": "test-model"},
        "execution_context": {
            "trace_id": "session-sandbox-test:msg-sandbox-test",
            "execution_id": "msg-sandbox-test",
            "turn_id": "msg-sandbox-test",
            "step": 0,
            "attempt": 1,
        },
        "plan_file_path": None,
        "plan_relative_path": None,
        "plan_permission_path": None,
    }
    assert "sandbox" in captured_extras[1][1]
    assert captured_extras[1][1]["sandbox"]["container_name"] == "flocks-sbx-test"


@pytest.mark.asyncio
async def test_elevated_bash_asking_for_the_host_is_refused_when_the_sandbox_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whether bash will run on the host is only settled when the call runs (a
    policy hook may still change its input): with sandbox mode on and no
    sandbox, nothing runs, even a ``host="host"`` call elevated allows."""
    executed = []

    async def fake_execute(cls, tool_name: str, ctx=None, **kwargs):
        executed.append((tool_name, kwargs))
        return ToolResult(success=True, output="ran", metadata={})

    async def no_op(*args, **kwargs):
        return None

    async def no_parts(*args, **kwargs):
        return []

    async def docker_down(**_kwargs):
        raise RuntimeError("docker missing")

    monkeypatch.setattr(ToolRegistry, "execute", classmethod(fake_execute))
    monkeypatch.setattr("flocks.session.message.Message.store_part", no_op)
    monkeypatch.setattr("flocks.session.message.Message.parts", no_parts)
    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", docker_down)

    processor = _build_processor({"sandbox": {"mode": "on", "elevated": {"enabled": True, "tools": ["bash"]}}})
    await processor.process_event(ToolInputStartEvent(id="call-host", tool_name="bash"))
    await processor.process_event(
        ToolCallEvent(tool_call_id="call-host", tool_name="bash", input={"command": "id", "host": "host"})
    )
    assert executed == []
