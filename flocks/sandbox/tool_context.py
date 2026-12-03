"""Which tools run against a session's sandbox, and what such a call carries.

The session runner and the tool HTTP route (``/api/tools/...`` run in a
session's context) both build a tool call's sandbox here, so a tool reaches
the same workspace, and nothing outside it, whichever way it is run. The file
tools only hold a path to the sandbox's workspace when the call carries the
sandbox (``flocks.tool.path_utils.resolve_tool_path``): a tool left out here
works on the server's own files.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Optional

from flocks.utils.log import Log

log = Log.create(service="sandbox.tool_context")

#: Tools that run code or work on files by path. Every built-in tool that
#: resolves a path or reads ``ctx.extra["sandbox"]`` belongs here
#: (tests/sandbox/test_sandbox_mounts.py checks it).
SANDBOX_CONTEXT_TOOLS = frozenset({
    "bash",
    "run_workflow",
    "run_workflow_node",
    "read",
    "write",
    "edit",
    "apply_patch",
    "delete",
    "move",
    "copy",
    "mkdir",
    "doc_parser",
    "grep",
    "glob",
    "lsp",
})


async def tool_sandbox_meta(
    tool_name: str,
    *,
    runtime: Any,
    sandbox_config: Any,
    sandbox_context: Callable[[], Awaitable[Optional[Any]]],
) -> Dict[str, Any]:
    """What a call of *tool_name* carries under the session's sandbox settings.

    ``runtime`` is the session's ``SandboxRuntimeStatus``, ``sandbox_config``
    its ``SandboxConfig`` and ``sandbox_context`` prepares the sandbox (or
    returns the one already prepared). Returns ``{"blocked", "error",
    "extra"}``; ``extra`` goes into the tool context.
    """
    result: Dict[str, Any] = {"blocked": False, "error": None, "extra": {}}
    if not runtime.sandboxed:
        return result

    # Sandbox tool constraints are policy input owned by the policy
    # extension.  Flocks does not normalize, merge, or decide against
    # this raw metadata.
    result["extra"]["sandbox_tool_policy"] = runtime.tool_policy_metadata

    if tool_name not in SANDBOX_CONTEXT_TOOLS:
        return result

    # Sandbox mode is on for this call. Without a sandbox in its context the
    # tool would do its work on the server itself, so a sandbox that cannot
    # be prepared (Docker stopped, the image missing on an offline machine)
    # refuses the call instead.
    try:
        sandbox_ctx = await sandbox_context()
        failure = None if sandbox_ctx else "no sandbox was prepared"
    except Exception as e:
        log.warn("sandbox.unavailable", {"tool": tool_name, "error": str(e)})
        sandbox_ctx = None
        from flocks.sandbox.context import SandboxWorkspaceUnsafe
        from flocks.sandbox.engine import docker_reason

        failure = str(e) if isinstance(e, SandboxWorkspaceUnsafe) else (docker_reason(str(e)) or type(e).__name__)
    if not sandbox_ctx:
        result["blocked"] = True
        result["error"] = (
            "Sandbox mode is on, but the sandbox could not be prepared; "
            f"the tool was not run on the host. ({failure})"
        )
        return result

    from flocks.sandbox.types import BashSandboxConfig

    sandbox = BashSandboxConfig(
        container_name=sandbox_ctx.container_name,
        workspace_dir=sandbox_ctx.workspace_dir,
        container_workdir=sandbox_ctx.container_workdir,
        env=sandbox_ctx.docker.env,
    )
    result["extra"]["sandbox"] = {
        **sandbox.model_dump(exclude_none=True),
        "workspace_access": sandbox_ctx.workspace_access,
        "agent_workspace_dir": sandbox_ctx.agent_workspace_dir,
    }
    elevated_cfg = getattr(sandbox_config, "elevated", None)
    if elevated_cfg and elevated_cfg.enabled:
        result["extra"]["sandbox_elevated"] = {
            "enabled": True,
            "tools": elevated_cfg.tools or ["bash"],
        }
    return result
