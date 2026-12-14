"""The pages' routes under the plugin rules.

A route that reads or changes one plugin asks :func:`require` for the level
it needs (``view``, ``use``, ``edit`` or ``manage``): a plugin the user may
not see answers 404, as if it did not exist, and one they may see but not
change answers 403 with the reason.  Lists leave out what the user may not
see (:func:`visible_only`).  What a user creates on a page is theirs
(:func:`claim`); what is deleted loses its rule (:func:`forget`).

The workflow routes are many: :func:`workflow_guard` runs before each of
them and picks the level from the route.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Optional, TypeVar

from fastapi import HTTPException, Request

from flocks.plugin_access import resolve, service
from flocks.plugin_access.engine import Decision
from flocks.plugin_access.models import EDITABLE_BY_OTHERS
from flocks.plugin_access.users import Principal, current, enabled
from flocks.utils.log import Log

log = Log.create(service="plugin_access.guards")

T = TypeVar("T")

NOT_FOUND = "插件不存在或没有开放给你"
_NEEDS = {
    "view": "查看",
    "use": "使用",
    "edit": "修改",
    "manage": "管理",
}


def principal() -> Optional[Principal]:
    return current()


async def require(plugin_type: str, plugin_id: str, need: str) -> Decision:
    if not enabled():
        return service.OFF
    who = principal()
    if who is None:
        return service.OFF
    info = await resolve.describe(plugin_type, plugin_id)
    verdict = await service.decision(who, plugin_type, plugin_id, info=info)
    if not verdict.visible:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    allowed = {
        "view": verdict.visible,
        "use": verdict.usable,
        "edit": verdict.editable,
        "manage": verdict.can_manage,
    }[need]
    if not allowed:
        if verdict.reason == "review":
            reason = service.UNDER_REVIEW
        elif need == "edit" and verdict.ownership == "official":
            reason = "官方插件只读"
        elif need == "edit" and verdict.usable and (info.has_code or plugin_type not in EDITABLE_BY_OTHERS):
            reason = "会运行代码的插件只有所有者和管理员能改"
        elif need == "manage":
            reason = "只有所有者和管理员能删除、停用或设置谁能用"
        elif need == "use":
            reason = "还没有开放给你使用，可以在插件广场申请使用"
        else:
            reason = "没有开放编辑给你"
        raise HTTPException(status_code=403, detail=f"不能{_NEEDS[need]}这个插件：{reason}")
    return verdict


async def require_runtime(plugin_type: str, plugin_id: str) -> None:
    """The user may run the plugin they named, now (no file is read).

    Work no user started passes, as in :func:`require`; admins run what they
    manage, but not a colleague's plugin shared with nobody.
    """
    who = principal()
    if not enabled() or who is None:
        return
    verdict = await service.runtime_decision(who, plugin_type, plugin_id)
    if verdict.usable:
        return
    if not verdict.visible:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    if verdict.reason == "review":
        raise HTTPException(status_code=403, detail=f"不能使用这个插件：{service.UNDER_REVIEW}")
    raise HTTPException(status_code=403, detail="不能使用这个插件：还没有开放给你使用，可以在插件广场申请使用")


async def visible_only(plugin_type: str, items: Iterable[T], key: Callable[[T], str]) -> list[T]:
    items = list(items)
    if not enabled():
        return items
    hidden = await service.hidden(principal())
    if not hidden:
        return items
    return [item for item in items if (plugin_type, key(item)) not in hidden]


async def hidden_tool_names() -> set[str]:
    """Tools whose tool or device plugin the signed-in user may not see (lists leave them out)."""
    if not enabled():
        return set()
    hidden = await service.hidden(principal())
    if not hidden:
        return set()
    return {name for name, ref in resolve.tool_plugins().items() if (ref.type, ref.id) in hidden}


async def claim(plugin_type: str, plugin_id: str, *, new: bool = False) -> None:
    """The signed-in user created the plugin on a page: it is theirs.

    *new*: the route made sure no such plugin existed, so a rule found under
    its name is a leftover and is replaced.
    """
    resolve.invalidate()
    try:
        await service.claim(principal(), plugin_type, plugin_id, replace=new)
    except Exception as exc:  # the plugin exists already; its ownership is a record about it
        log.error("plugin_access.claim_failed", {"type": plugin_type, "id": plugin_id, "error": str(exc)})


async def rename(plugin_type: str, old_id: str, new_id: str) -> None:
    resolve.invalidate()
    try:
        await service.rename_plugin(plugin_type, old_id, new_id)
    except Exception as exc:
        log.error("plugin_access.rename_failed", {"type": plugin_type, "old": old_id, "new": new_id, "error": str(exc)})


async def installed(plugin_type: str, plugin_id: str, *, open_to: Optional[str] = None,
                    groups: Optional[list[str]] = None, install_path: Optional[str] = None,
                    risk: Optional[str] = None, suite: Optional[str] = None) -> None:
    """An admin installed a plugin (from the hub or another source): who may use it, by the install policy."""
    try:
        await service.on_hub_installed(
            principal(), plugin_type, plugin_id, open_to=open_to, groups=groups, install_path=install_path, risk=risk,
            suite=suite,
        )
    except Exception as exc:
        log.error("plugin_access.install_rule_failed", {"type": plugin_type, "id": plugin_id, "error": str(exc)})


def new_tool_plugin(path: Path | str) -> Optional[str]:
    """The id of the tool plugin a tool file about to be written at *path* starts.

    None when a plugin of that id is on disk already (the file joins it, or shares
    its id: either way its rule stays) or *path* is not a tool plugin's.
    """
    found = resolve.plugin_for_path(path)
    if found is None or found.type != "tool" or resolve.tool_plugin_present("tool", found.dir_id):
        return None
    return found.dir_id


async def forget_tool_plugin_if_gone(plugin_id: str) -> None:
    """A tool was deleted: once its plugin has no definition left, its rule goes too,
    so a plugin made later under the id does not inherit who could use this one."""
    try:
        gone = not resolve.tool_plugin_present("tool", plugin_id)
    except Exception as exc:
        log.error("plugin_access.forget_failed", {"type": "tool", "id": plugin_id, "error": str(exc)})
        return
    if gone:
        await forget("tool", plugin_id)


async def forget(plugin_type: str, plugin_id: str) -> None:
    resolve.invalidate()
    try:
        await service.forget_plugin(plugin_type, plugin_id)
    except Exception as exc:
        log.error("plugin_access.forget_failed", {"type": plugin_type, "id": plugin_id, "error": str(exc)})


def is_member() -> bool:
    who = principal()
    return enabled() and who is not None and not who.is_admin


# ---------------------------------------------------------------------------
# Workflow routes
# ---------------------------------------------------------------------------

_WORKFLOW_USE = {
    ("POST", "/workflow/{workflow_id}/run"),
    ("POST", "/workflow/{workflow_id}/run-node"),
    ("POST", "/workflow/{workflow_id}/history/{exec_id}/cancel"),
    ("POST", "/workflow/{workflow_id}/validate"),
    ("POST", "/workflow-center/{workflow_id}/invoke"),
    ("POST", "/workflow/{workflow_id}/triggers/{trigger_id}/preview-mapping"),
    ("POST", "/workflow/{workflow_id}/triggers/{trigger_id}/test"),
    ("POST", "/workflow/{workflow_id}/poller-run-once"),
    # Configurations can carry an integration's credentials.
    ("GET", "/workflow/{workflow_id}/config"),
    ("GET", "/workflow/{workflow_id}/kafka-config"),
    ("GET", "/workflow/{workflow_id}/poller-config"),
    ("GET", "/workflow/{workflow_id}/syslog-config"),
}
_WORKFLOW_MANAGE = {
    ("DELETE", "/workflow/{workflow_id}"),
}


def _route_template(request: Request) -> str:
    route = request.scope.get("route")
    return str(getattr(route, "path", "") or "")


async def workflow_guard(request: Request) -> None:
    """Before every workflow route: the level its workflow needs (view to read, use to run, edit to change)."""
    workflow_id = request.path_params.get("workflow_id")
    if not workflow_id or not enabled():
        return
    template = _route_template(request)
    for prefix in ("/api", "/app"):
        if template.startswith(prefix + "/"):
            template = template[len(prefix):]
    method = request.method.upper()
    if (method, template) in _WORKFLOW_MANAGE:
        need = "manage"
    elif (method, template) in _WORKFLOW_USE:
        need = "use"
    elif method in {"GET", "HEAD", "OPTIONS"}:
        need = "view"
    else:
        need = "edit"
    await require("workflow", str(workflow_id), need)


def agent_is_plugin(name: str) -> bool:
    """A plugin agent (files under a plugins directory) -- not a built-in one."""
    return name in resolve.agent_index()


async def agent_is_governed(name: str) -> bool:
    return agent_is_plugin(name) or name in await resolve.storage_agent_names()
