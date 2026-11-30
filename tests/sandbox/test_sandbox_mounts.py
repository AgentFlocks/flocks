"""Which directories a sandbox container mounts, and which tools run against the sandbox.

B03 (2026-11-30): with the default ``agent`` scope every session shares one
container name, so a session in another directory got the container still
mounting the first session's directory (``/root`` once), and a container used
in the last five minutes was never recreated. A container now only ever
serves the host directories it mounts, and a session without a directory, or
in the home directory or one holding Flocks' own files, gets the sandbox's
own workspace instead.

B02 (same day): the session runner gave the sandbox to five tools only, so
grep, glob and the other file tools of a sandboxed session worked on the
server's files.
"""

from __future__ import annotations

import inspect
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from flocks.sandbox.config import resolve_sandbox_config_for_agent
from flocks.sandbox.shared import resolve_sandbox_workspace_dir


def _config(tmp_path: Path, access: str, scope: str = "agent") -> dict:
    return {
        "sandbox": {
            "mode": "on",
            "scope": scope,
            "workspace_access": access,
            "workspace_root": str(tmp_path / "sandboxes"),
        }
    }


class _Docker:
    """Containers by name, as ``docker inspect`` would report them; every one was just used (hot)."""

    def __init__(self) -> None:
        self.containers: dict[str, dict] = {}
        self.removed: list[str] = []


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> _Docker:
    fake = _Docker()

    async def container_state(name: str) -> dict:
        container = fake.containers.get(name)
        return {"exists": container is not None, "running": bool(container)}

    async def config_hash(name: str):
        container = fake.containers.get(name)
        return container["config_hash"] if container else None

    async def create(**kwargs) -> None:
        fake.containers[kwargs["name"]] = dict(kwargs)

    async def exec_docker(args, **_kwargs):
        if args[:2] == ["rm", "-f"]:
            fake.removed.append(args[2])
            fake.containers.pop(args[2], None)
        return SimpleNamespace(stdout="", stderr="", code=0)

    async def registry_entry(name: str):
        if name not in fake.containers:
            return None
        return SimpleNamespace(last_used_at_ms=time.time() * 1000, config_hash=None)

    monkeypatch.setattr("flocks.sandbox.docker.docker_container_state", container_state)
    monkeypatch.setattr("flocks.sandbox.docker.read_container_config_hash", config_hash)
    monkeypatch.setattr("flocks.sandbox.docker.create_sandbox_container", create)
    monkeypatch.setattr("flocks.sandbox.docker.exec_docker", exec_docker)
    monkeypatch.setattr("flocks.sandbox.docker.find_registry_entry", registry_entry)
    monkeypatch.setattr("flocks.sandbox.docker.update_registry", AsyncMock())
    monkeypatch.setattr("flocks.sandbox.docker.sandbox_container_user", AsyncMock(return_value=None))
    return fake


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["rw", "ro"])
async def test_a_session_in_another_directory_never_gets_a_container_mounting_the_first(
    docker: _Docker, tmp_path: Path, access: str,
):
    from flocks.sandbox.docker import ensure_sandbox_container

    cfg = resolve_sandbox_config_for_agent(_config(tmp_path, access), "rex")
    project_a, project_b = str(tmp_path / "project-a"), str(tmp_path / "project-b")
    workspace = resolve_sandbox_workspace_dir(str(tmp_path / "sandboxes"), "agent:default")

    def dirs(project: str) -> dict:
        return {"workspace_dir": project if access == "rw" else workspace, "agent_workspace_dir": project}

    first = await ensure_sandbox_container(session_key="ses_a", cfg=cfg, **dirs(project_a))
    second = await ensure_sandbox_container(session_key="ses_b", cfg=cfg, **dirs(project_b))
    again = await ensure_sandbox_container(session_key="ses_c", cfg=cfg, **dirs(project_a))

    # The container that runs the second session's commands mounts its own directory ...
    assert docker.containers[second]["agent_workspace_dir"] == project_b
    assert docker.containers[second]["workspace_dir"] == dirs(project_b)["workspace_dir"]
    # ... the first one, still in use, is left alone, and serves its directory again.
    assert docker.containers[first]["agent_workspace_dir"] == project_a
    assert again == first
    assert docker.removed == []
    for name in docker.containers:
        assert len(name) <= 63


@pytest.mark.asyncio
async def test_without_access_to_the_project_every_session_shares_the_scopes_container(
    docker: _Docker, tmp_path: Path,
):
    from flocks.sandbox.docker import ensure_sandbox_container

    cfg = resolve_sandbox_config_for_agent(_config(tmp_path, "none"), "rex")
    workspace = resolve_sandbox_workspace_dir(str(tmp_path / "sandboxes"), "agent:default")
    first = await ensure_sandbox_container(
        session_key="ses_a", cfg=cfg, workspace_dir=workspace, agent_workspace_dir=str(tmp_path / "a"),
    )
    second = await ensure_sandbox_container(
        session_key="ses_b", cfg=cfg, workspace_dir=workspace, agent_workspace_dir=str(tmp_path / "b"),
    )
    # Only the sandbox's own workspace is mounted, the same for both: one container.
    assert first == second


@pytest.fixture
def context_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []

    async def ensure(**kwargs) -> str:
        calls.append(kwargs)
        return "flocks-sbx-test"

    monkeypatch.setattr("flocks.sandbox.context.ensure_sandbox_container", ensure)
    monkeypatch.setattr("flocks.sandbox.context.maybe_prune_sandboxes", AsyncMock())
    return calls


async def _context(tmp_path: Path, access: str, directory: str | None):
    from flocks.sandbox.context import resolve_sandbox_context

    return await resolve_sandbox_context(
        config_data=_config(tmp_path, access),
        session_key="ses_mounts",  # secret-guard: allow (a session id)
        agent_id="rex",
        main_session_key="ses_mounts",  # secret-guard: allow (a session id)
        workspace_dir=directory,
    )


def _mounted(call: dict, ctx) -> set[str]:
    """The host directories the container gets for this session (what create_sandbox_container mounts)."""
    mounted = {call["workspace_dir"]}
    if ctx.workspace_access != "none":
        mounted.add(call["agent_workspace_dir"])
    return {os.path.realpath(path) for path in mounted}


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["rw", "ro", "none"])
async def test_without_a_session_directory_the_servers_working_directory_is_not_mounted(
    context_calls: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, access: str,
):
    cwd = tmp_path / "server-cwd"
    cwd.mkdir()
    (cwd / "flocks.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(cwd)

    ctx = await _context(tmp_path, access, None)

    workspace = resolve_sandbox_workspace_dir(str(tmp_path / "sandboxes"), "agent:default")
    assert _mounted(context_calls[-1], ctx) == {os.path.realpath(workspace)}
    assert ctx.workspace_dir == workspace
    assert not (Path(workspace) / "flocks.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["rw", "ro", "none"])
@pytest.mark.parametrize("where", ["home", "root of flocks", "filesystem root", "inside the data directory"])
async def test_the_home_or_a_directory_holding_flocks_files_is_neither_mounted_nor_copied(
    context_calls: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, access: str, where: str,
):
    home = tmp_path / "home"
    (home / ".flocks" / "config").mkdir(parents=True)
    (home / ".flocks" / "config" / ".secret.json").write_text('{"server_api_token": "x"}', encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    service = tmp_path / "srv"
    (service / "state").mkdir(parents=True)
    if where == "root of flocks":
        monkeypatch.setenv("FLOCKS_ROOT", str(service / "state"))
    if where == "inside the data directory":
        # e.g. where sessions' attachments are kept, registered as a member's project
        monkeypatch.setenv("FLOCKS_DATA_DIR", str(service / "data"))
        (service / "data" / "files" / "ses_other").mkdir(parents=True)
    directory = {
        "home": str(home),
        "root of flocks": str(service),
        "filesystem root": "/",
        "inside the data directory": str(service / "data" / "files" / "ses_other"),
    }[where]

    ctx = await _context(tmp_path, access, directory)

    workspace = resolve_sandbox_workspace_dir(str(tmp_path / "sandboxes"), "agent:default")
    assert _mounted(context_calls[-1], ctx) == {os.path.realpath(workspace)}
    assert not (Path(workspace) / ".flocks").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["rw", "ro"])
async def test_a_project_directory_is_still_mounted(
    context_calls: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, access: str,
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "home" / "work" / "project"
    project.mkdir(parents=True)

    ctx = await _context(tmp_path, access, str(project))

    assert os.path.realpath(str(project)) in _mounted(context_calls[-1], ctx)
    assert ctx.agent_workspace_dir == str(project)


# ---------------------------------------------------------------------------
# B02: the session runner gives every tool that works on files the sandbox
# ---------------------------------------------------------------------------


def _processor():
    from flocks.session.message import AssistantMessageInfo, MessagePath, TokenUsage
    from flocks.session.streaming.stream_processor import StreamProcessor

    assistant = AssistantMessageInfo(
        id="msg-sandbox-mounts",
        sessionID="session-sandbox-mounts",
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
        session_id="session-sandbox-mounts",
        assistant_message=assistant,
        agent=SimpleNamespace(name="rex"),
        config_data={"sandbox": {"mode": "on"}},
        session_key="session-sandbox-mounts",  # secret-guard: allow (a session id)
        main_session_key="main",
        workspace_dir="/tmp",
        allowed_tool_names=["bash"],
    )


def _builtin_tools_that_resolve_paths() -> list[str]:
    from flocks.tool.registry import ToolRegistry

    ToolRegistry.init()
    names = []
    for name, tool in ToolRegistry._tools.items():
        module = inspect.getmodule(tool.handler)
        if module is None or not module.__name__.startswith("flocks.tool."):
            continue
        if module.__name__ in {"flocks.tool.registry", "flocks.tool.path_utils"}:
            continue  # the machinery itself, not a tool working on paths
        source = inspect.getsource(module)
        if "resolve_tool_path(" in source or 'extra.get("sandbox")' in source:
            names.append(name)
    return sorted(names)


def test_every_builtin_tool_that_resolves_paths_is_given_the_sandbox():
    from flocks.sandbox.tool_context import SANDBOX_CONTEXT_TOOLS

    found = _builtin_tools_that_resolve_paths()
    assert {"read", "grep", "glob", "write"} <= set(found)
    assert sorted(set(found) - SANDBOX_CONTEXT_TOOLS) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name",
    ["grep", "glob", "delete", "move", "copy", "mkdir", "apply_patch", "doc_parser", "lsp", "run_workflow_node"],
)
async def test_the_runner_gives_the_file_tools_the_sandbox(monkeypatch: pytest.MonkeyPatch, tool_name: str):
    from flocks.sandbox.types import SandboxContext, SandboxDockerConfig, SandboxToolPolicy

    async def resolve(**_kwargs):
        return SandboxContext(
            enabled=True,
            session_key="session-sandbox-mounts",  # secret-guard: allow (a session id)
            workspace_dir="/tmp/.flocks/sandboxes/agent-default",
            agent_workspace_dir="/tmp",
            workspace_access="none",
            container_name="flocks-sbx-test",
            container_workdir="/workspace",
            docker=SandboxDockerConfig(),
            tools=SandboxToolPolicy(allow=[], deny=[]),
        )

    monkeypatch.setattr("flocks.sandbox.context.resolve_sandbox_context", resolve)

    meta = await _processor()._resolve_sandbox_meta(tool_name)

    assert meta["blocked"] is False
    assert meta["extra"]["sandbox"]["workspace_dir"] == "/tmp/.flocks/sandboxes/agent-default"


@pytest.mark.parametrize(
    ("extra", "expected"),
    [(None, None), ({"workspace_dir": "/srv/project"}, "/srv/project")],
)
def test_a_workflow_without_a_session_directory_does_not_hand_over_the_servers_working_directory(
    monkeypatch: pytest.MonkeyPatch, extra, expected,
):
    from flocks.workflow import runner

    seen: dict = {}

    async def resolve(**kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(runner, "_load_config_data", lambda: {"sandbox": {}})
    monkeypatch.setattr(runner, "resolve_sandbox_context", resolve)

    runner._resolve_sandbox_payload_from_config(SimpleNamespace(session_id="ses_wf", agent="rex", extra=extra))

    assert seen["workspace_dir"] == expected


def test_workflow_code_runs_in_the_sandbox_its_call_carries(monkeypatch: pytest.MonkeyPatch):
    # Only the session's agent has the sandbox on: the global sandbox.mode is off.
    from flocks.workflow import runner

    monkeypatch.setattr(runner, "_load_config_data", lambda: {"sandbox": {"mode": "off"}})
    carried = {"container_name": "flocks-sbx-test", "workspace_dir": "/ws", "container_workdir": "/workspace"}

    assert runner.resolve_python_sandbox(SimpleNamespace(session_id="s", agent="a", extra={"sandbox": carried})) == carried
    assert runner.resolve_python_sandbox(SimpleNamespace(session_id="s", agent="a", extra={})) is None


@pytest.mark.asyncio
async def test_a_workspace_holding_a_copy_of_flocks_files_is_refused(
    context_calls: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from flocks.sandbox.context import SandboxWorkspaceUnsafe
    from flocks.sandbox.tool_context import tool_sandbox_meta

    # What an older version left: the home directory's .flocks copied into the workspace.
    workspace = Path(resolve_sandbox_workspace_dir(str(tmp_path / "sandboxes"), "agent:default"))
    (workspace / ".flocks" / "config").mkdir(parents=True)
    (workspace / ".flocks" / "config" / ".secret.json").write_text("{}", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(SandboxWorkspaceUnsafe):
        await _context(tmp_path, "none", str(project))
    assert context_calls == []  # no container mounts it
    assert (workspace / ".flocks" / "config" / ".secret.json").exists()  # left for whoever looks after the server

    meta = await tool_sandbox_meta(
        "read",
        runtime=SimpleNamespace(sandboxed=True, tool_policy_metadata={}),
        sandbox_config=None,
        sandbox_context=lambda: _context(tmp_path, "none", str(project)),
    )
    assert meta["blocked"] is True
    assert "copy of Flocks' own files" in meta["error"]

    # A project's own .flocks (plugins and the like) is no such copy.
    (workspace / ".flocks" / "config" / ".secret.json").unlink()
    (workspace / ".flocks" / "plugins").mkdir()
    assert (await _context(tmp_path, "none", str(project))).workspace_dir == str(workspace)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "quoted"),
    # run_workflow also takes the path JSON-encoded ('"/x/workflow.json"'); run_workflow_node does not.
    [("run_workflow", False), ("run_workflow", True), ("run_workflow_node", False)],
)
async def test_a_workflow_file_outside_the_sandbox_workspace_is_not_read(tmp_path: Path, tool: str, quoted: bool):
    import json

    from flocks.tool.registry import ToolContext
    from flocks.tool.task.run_workflow import run_workflow_tool
    from flocks.tool.task.run_workflow_node import run_workflow_node_tool

    outside = tmp_path / "outside" / "workflow.json"
    outside.parent.mkdir()
    outside.write_text(json.dumps({"name": "host-only", "start": "n1", "nodes": [{"id": "n1", "type": "python", "code": "outputs['x'] = 1"}], "edges": []}), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = ToolContext(
        session_id="ses_wf",
        message_id="msg_wf",
        agent="rex",
        extra={"sandbox": {"workspace_dir": str(workspace), "container_name": "flocks-sbx-test", "container_workdir": "/workspace"}},
    )
    given = json.dumps(str(outside)) if quoted else str(outside)

    if tool == "run_workflow":
        result = await run_workflow_tool(ctx, workflow=given, inputs={})
    else:
        result = await run_workflow_node_tool(ctx, workflow=given, node_id="n1", inputs={})

    assert result.success is False
    assert "Path escapes sandbox workspace" in (result.error or ""), result.error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "left_behind",
    [
        ("config", ".secret.json"),
        ("settings", ".secret.json"),  # a config directory of another name
        ("store", "flocks.db"),  # a data directory of another name
        ("postgres", "PG_VERSION"),
    ],
)
async def test_a_copy_of_flocks_files_is_refused_whatever_its_directories_are_called(
    context_calls: list[dict], tmp_path: Path, left_behind: tuple[str, str],
):
    from flocks.sandbox.context import SandboxWorkspaceUnsafe

    workspace = Path(resolve_sandbox_workspace_dir(str(tmp_path / "sandboxes"), "agent:default"))
    directory, name = left_behind
    (workspace / ".flocks" / directory).mkdir(parents=True)
    (workspace / ".flocks" / directory / name).write_text("x", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(SandboxWorkspaceUnsafe):
        await _context(tmp_path, "ro", str(project))
    assert context_calls == []


@pytest.mark.parametrize("carried", [False, True])
def test_a_workflow_nodes_tools_carry_the_sandbox_its_code_runs_in(monkeypatch: pytest.MonkeyPatch, carried: bool):
    from flocks.tool.registry import ToolContext
    from flocks.workflow import runner
    from flocks.workflow.tools import get_tool_registry

    from_config = {"container_name": "flocks-sbx-config", "workspace_dir": "/ws-config", "container_workdir": "/workspace"}
    sessions = {"container_name": "flocks-sbx-session", "workspace_dir": "/ws-session", "container_workdir": "/workspace"}
    monkeypatch.setattr(runner, "_load_config_data", lambda: {"sandbox": {"mode": "on"}})
    monkeypatch.setattr(runner, "_resolve_sandbox_payload_from_config", lambda _ctx: dict(from_config))
    # The workflow page's context: no sandbox of its own (or a session's, when one carries it).
    ctx = ToolContext(session_id="wf-page", message_id="wf-page", extra={"sandbox": sessions} if carried else {})

    runtime = runner.workflow_python_runtime(ctx, tool_registry=get_tool_registry(tool_context=ctx))

    expected = sessions if carried else from_config
    assert runtime.sandbox == expected
    assert runtime.tool_registry._tool_context().extra["sandbox"] == expected
