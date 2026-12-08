"""
Sandbox metadata a tool call carries.

The chat loop (``StreamProcessor``) and a tool run directly over HTTP in a
session's context describe the sandbox to a tool the same way: the policy
metadata for extensions and, for the tools that work on files or run code,
the container and workspace to use.  Those tools take the host path when no
sandbox is in their context, so when sandbox mode applies and the sandbox
cannot be prepared -- or whether it applies cannot be told -- they are
refused instead of run on the host.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from flocks.utils.log import Log

log = Log.create(service="sandbox.tool_meta")

# Tools that run inside the sandbox when it is given to them in their context:
# bash runs in the container; the file and code tools resolve their paths
# through ``flocks.tool.path_utils.resolve_tool_path`` (contained to the
# sandbox workspace); the workflow tools run the workflow's Python there.
# Each of them works on the host when the context carries no sandbox.
SANDBOX_CONTEXT_TOOLS = frozenset({
    "bash",
    "read", "write", "edit", "apply_patch",
    "copy", "move", "delete", "mkdir",
    "glob", "grep", "lsp", "doc_parser",
    "run_workflow", "run_workflow_node",
})


def sandbox_unavailable_error(detail: Optional[str] = None) -> str:
    """The error a tool gets when sandbox mode needs a sandbox that is not there."""
    message = (
        "Sandbox mode is on for this agent, but its sandbox could not be prepared; "
        "the tool was not run on the host."
    )
    detail = (detail or "").strip()
    return f"{message} ({detail})" if detail else message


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
    return info


def sandbox_failure_detail(exc: BaseException) -> str:
    """What a tool's error may say about a sandbox failure: the logged fields, in words."""
    fields = sandbox_failure_log(exc)
    kind = str(fields["error_type"])
    if "operation" in fields:
        return f"{kind}: docker {fields['operation']} failed ({fields['reason']})"
    if "reason" in fields:
        return f"{kind}: {fields['reason']}"
    if "strerror" in fields:
        return f"{kind}: {fields['strerror']}"
    if "error" in fields:
        return f"{kind}: {fields['error']}"
    return kind


def sandbox_tool_extra(sandbox_ctx: Any, sandbox_cfg: Any) -> Dict[str, Any]:
    """The ``ToolContext.extra`` entries describing a resolved sandbox."""
    from flocks.sandbox.types import BashSandboxConfig

    sandbox = BashSandboxConfig(
        container_name=sandbox_ctx.container_name,
        workspace_dir=sandbox_ctx.workspace_dir,
        container_workdir=sandbox_ctx.container_workdir,
        env=sandbox_ctx.docker.env,
    )
    extra: Dict[str, Any] = {
        "sandbox": {
            **sandbox.model_dump(exclude_none=True),
            "workspace_access": sandbox_ctx.workspace_access,
            "agent_workspace_dir": sandbox_ctx.agent_workspace_dir,
        }
    }
    elevated_cfg = getattr(sandbox_cfg, "elevated", None)
    if elevated_cfg and elevated_cfg.enabled:
        extra["sandbox_elevated"] = {
            "enabled": True,
            "tools": elevated_cfg.tools or ["bash"],
        }
    return extra


async def resolve_tool_sandbox_meta(
    *,
    tool_name: str,
    config_data: Optional[Dict[str, Any]],
    session_key: str,
    agent_id: str,
    main_session_key: str,
    workspace_dir: Optional[str],
) -> Dict[str, Any]:
    """Sandbox metadata for one tool call, as the chat loop resolves it.

    Returns ``{"blocked": bool, "error": Optional[str], "extra": dict}``.
    ``blocked`` is set for a sandbox-context tool when sandbox mode applies to
    the agent but the sandbox could not be prepared, or when whether it
    applies could not be determined.
    """
    from flocks.sandbox.config import resolve_sandbox_config_for_agent
    from flocks.sandbox.context import resolve_sandbox_context
    from flocks.sandbox.runtime_status import resolve_sandbox_runtime_status

    result: Dict[str, Any] = {"blocked": False, "error": None, "extra": {}}
    needs_context = tool_name in SANDBOX_CONTEXT_TOOLS
    try:
        runtime = resolve_sandbox_runtime_status(
            config_data=config_data,
            session_key=session_key,
            agent_id=agent_id,
            main_session_key=main_session_key,
        )
        sandbox_cfg = (
            resolve_sandbox_config_for_agent(config_data=config_data, agent_id=agent_id)
            if runtime.sandboxed and needs_context
            else None
        )
    except Exception as exc:  # malformed sandbox settings
        # Only the exception type leaves the server: a validation message can
        # carry configuration values, secrets resolved into them included.
        log.warn("sandbox.tool_meta.policy_unknown", {"tool": tool_name, **sandbox_failure_log(exc)})
        if needs_context:
            result["blocked"] = True
            result["error"] = sandbox_policy_unknown_error(sandbox_failure_detail(exc))
        return result
    if not runtime.sandboxed:
        return result

    # Sandbox tool constraints are policy input owned by the policy extension;
    # Flocks only carries them.
    result["extra"]["sandbox_tool_policy"] = runtime.tool_policy_metadata
    if not needs_context:
        return result

    failure: Optional[str] = None
    sandbox_ctx = None
    try:
        sandbox_ctx = await resolve_sandbox_context(
            config_data=config_data,
            session_key=session_key,
            agent_id=agent_id,
            main_session_key=main_session_key,
            workspace_dir=workspace_dir,
        )
    except Exception as exc:  # Docker missing, image pull failed, ...
        failure = sandbox_failure_detail(exc)
        log.warn("sandbox.tool_meta.resolve_failed", {"tool": tool_name, **sandbox_failure_log(exc)})

    if sandbox_ctx is None:
        # Also when bash asks for the host: the call's final input is not known
        # here (a policy hook may still change it), so nothing runs on the host.
        result["blocked"] = True
        result["error"] = sandbox_unavailable_error(failure)
        return result

    result["extra"].update(sandbox_tool_extra(sandbox_ctx, sandbox_cfg))
    return result


__all__ = [
    "SANDBOX_CONTEXT_TOOLS",
    "resolve_tool_sandbox_meta",
    "sandbox_failure_detail",
    "sandbox_failure_log",
    "sandbox_policy_unknown_error",
    "sandbox_tool_extra",
    "sandbox_unavailable_error",
]
