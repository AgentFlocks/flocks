"""Who may change Flocks' shared configuration through a tool.

The REST routes that add MCP servers, model providers or skills require an
administrator.  The tools doing the same work (``flocks_mcp``,
``add_provider``/``add_model``, ``flocks_skills``) reach the same shared
configuration, so they keep the same rule instead of being a way around it.
"""

from __future__ import annotations

from typing import Any, Optional

from flocks.utils.log import Log

log = Log.create(service="tool.management_access")


def _denied(action: str) -> str:
    return f"仅管理员可执行该操作：{action}。请联系管理员在管理页面完成，或由管理员发起本次对话。"


class _Unknown(Exception):
    """The person behind a run could not be determined."""


async def _session_owner_id(ctx: Any) -> Optional[str]:
    """The owner of the session *ctx* runs in; None when there is no owner.

    Raises :class:`_Unknown` when the session store cannot be read: a run of
    a member's session must not pass for an ownerless one.
    """
    extra = getattr(ctx, "extra", None)
    if isinstance(extra, dict):
        profile = extra.get("session_execution_profile")
        if isinstance(profile, dict):
            owner = str(profile.get("owner_user_id") or "").strip()
            if owner:
                return owner
    session_id = getattr(ctx, "session_id", None)
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    session_id = session_id.strip()
    try:
        from flocks.session.session import Session
        from flocks.storage.storage import Storage

        session = await Session.get_by_id_unfiltered(session_id)
        if session is None:
            # get_by_id answers None for a storage failure as for a missing
            # session: only a session with no stored record at all (CLI and
            # TUI contexts, "http-tool") counts as nobody's.
            keys = await Storage.list_keys(prefix="session:")
            if any(key.endswith(f":{session_id}") for key in keys):
                raise _Unknown("session record could not be read")
            return None
    except _Unknown:
        raise
    except Exception as exc:
        log.warn("management_access.session_lookup_failed", {"session_id": session_id, "error_type": type(exc).__name__})
        raise _Unknown(type(exc).__name__) from exc
    return str(getattr(session, "owner_user_id", "") or "").strip() or None


def _unattended_workflow_run(ctx: Any) -> bool:
    """A workflow run nobody signed in started: a schedule, trigger, ingest
    source, published service or task.

    Such a run works in a temporary session (``build_workflow_tool_context``)
    that the server owns only because nobody was signed in, or in no session
    at all (Kafka's no-session mode); neither says anything about who
    configured the workflow. A run of the local CLI is the machine owner's,
    like other CLI contexts.
    """
    extra = getattr(ctx, "extra", None)
    if not isinstance(extra, dict) or not (extra.get("workflow_temp_parent") or extra.get("workflow_no_session")):
        return False
    workflow = extra.get("workflow_context")
    return not (isinstance(workflow, dict) and workflow.get("action_name") == "cli")


async def management_denied(ctx: Any, action: str) -> Optional[str]:
    """Why the person behind *ctx* may not *action*; None when they may.

    The person is the signed-in user of the HTTP request the tool runs under
    (a direct tool call, or the chat turn that request started), else the
    owner of the session the tool runs in.  Administrators, the API-token
    service identity, and runs with no person behind them (CLI and TUI
    clients, sessions without an owner) keep access.  When the person cannot
    be determined -- the session or user store fails, the owner's account no
    longer exists, or a workflow runs unattended -- the action is refused.
    """
    from flocks.auth.context import API_TOKEN_SERVICE_USER_ID, get_current_auth_user

    user = get_current_auth_user()
    if user is not None:
        if getattr(user, "id", None) == API_TOKEN_SERVICE_USER_ID or getattr(user, "role", None) == "admin":
            return None
        return _denied(action)
    if _unattended_workflow_run(ctx):
        return _denied(action)

    try:
        owner_id = await _session_owner_id(ctx)
    except _Unknown:
        return _denied(action)
    if not owner_id or owner_id == API_TOKEN_SERVICE_USER_ID:
        return None
    try:
        from flocks.auth.service import AuthService

        owner = await AuthService.get_user_by_id(owner_id)
    except Exception as exc:
        log.warn("management_access.owner_lookup_failed", {"owner_id": owner_id, "error_type": type(exc).__name__})
        return _denied(action)
    if owner is not None and getattr(owner, "role", None) == "admin":
        return None
    return _denied(action)


__all__ = ["management_denied"]
