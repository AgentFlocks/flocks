"""When sandbox mode applies, a tool never falls back to the host.

Covers the chat loop (``StreamProcessor``) and the shared resolver
(``flocks.sandbox.tool_context``) the direct HTTP tool routes use too.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from flocks.session.message import AssistantMessageInfo, MessagePath, TokenUsage
from flocks.session.streaming.stream_processor import StreamProcessor


def _processor(config_data: dict) -> StreamProcessor:
    assistant = AssistantMessageInfo(
        id="msg-fail-closed",
        sessionID="session-fail-closed",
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
    return StreamProcessor(
        session_id="session-fail-closed",
        assistant_message=assistant,
        agent=SimpleNamespace(name="rex"),
        config_data=config_data,
        session_key="session-fail-closed",  # secret-guard: allow (test data)
        main_session_key="main",
        workspace_dir="/tmp",
        allowed_tool_names=["bash"],
    )


def _sandbox_context():
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    return SandboxContext(
        enabled=True,
        session_key="session-fail-closed",  # secret-guard: allow (test data)
        workspace_dir="/tmp/.flocks/sandboxes/session-fail-closed",
        agent_workspace_dir="/tmp",
        workspace_access="none",
        container_name="flocks-sbx-fail-closed",
        container_workdir="/workspace",
        docker=SandboxDockerConfig(env={}),
        tools=SandboxToolPolicy(allow=[], deny=[]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name",
    [
        "bash", "read", "write", "edit", "apply_patch", "copy", "move", "delete", "mkdir",
        "glob", "grep", "lsp", "doc_parser", "run_workflow", "run_workflow_node",
    ],
)
async def test_stream_blocks_host_tools_when_the_sandbox_cannot_start(monkeypatch, tool_name) -> None:
    async def docker_down(**_kwargs):
        raise RuntimeError("failed to connect to the docker API")

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", docker_down)
    meta = await _processor({"sandbox": {"mode": "on"}})._resolve_sandbox_meta(tool_name)

    assert meta["blocked"] is True
    assert "not run on the host" in meta["error"]
    # Only the exception type is reported: its message can carry config values.
    assert "RuntimeError" in meta["error"] and "docker API" not in meta["error"]
    assert "sandbox" not in meta["extra"]


@pytest.mark.asyncio
async def test_stream_retries_the_sandbox_after_a_failure(monkeypatch) -> None:
    calls: list[int] = []

    async def flaky(**_kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("image pull timed out")
        return _sandbox_context()

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", flaky)
    processor = _processor({"sandbox": {"mode": "on"}})

    first = await processor._resolve_sandbox_meta("bash")
    second = await processor._resolve_sandbox_meta("bash")

    assert first["blocked"] is True
    assert second["blocked"] is False
    assert second["extra"]["sandbox"]["container_name"] == "flocks-sbx-fail-closed"


@pytest.mark.asyncio
async def test_stream_keeps_tools_without_host_reach_and_sandbox_off_unchanged(monkeypatch) -> None:
    async def docker_down(**_kwargs):
        raise RuntimeError("docker missing")

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", docker_down)
    # A tool that takes no sandbox context only carries the policy metadata.
    fetch_meta = await _processor({"sandbox": {"mode": "on"}})._resolve_sandbox_meta("webfetch")
    assert fetch_meta["blocked"] is False
    assert "sandbox_tool_policy" in fetch_meta["extra"]
    # Sandbox mode off: the host is the configured place, nothing to block.
    off_meta = await _processor({"sandbox": {"mode": "off"}})._resolve_sandbox_meta("bash")
    assert off_meta == {"blocked": False, "error": None, "extra": {}}


@pytest.mark.asyncio
async def test_stream_gives_grep_and_glob_the_sandbox_workspace(monkeypatch) -> None:
    async def ready(**_kwargs):
        return _sandbox_context()

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", ready)
    for tool_name in ("grep", "glob", "apply_patch", "delete"):
        meta = await _processor({"sandbox": {"mode": "on"}})._resolve_sandbox_meta(tool_name)
        assert meta["blocked"] is False
        assert meta["extra"]["sandbox"]["workspace_dir"] == "/tmp/.flocks/sandboxes/session-fail-closed"


@pytest.mark.asyncio
async def test_stream_refuses_when_whether_the_sandbox_applies_is_unknown(monkeypatch) -> None:
    from flocks.config import Config

    async def config_broken():
        raise RuntimeError("flocks.json is not valid JSON")

    monkeypatch.setattr(Config, "get", staticmethod(config_broken))
    processor = _processor(None)
    meta = await processor._resolve_sandbox_meta("bash")
    assert meta["blocked"] is True and "could not be determined" in meta["error"]
    # A tool with no host reach is not held back by it.
    assert (await processor._resolve_sandbox_meta("webfetch"))["blocked"] is False

    def malformed(**_kwargs):
        raise TypeError("sandbox.docker.env must be a mapping")

    monkeypatch.setattr("flocks.sandbox.runtime_status.resolve_sandbox_runtime_status", malformed)
    meta = await _processor({"sandbox": {"mode": "on"}})._resolve_sandbox_meta("read")
    assert meta["blocked"] is True and "TypeError" in meta["error"]
    assert "sandbox.docker.env" not in meta["error"]


def test_sandbox_failure_logs_keep_docker_errors_and_drop_config_values() -> None:
    from pydantic import BaseModel, ValidationError

    from flocks.sandbox.tool_context import sandbox_failure_detail, sandbox_failure_log

    # A bare RuntimeError may carry anything: type only.
    assert sandbox_failure_log(RuntimeError("docker run -e TOKEN=sk-1 failed")) == {"error_type": "RuntimeError"}  # secret-guard: allow (test data)
    # An OSError by errno and message, never the path; a missing image without its name.
    denied = PermissionError(13, "Permission denied", "/Users/someone/.flocks/sandboxes/agent-x")
    assert sandbox_failure_log(denied) == {"error_type": "PermissionError", "errno": 13, "strerror": "Permission denied"}
    assert sandbox_failure_detail(denied) == "PermissionError: Permission denied"
    from flocks.sandbox.docker import SandboxImageNotFound

    missing = SandboxImageNotFound("Sandbox image not found: registry.corp.example/private/img:tag. Build or pull it first.")
    assert sandbox_failure_log(missing) == {"error_type": "SandboxImageNotFound", "reason": "image_missing"}
    assert "registry.corp.example" not in sandbox_failure_detail(missing)

    class _Env(BaseModel):
        env: dict

    try:
        _Env(env="sk-live-should-not-be-logged")
    except ValidationError as exc:
        logged = sandbox_failure_log(exc)
    assert logged == {"error_type": "ValidationError"}
    assert sandbox_failure_log(ValueError("Unsupported sandbox.mode 'sk-1'")) == {"error_type": "ValueError"}


def test_an_unknown_sandbox_mode_is_not_read_as_off() -> None:
    from flocks.sandbox.config import SandboxConfigError, _configured_mode, resolve_sandbox_mode

    assert resolve_sandbox_mode(" ON ") == "on"
    assert resolve_sandbox_mode("non-main") == "on"
    assert resolve_sandbox_mode(None) == "off"
    assert resolve_sandbox_mode("off") == "off"
    assert resolve_sandbox_mode(True) == "on" and resolve_sandbox_mode(False) == "off"
    for value in ("onn", 1, 0, ["on"], {"on": True}):
        with pytest.raises(SandboxConfigError) as exc:
            resolve_sandbox_mode(value)
        assert repr(value) not in str(exc.value)
    # An agent's own false is its choice, not "unset" (it used to fall through).
    assert _configured_mode({"mode": False}, {"mode": "on"}) is False
    assert _configured_mode({"mode": ""}, {"mode": "on"}) == "on"
    assert _configured_mode({}, {"mode": "on"}) == "on"


@pytest.mark.asyncio
async def test_a_mistyped_sandbox_mode_refuses_host_tools() -> None:
    meta = await _processor({"sandbox": {"mode": "onn-sk-live-123"}})._resolve_sandbox_meta("bash")
    assert meta["blocked"] is True and "could not be determined" in meta["error"]
    assert "SandboxConfigError: Unsupported sandbox.mode" in meta["error"] and "sk-live-123" not in meta["error"]
    # A tool with no host reach still runs.
    assert (await _processor({"sandbox": {"mode": "onn"}})._resolve_sandbox_meta("webfetch"))["blocked"] is False


def test_a_mistyped_sandbox_mode_runs_workflows_in_the_sandbox(monkeypatch) -> None:
    from flocks.workflow import runner

    cases = (("onn", "sandbox"), ("on", "sandbox"), (True, "sandbox"), (1, "sandbox"),
             ("off", "host"), ("", "host"), (False, "host"), (None, "host"))
    for mode, expected in cases:
        monkeypatch.setattr(runner, "_load_config_data", lambda mode=mode: {"sandbox": {"mode": mode}})
        assert runner._resolve_workflow_runtime_preference(None) == expected, mode
    monkeypatch.setattr(runner, "_load_config_data", lambda: {"sandbox": "on"})
    assert runner._resolve_workflow_runtime_preference(None) == "sandbox"
    monkeypatch.setattr(runner, "_load_config_data", lambda: {})
    assert runner._resolve_workflow_runtime_preference(None) == "host"


def test_an_unreadable_config_is_not_taken_for_sandbox_off(monkeypatch) -> None:
    from flocks.config import Config
    from flocks.workflow import runner

    async def broken():
        raise RuntimeError("flocks.json is not valid JSON")

    monkeypatch.setattr(Config, "get", staticmethod(broken))
    monkeypatch.setattr(runner, "_config_cache", {})
    monkeypatch.setattr(runner, "_config_cache_ts", 0.0)
    loaded = runner._load_config_data()
    assert loaded == {} and isinstance(loaded, runner._ConfigUnavailable)
    assert runner._resolve_workflow_runtime_preference(None) == "sandbox"
    with pytest.raises(runner.WorkflowSandboxUnavailable):
        runner.resolve_python_sandbox(None)

    class _Undumpable:
        def model_dump(self, **_kwargs):
            raise ValueError("cannot serialise")

    async def undumpable():
        return _Undumpable()

    monkeypatch.setattr(Config, "get", staticmethod(undumpable))
    assert isinstance(runner._load_config_data(), runner._ConfigUnavailable)
    assert runner._resolve_workflow_runtime_preference(None) == "sandbox"
    assert runner._config_cache == {}, "a failed serialisation is not cached"


@pytest.mark.asyncio
async def test_concurrent_callers_create_the_container_once(monkeypatch) -> None:
    """The chat prompt, its tool calls and an HTTP tool batch can prepare the
    same sandbox at once; one of them creates the container."""
    import asyncio

    from flocks.sandbox import docker
    from flocks.sandbox.types import SandboxConfig

    exists = {"value": False}
    created: list[str] = []
    hashes: dict[str, str] = {}

    async def container_state(_name):
        return {"exists": exists["value"], "running": exists["value"]}

    async def create(**kwargs):
        await asyncio.sleep(0.05)
        created.append(kwargs["name"])
        hashes[kwargs["name"]] = kwargs["config_hash"]
        exists["value"] = True

    async def config_hash(name):
        return hashes.get(name)

    async def no_entry(_name):
        return None

    async def record(**_kwargs):
        return None

    monkeypatch.setattr(docker, "docker_container_state", container_state)
    monkeypatch.setattr(docker, "create_sandbox_container", create)
    monkeypatch.setattr(docker, "read_container_config_hash", config_hash)
    monkeypatch.setattr(docker, "find_registry_entry", no_entry)
    monkeypatch.setattr(docker, "update_registry", record)

    cfg = SandboxConfig(mode="on")
    names = await asyncio.gather(*(
        docker.ensure_sandbox_container("session-fail-closed", "/tmp/sbx-ws", "/tmp", cfg) for _ in range(4)
    ))
    assert len(set(names)) == 1
    assert created == [names[0]]


def test_callers_on_different_event_loops_create_the_container_once(monkeypatch) -> None:
    """A workflow prepares its sandbox on its own event loop in a worker thread."""
    import asyncio
    import threading

    from flocks.sandbox import docker
    from flocks.sandbox.types import SandboxConfig

    state_lock = threading.Lock()
    exists = {"value": False}
    created: list[str] = []
    hashes: dict[str, str] = {}

    async def container_state(_name):
        with state_lock:
            return {"exists": exists["value"], "running": exists["value"]}

    async def create(**kwargs):
        await asyncio.sleep(0.2)
        with state_lock:
            created.append(kwargs["name"])
            hashes[kwargs["name"]] = kwargs["config_hash"]
            exists["value"] = True

    async def config_hash(name):
        with state_lock:
            return hashes.get(name)

    async def no_entry(_name):
        return None

    async def record(**_kwargs):
        return None

    monkeypatch.setattr(docker, "docker_container_state", container_state)
    monkeypatch.setattr(docker, "create_sandbox_container", create)
    monkeypatch.setattr(docker, "read_container_config_hash", config_hash)
    monkeypatch.setattr(docker, "find_registry_entry", no_entry)
    monkeypatch.setattr(docker, "update_registry", record)

    cfg = SandboxConfig(mode="on", scope="shared")
    names: list[str] = []
    start = threading.Barrier(3)

    def prepare() -> None:
        start.wait()
        names.append(asyncio.run(docker.ensure_sandbox_container("session-fail-closed", "/tmp/sbx-ws", "/tmp", cfg)))

    threads = [threading.Thread(target=prepare) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(names) == 3 and len(set(names)) == 1
    assert created == [names[0]]


def test_docker_errors_never_carry_the_command_line() -> None:
    from flocks.sandbox.docker import DockerCommandError
    from flocks.sandbox.tool_context import sandbox_failure_log

    args = ["create", "--name", "flocks-sbx-x", "-e", "API_TOKEN=sk-live-secret", "img", "sh", "-lc", "setup --token sk-live-secret"]  # secret-guard: allow (test data)
    silent = DockerCommandError(args, 125, "")
    assert str(silent) == "docker create failed (exit 125)"
    timed_out = DockerCommandError(args, 124, "", timeout_s=30)
    assert "sk-live-secret" not in str(timed_out) and "create" in str(timed_out)
    echoed = DockerCommandError(args, 1, "invalid argument API_TOKEN=sk-live-secret")  # secret-guard: allow (test data)
    logged = sandbox_failure_log(echoed)
    assert logged == {"error_type": "DockerCommandError", "operation": "create", "exit_code": 1, "reason": "other"}
    daemon = DockerCommandError(["image", "inspect", "img"], 1, "Cannot connect to the Docker daemon at unix:///var/run/docker.sock")
    assert sandbox_failure_log(daemon)["reason"] == "daemon_unreachable"
    assert sandbox_failure_log(daemon)["operation"] == "image inspect"
    desktop = DockerCommandError(
        ["image", "inspect", "img"], 1,
        "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct",
    )
    assert sandbox_failure_log(desktop)["reason"] == "daemon_unreachable"


@pytest.mark.asyncio
async def test_shared_resolver_matches_the_stream(monkeypatch) -> None:
    """The tool HTTP route and the chat loop resolve a call's sandbox with the same function."""
    from flocks.sandbox.config import resolve_sandbox_config_for_agent
    from flocks.sandbox.runtime_status import resolve_sandbox_runtime_status
    from flocks.sandbox.tool_context import tool_sandbox_meta

    async def ok(**_kwargs):
        return _sandbox_context()

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", ok)
    config = {"sandbox": {"mode": "on", "elevated": {"enabled": True, "tools": ["bash"]}}}
    runtime = resolve_sandbox_runtime_status(
        config_data=config, session_key="session-fail-closed", agent_id="rex", main_session_key="main",  # secret-guard: allow (test data)
    )
    shared = await tool_sandbox_meta(
        "bash",
        runtime=runtime,
        sandbox_config=resolve_sandbox_config_for_agent(config_data=config, agent_id="rex"),
        sandbox_context=ok,
    )
    stream = await _processor(config)._resolve_sandbox_meta("bash")
    assert shared == stream
    assert shared["extra"]["sandbox_elevated"] == {"enabled": True, "tools": ["bash"]}

    async def down():
        raise RuntimeError("docker missing")

    blocked = await tool_sandbox_meta("read", runtime=runtime, sandbox_config=None, sandbox_context=down)
    assert blocked["blocked"] is True and "RuntimeError" in blocked["error"]
    assert "docker missing" not in blocked["error"]
