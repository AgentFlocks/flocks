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


def sandbox_policy_unknown_error(detail: Optional[str] = None) -> str:
    """The error a tool gets when whether sandbox mode applies cannot be told."""
    message = (
        "Whether this agent must run in the sandbox could not be determined; "
        "the tool was not run on the host."
    )
    detail = (detail or "").strip()
    return f"{message} ({detail})" if detail else message


def sandbox_failure_log(exc: BaseException) -> Dict[str, Any]:
    """What a log line may say about a sandbox failure.

    Only fields that carry no configuration value are kept: a failed docker
    command by its subcommand, exit code and a fixed reason
    (``daemon_unreachable``, ``image_missing`` ...) -- its stderr and command
    line can carry environment values and the setup command; a missing image
    by that reason, not the image name; an ``OSError`` by its errno and
    message, not the path; an unsupported sandbox setting by its message,
    which names the setting only. Anything else, such as a validation error
    quoting configuration values (secrets resolved into them included), is
    logged by type only.
    """
    from flocks.sandbox.config import SandboxConfigError
    from flocks.sandbox.docker import DockerCommandError, SandboxImageNotFound

    info: Dict[str, Any] = {"error_type": type(exc).__name__}
    if isinstance(exc, DockerCommandError):
        info.update(exc.log_fields())
    elif isinstance(exc, SandboxImageNotFound):
        info["reason"] = "image_missing"
    elif isinstance(exc, OSError):
        if exc.errno is not None:
            info["errno"] = exc.errno
        if exc.strerror:
            info["strerror"] = str(exc.strerror)[:200]
    elif isinstance(exc, SandboxConfigError):
        info["error"] = str(exc)[:300]
    else:
        # Classified only: the message itself is never kept.
        from flocks.sandbox.docker import docker_failure_reason

        reason = docker_failure_reason(str(exc))
        if reason:
            info["reason"] = reason
    return info


# What a tool's error says for each fixed failure reason: text of our own,
# never docker's output.
_FAILURE_REASON_TEXT = {
    "daemon_unreachable": "Cannot connect to the Docker daemon",
    "image_missing": "the sandbox image is not on this machine",
    "pull_denied": "pulling the sandbox image was denied",
    "name_conflict": "the container name is already in use",
    "container_missing": "the container does not exist",
    "permission_denied": "permission denied",
    "timeout": "timed out",
}


def sandbox_failure_detail(exc: BaseException) -> str:
    """What a tool's error may say about a sandbox failure: the logged fields, in words."""
    fields = sandbox_failure_log(exc)
    kind = str(fields["error_type"])
    if "operation" in fields:
        reason = _FAILURE_REASON_TEXT.get(fields["reason"]) or f"exit {fields['exit_code']}"
        return f"{kind}: docker {fields['operation']} failed ({reason})"
    if "reason" in fields:
        return f"{kind}: {_FAILURE_REASON_TEXT.get(fields['reason'], fields['reason'])}"
    if "strerror" in fields:
        return f"{kind}: {fields['strerror']}"
    if "error" in fields:
        return f"{kind}: {fields['error']}"
    return kind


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
        # Neither docker's output nor the exception's message is logged or
        # reported: either can carry configuration values (environment values,
        # the setup command, paths).
        log.warn("sandbox.unavailable", {"tool": tool_name, **sandbox_failure_log(e)})
        sandbox_ctx = None
        from flocks.sandbox.context import SandboxWorkspaceUnsafe

        failure = str(e) if isinstance(e, SandboxWorkspaceUnsafe) else sandbox_failure_detail(e)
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
