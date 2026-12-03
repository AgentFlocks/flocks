"""The tool call a hook is shown says where the tool resolves a relative path.

A hook that decides about a file has the tool's input, and a relative path in
it means nothing without the directory the tool starts from. That directory
is the tool context's, the default one when the context has none (a tool
called over HTTP), or a sandbox's workspace -- where ``write`` also keeps a
new file named without a directory instead of moving it to the outputs. The
contract carries it, taken the way ``resolve_tool_path`` takes it.
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import AsyncMock

import pytest

from flocks.config.config import Config, ConfigInfo
from flocks.hooks.pipeline import HookBase, HookPipeline
from flocks.session.runtime_controls import RuntimeControls, runtime_controls
from flocks.session.tool_execution import build_session_tool_execution_payload
from flocks.tool.path_utils import get_tool_base_dir, normalize_user_path, resolve_tool_path
from flocks.tool.registry import (
    ParameterType,
    Tool,
    ToolCategory,
    ToolContext,
    ToolInfo,
    ToolParameter,
    ToolResult,
)

_PROFILE = {
    "session_execution_profile": {
        "workspace_dir": "/workspace",
        "project_root": "/projects/current",
        "project_id": "project-1",
        "permission_mode": "require-confirm",
        "runtime_mode": "exe-mode",
    },
}


@pytest.fixture(autouse=True)
def _reset_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the hooks a test registers: none discovered from this machine's configuration or plugins."""
    HookPipeline.reset()
    monkeypatch.setattr(
        HookPipeline,
        "ensure_initialized",
        AsyncMock(side_effect=lambda *args, **kwargs: tuple(HookPipeline._hooks)),
    )
    yield
    HookPipeline.reset()


def _contexts(tmp_path) -> dict[str, dict[str, Any]]:
    session_dir = str(tmp_path / "session")
    sandbox_dir = str(tmp_path / "sandbox")
    os.makedirs(session_dir)
    os.makedirs(sandbox_dir)
    return {
        "the session's directory": {**_PROFILE, "workspace_dir": session_dir},
        "no directory": dict(_PROFILE),
        "a sandbox": {
            **_PROFILE,
            "workspace_dir": session_dir,
            "sandbox": {"workspace_dir": sandbox_dir, "workspace_access": "rw", "container_name": "sandbox-test"},
        },
    }


async def _tool_part(extra: dict[str, Any]) -> dict[str, Any]:
    payload = await build_session_tool_execution_payload(
        session_id="session-1", message_id="message-1", agent="rex", tool_name="write",
        tool_input={"filePath": "report.md"}, tool_schema={}, tool_context_extra=extra,
        validated_input={"filePath": "report.md"},
    )
    return payload["tool_execution"]["tool"]


@pytest.mark.asyncio
async def test_the_contract_says_where_the_tool_starts_from(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    contexts = _contexts(tmp_path)

    in_the_session = await _tool_part(contexts["the session's directory"])
    with_no_directory = await _tool_part(contexts["no directory"])
    in_a_sandbox = await _tool_part(contexts["a sandbox"])

    assert (in_the_session["working_dir"], in_the_session["sandboxed"]) == (str(tmp_path / "session"), False)
    assert (with_no_directory["working_dir"], with_no_directory["sandboxed"]) == (
        normalize_user_path(get_tool_base_dir()), False,
    )
    assert (in_a_sandbox["working_dir"], in_a_sandbox["sandboxed"]) == (str(tmp_path / "sandbox"), True)


@pytest.mark.asyncio
async def test_bash_let_out_of_the_sandbox_is_reported_on_the_host(tmp_path, monkeypatch) -> None:
    """``host: "host"`` runs the command on the host, in the context's directory (bash_tool)."""
    monkeypatch.chdir(tmp_path)
    extra = _contexts(tmp_path)["a sandbox"]

    async def bash(tool_input: dict[str, Any]) -> dict[str, Any]:
        payload = await build_session_tool_execution_payload(
            session_id="session-1", message_id="message-1", agent="rex", tool_name="bash",
            tool_input=tool_input, tool_schema={}, tool_context_extra=extra, validated_input=tool_input,
        )
        return payload["tool_execution"]["tool"]

    in_the_sandbox = await bash({"command": "echo made > made.md"})
    on_the_host = await bash({"command": "echo made > made.md", "host": "host"})

    assert (in_the_sandbox["working_dir"], in_the_sandbox["sandboxed"]) == (str(tmp_path / "sandbox"), True)
    assert (on_the_host["working_dir"], on_the_host["sandboxed"]) == (str(tmp_path / "session"), False)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["the session's directory", "no directory", "a sandbox"])
async def test_it_is_the_directory_the_tool_resolves_the_path_in(tmp_path, monkeypatch, where: str) -> None:
    monkeypatch.chdir(tmp_path)
    extra = _contexts(tmp_path)[where]

    told = await _tool_part(extra)
    resolved = await resolve_tool_path(
        ToolContext(session_id="session-1", message_id="message-1", agent="rex", extra=dict(extra)), "notes/report.md",
    )

    assert told["working_dir"] == resolved.base_dir
    assert told["sandboxed"] == (resolved.sandbox_root is not None)
    assert resolved.resolved_path == os.path.realpath(os.path.join(told["working_dir"], "notes", "report.md"))


@pytest.mark.asyncio
async def test_a_hook_is_shown_it_on_a_tool_call(tmp_path) -> None:
    """Through the registry, as every tool call goes."""
    observed: list[dict[str, Any]] = []

    class Recorder(HookBase):
        async def tool_before(self, ctx) -> None:  # noqa: ANN001
            observed.append(dict(ctx.input["tool_execution"]["tool"]))

    async def handler(_ctx: ToolContext, **_kwargs: Any) -> ToolResult:
        return ToolResult(success=True, output="ok")

    tool = Tool(
        info=ToolInfo(
            name="note", description="working directory contract", category=ToolCategory.FILE,
            parameters=[ToolParameter(name="filePath", type=ParameterType.STRING)],
        ),
        handler=handler,
    )
    HookPipeline.register("working-dir-recorder", Recorder())
    contexts = _contexts(tmp_path)

    def context(where: str) -> ToolContext:
        return ToolContext(session_id="session-1", message_id="message-1", agent="rex", extra=dict(contexts[where]))

    in_the_session = await tool.execute(context("the session's directory"), filePath="report.md")
    in_a_sandbox = await tool.execute(context("a sandbox"), filePath="report.md")
    assert (in_the_session.success, in_a_sandbox.success) == (True, True)

    assert [(seen["working_dir"], seen["sandboxed"]) for seen in observed] == [
        (str(tmp_path / "session"), False),
        (str(tmp_path / "sandbox"), True),
    ]


@pytest.mark.asyncio
async def test_a_read_that_may_come_from_the_project_names_no_directory(tmp_path, monkeypatch) -> None:
    """Headless in a read-only sandbox, ``read`` takes the workspace's file and else the project's:
    which directory it is, is not known before the tool runs."""
    from flocks.tool.registry import ToolRegistry

    project, workspace = tmp_path / "project", tmp_path / "workspace"
    project.mkdir()
    workspace.mkdir()
    (project / "only-here.txt").write_text("FROM_THE_PROJECT", encoding="utf-8")
    (project / "in-both.txt").write_text("FROM_THE_PROJECT", encoding="utf-8")
    (workspace / "in-both.txt").write_text("FROM_THE_WORKSPACE", encoding="utf-8")
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(Config, "_global_config", None)
    monkeypatch.setattr(Config, "_cached_config", ConfigInfo())
    observed: list[dict[str, Any]] = []

    class Recorder(HookBase):
        async def tool_before(self, ctx) -> None:  # noqa: ANN001
            observed.append(dict(ctx.input["tool_execution"]["tool"]))

    HookPipeline.register("working-dir-recorder", Recorder())
    extra = {**_PROFILE, "sandbox": {
        "workspace_dir": str(workspace), "agent_workspace_dir": str(project), "workspace_access": "ro",
        "container_name": "not-started", "container_workdir": "/workspace",
    }}

    def context() -> ToolContext:
        return ToolContext(session_id="session-1", message_id="message-1", agent="rex", extra=dict(extra))

    token = runtime_controls.set(RuntimeControls(sandbox_required=True))
    try:
        from_the_project = await ToolRegistry.execute("read", context(), filePath="only-here.txt")
        from_the_workspace = await ToolRegistry.execute("read", context(), filePath="in-both.txt")
        of_a_write = await _tool_part(extra)
    finally:
        runtime_controls.reset(token)
    after_the_run = await build_session_tool_execution_payload(
        session_id="session-1", message_id="message-1", agent="rex", tool_name="read",
        tool_input={"filePath": "only-here.txt"}, tool_schema={}, tool_context_extra=extra,
        validated_input={"filePath": "only-here.txt"},
    )

    assert from_the_project.success and "FROM_THE_PROJECT" in from_the_project.output
    assert from_the_workspace.success and "FROM_THE_WORKSPACE" in from_the_workspace.output
    assert [(seen["name"], seen["working_dir"], seen["sandboxed"]) for seen in observed] == [
        ("read", None, True), ("read", None, True),
    ]
    # Any other tool there stays in the sandbox's workspace, and so does read outside a headless run.
    assert (of_a_write["working_dir"], of_a_write["sandboxed"]) == (str(workspace), True)
    assert after_the_run["tool_execution"]["tool"]["working_dir"] == str(workspace)
