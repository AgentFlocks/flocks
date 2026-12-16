"""Plugin rules: who may see, use and edit which plugin (``/api/plugin-access``).

Every route needs a signed-in user.  What each user may do is decided in
:mod:`flocks.plugin_access.service`; these routes only turn requests into
those calls and refusals into HTTP answers, and leave each change they made
in the audit trail (``plugin_access.*`` events: settings, user groups, grants,
requests and their decisions, hand-overs).
"""

from __future__ import annotations

import json
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from flocks.audit import emit_audit_event
from flocks.auth.context import AuthUser
from flocks.plugin_access import resolve, service
from flocks.plugin_access.engine import subject_level
from flocks.plugin_access.models import PLUGIN_TYPES, AccessRequest, AccessSettings, Grant, GrantSubject, plugin_key
from flocks.plugin_access.store import AccessStore
from flocks.plugin_access.users import Principal, enabled, list_users, principal_of
from flocks.server.auth import get_request_ip, get_request_user_agent, require_user
from flocks.utils.log import Log

router = APIRouter()
log = Log.create(service="routes.plugin_access")

#: Flocks Pro's audit bridge keeps one detail value up to 4096 characters (as JSON) and cuts the
#: rest: a longer list (a batch over many plugins, a big group) is split into ``key``, ``key_2``, ...
_DETAIL_MAX_CHARS = 4000


def _who(user: AuthUser) -> Principal:
    who = principal_of(user)
    if who is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return who


async def _call(coro):
    try:
        return await coro
    except service.AccessError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


async def _audit(
    request: Request, who: Principal, action: str, resource_type: str, resource_id: str, **detail: Any,
) -> None:
    """Leave a change made through these routes in the audit trail (``plugin_access.<action>``).

    Called once the change is made; a failing sink is logged and does not undo it.
    """
    payload: dict[str, Any] = {
        "action": action,
        "actor_id": who.id,
        "actor_name": who.name,
        "user_id": who.id,
        "username": who.name,
        "resource": {"type": resource_type, "id": resource_id},
        "ip": get_request_ip(request),
        "user_agent": get_request_user_agent(request),
    }
    for key, value in detail.items():
        if value is not None:
            payload.update(_split_long(key, value))
    try:
        await emit_audit_event(f"plugin_access.{action}", payload)
    except Exception as exc:  # noqa: BLE001 - the trail must not undo a change already made
        log.warning("plugin_access.audit_failed", {"action": action, "error": str(exc)})


def _split_long(key: str, value: Any) -> dict[str, Any]:
    """*value* under *key*, a list too long for one audit detail value split over ``key_2``, ``key_3``, ..."""
    def size(item: Any) -> int:
        return len(json.dumps(item, ensure_ascii=False, default=str))

    if not isinstance(value, list) or size(value) <= _DETAIL_MAX_CHARS:
        return {key: value}
    parts: list[list[Any]] = [[]]
    used = 2
    for item in value:
        cost = size(item) + 2
        if parts[-1] and used + cost > _DETAIL_MAX_CHARS:
            parts.append([])
            used = 2
        parts[-1].append(item)
        used += cost
    return {key if index == 0 else f"{key}_{index + 1}": part for index, part in enumerate(parts)}


async def _state_for_audit(action: str):
    """The rules as they stand after a change, for its audit event (None: unreadable, the change stands)."""
    try:
        return await AccessStore.state(fresh=True)
    except Exception as exc:  # noqa: BLE001 - the change is made; only its detail is missing
        log.warning("plugin_access.audit_state_unreadable", {"action": action, "error": str(exc)})
        return None


def _plugin_detail(plugin_type: str, plugin_id: str) -> dict[str, str]:
    return {"plugin_type": plugin_type, "plugin_id": plugin_id}


def _request_detail(request: AccessRequest) -> dict[str, Any]:
    """What an audit event says about a request (use, share, transfer) and where it stands."""
    return {
        "request_id": request.id,
        "request_kind": request.kind,
        "request_status": request.status,
        "plugin_type": request.type,
        "plugin_id": request.plugin_id,
        "plugin_name": request.plugin_name or None,
        "requester_id": request.requester_id,
        "requester_name": request.requester_name or None,
        "target_user_id": request.target_user_id,
        "target_user_name": request.target_user_name,
        "proposed_grants": [grant.model_dump(mode="json") for grant in request.proposed_grants] or None,
        "note": request.note or None,
        "decision_note": request.decision_note or None,
    }


def _type(plugin_type: str) -> str:
    if plugin_type not in PLUGIN_TYPES:
        raise HTTPException(status_code=400, detail=f"不支持的插件类型：{plugin_type}")
    return plugin_type


class GrantsRequest(BaseModel):
    grants: list[Grant] = Field(default_factory=list, max_length=200)
    note: str = Field("", max_length=500)


class NoteRequest(BaseModel):
    note: str = Field("", max_length=500)


class TransferRequest(BaseModel):
    to: str = Field(..., min_length=1, max_length=128)
    note: str = Field("", max_length=500)


class PluginRef(BaseModel):
    type: str
    id: str = Field(..., min_length=1, max_length=256)


class BatchRequest(BaseModel):
    plugins: list[PluginRef] = Field(..., min_length=1, max_length=500)
    subject: GrantSubject
    #: None takes the subject's grant away.
    level: Optional[Literal["deny", "view", "use", "edit"]] = None
    #: raise: keep a higher level the subject has (仅追加 / 提权); replace: set it (覆盖为选定档位).
    mode: Literal["raise", "replace"] = "raise"


class SummariesRequest(BaseModel):
    type: str
    ids: list[str] = Field(default_factory=list, max_length=2000)


class GroupRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field("", max_length=200)
    members: list[str] = Field(default_factory=list, max_length=5000)


class GroupUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    description: Optional[str] = Field(None, max_length=200)
    disabled: Optional[bool] = None
    members: Optional[list[str]] = Field(None, max_length=5000)


class HandoffRequest(BaseModel):
    to: str = Field(..., min_length=1, max_length=128)


@router.get("/status", summary="插件权限是否启用、当前用户的待办数")
async def status(user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    if not enabled():
        return {"enabled": False, "isAdmin": who.is_admin, "pending": 0}
    state = await AccessStore.state()
    return {
        "enabled": True,
        "isAdmin": who.is_admin,
        "userId": who.id,
        "pending": await service.pending_count(who),
        "groups": [gid for gid, group in state.groups.items() if who.id in group.members],
        "settings": state.settings.model_dump(mode="json"),
    }


@router.get("/settings", response_model=AccessSettings)
async def get_settings(user: AuthUser = Depends(require_user)) -> AccessSettings:
    _who(user)
    return await service.get_settings()


@router.put("/settings", response_model=AccessSettings)
async def put_settings(req: AccessSettings, request: Request, user: AuthUser = Depends(require_user)) -> AccessSettings:
    who = _who(user)
    settings = await _call(service.update_settings(who, req))
    await _audit(request, who, "settings_update", "plugin_access_settings", "settings",
                 settings=settings.model_dump(mode="json"))
    return settings


@router.get("/users", summary="可以共享给的同事（只有名字和角色）")
async def users(user: AuthUser = Depends(require_user)) -> list[dict[str, Any]]:
    _who(user)
    return [
        {"id": u.id, "name": u.name, "role": u.role, "active": u.active}
        for u in sorted((await list_users(fresh=True)).values(), key=lambda u: u.name)
        if u.active
    ]


@router.get("/groups")
async def groups(user: AuthUser = Depends(require_user)) -> list[dict[str, Any]]:
    return await _call(service.list_groups(_who(user)))


@router.get("/share-targets", summary="可以共享给的用户组（只有名字和人数）")
async def share_targets(user: AuthUser = Depends(require_user)) -> list[dict[str, Any]]:
    return await service.share_targets(_who(user))


@router.post("/groups")
async def create_group(req: GroupRequest, request: Request, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    group = await _call(service.create_group(who, req.name, req.description, req.members))
    await _audit(request, who, "group_create", "user_group", group.id,
                 group_name=group.name, description=group.description or None, members=list(group.members))
    return group.model_dump(mode="json")


@router.put("/groups/{group_id}")
async def update_group(
    group_id: str, req: GroupUpdateRequest, request: Request, user: AuthUser = Depends(require_user),
) -> dict[str, Any]:
    who = _who(user)
    before = (await AccessStore.state(fresh=True)).groups.get(group_id)
    group = await _call(service.update_group(
        who, group_id, name=req.name, description=req.description, disabled=req.disabled, members=req.members,
    ))
    # What the group was and is now, not what the request sent (a form sends unchanged fields too).
    changes = {
        field: {"from": getattr(before, field), "to": getattr(group, field)}
        for field in ("name", "description", "disabled")
        if before is not None and getattr(before, field) != getattr(group, field)
    }
    old_members = set(before.members) if before else set()
    await _audit(
        request, who, "group_update", "user_group", group.id,
        group_name=group.name,
        changes=changes or None,
        members_added=sorted(set(group.members) - old_members) or None,
        members_removed=sorted(old_members - set(group.members)) or None,
    )
    return group.model_dump(mode="json")


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str, request: Request, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    before = (await AccessStore.state(fresh=True)).groups.get(group_id)
    result = await _call(service.delete_group(who, group_id))
    await _audit(request, who, "group_delete", "user_group", group_id,
                 group_name=before.name if before else None,
                 members=list(before.members) if before else None, **result)
    return result


@router.get("/groups/{group_id}/impact")
async def group_impact(group_id: str, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    return await _call(service.group_impact(_who(user), group_id))


@router.get("/groups/{group_id}/plugins")
async def group_plugins(group_id: str, user: AuthUser = Depends(require_user)) -> list[dict[str, Any]]:
    return await _call(service.group_plugins(_who(user), group_id))


@router.get("/plugins/{plugin_type}/{plugin_id}")
async def plugin(plugin_type: str, plugin_id: str, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    return await _call(service.plugin_access_view(_who(user), _type(plugin_type), plugin_id))


@router.put("/plugins/{plugin_type}/{plugin_id}")
async def set_plugin_grants(
    plugin_type: str, plugin_id: str, req: GrantsRequest, request: Request, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    who = _who(user)
    result = await _call(service.set_grants(who, _type(plugin_type), plugin_id, req.grants, note=req.note))
    # The trail says what holds now (an owner's change keeps the admins' denials), or, for a
    # share that waits for an admin (pending: nothing changed yet), what was proposed.
    applied = proposed = None
    if result.request is not None:
        proposed = [grant.model_dump(mode="json") for grant in result.request.proposed_grants]
    elif (state := await _state_for_audit("grants_update")) is not None:
        rule = state.rules.get(plugin_key(plugin_type, plugin_id))
        applied = [grant.model_dump(mode="json") for grant in (rule.grants if rule else [])]
    await _audit(
        request, who, "grants_update", "plugin", plugin_key(plugin_type, plugin_id),
        **_plugin_detail(plugin_type, plugin_id),
        outcome=result.status,
        grants=applied,
        proposed_grants=proposed,
        requested_grants=[grant.model_dump(mode="json") for grant in req.grants],
        request_id=result.request.id if result.request else None,
        note=req.note or None,
    )
    return {
        "status": result.status,
        "request": result.request.model_dump(mode="json") if result.request else None,
    }


@router.post("/plugins/{plugin_type}/{plugin_id}/preview")
async def preview(
    plugin_type: str, plugin_id: str, req: GrantsRequest, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    return await _call(service.preview(_who(user), _type(plugin_type), plugin_id, req.grants))


@router.post("/plugins/{plugin_type}/{plugin_id}/request-use")
async def request_use(
    plugin_type: str, plugin_id: str, req: NoteRequest, request: Request, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    who = _who(user)
    asked = await _call(service.request_use(who, _type(plugin_type), plugin_id, req.note))
    await _audit(request, who, "request_use", "plugin", plugin_key(asked.type, asked.plugin_id), **_request_detail(asked))
    return asked.model_dump(mode="json")


@router.post("/plugins/{plugin_type}/{plugin_id}/transfer")
async def transfer(
    plugin_type: str, plugin_id: str, req: TransferRequest, request: Request, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    who = _who(user)
    offered = await _call(service.request_transfer(who, _type(plugin_type), plugin_id, req.to, req.note))
    await _audit(
        request, who, "request_transfer", "plugin", plugin_key(offered.type, offered.plugin_id), **_request_detail(offered),
    )
    return offered.model_dump(mode="json")


@router.post("/batch")
async def batch(req: BatchRequest, request: Request, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    refs = [(_type(item.type), item.id) for item in req.plugins]
    result = await _call(service.batch_grant(who, refs, req.subject, req.level, mode=req.mode))
    # The level the subject has on each plugin now: the batch lowers 可编辑 to 可使用 where it may
    # not be edited, keeps a higher level in 仅追加 mode, and grants the plugin a node's tool names.
    # A skipped plugin says why in skipped: one an admin may not manage (a colleague's, shared with
    # nobody) must not have its grants told here.
    skipped = {plugin_key(item["type"], item["id"]) for item in result.get("skipped", [])}
    state = await _state_for_audit("grants_batch")
    applied: Optional[list[dict[str, str]]] = None
    if state is not None:
        applied = []
        for plugin_type, plugin_id in dict.fromkeys(refs):
            ref = resolve.runtime_ref(plugin_type, plugin_id)
            if plugin_key(ref.type, ref.id) in skipped:
                continue
            rule = state.rules.get(plugin_key(ref.type, ref.id))
            level = subject_level(rule, req.subject)
            if level is None and rule is None and req.subject.kind == "all":
                level = "use"  # a plugin without a rule is everyone's to use
            applied.append({"plugin": plugin_key(ref.type, ref.id), "level": level or "none"})
    await _audit(
        request, who, "grants_batch", "plugin_access_subject", req.subject.key(),
        # Not "subject": the audit trail reads that key as who acted.
        grant_subject=req.subject.model_dump(mode="json"),
        requested_level=req.level or "removed",
        mode=req.mode,
        applied=applied,
        **result,
    )
    return result


@router.post("/summaries", summary="一批插件各自对当前用户的权限（能力页的归属徽章、共享按钮用）")
async def summaries(req: SummariesRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    plugin_type = _type(req.type)
    if not enabled():
        return {"enabled": False, "items": {}}
    state = await AccessStore.state()
    users_by_id = await list_users()
    owner_active = await service.owner_active_fn()
    requested = await service.my_pending_use(who)
    items: dict[str, Any] = {}
    for plugin_id in dict.fromkeys(req.ids):
        # A workflow node names the tool it calls; the answer is about the plugin a run checks.
        ref = resolve.runtime_ref(plugin_type, plugin_id)
        info = await resolve.describe(ref.type, ref.id)
        item = await service.summary(
            who, ref.type, ref.id, has_code=info.has_code,
            state=state, users=users_by_id, owner_active=owner_active, requested=requested,
        )
        if item["level"] == "none":
            # Not even its owner is told about a plugin this user may not see.
            continue
        items[plugin_id] = item
    return {"enabled": True, "items": items}


@router.get("/requests")
async def requests(
    status: Optional[Literal["pending", "done"]] = Query(None),
    user: AuthUser = Depends(require_user),
) -> list[dict[str, Any]]:
    return await service.list_requests_for(_who(user), status=status)


@router.post("/requests/{request_id}/approve")
async def approve(request_id: str, req: NoteRequest, request: Request, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    decided = await _call(service.decide_request(who, request_id, True, req.note))
    # request_status says what came of it: approved, or invalid (the plugin moved on, a deny still applies).
    await _audit(
        request, who, "request_approve", "plugin_access_request", decided.id,
        **_request_detail(decided), plugin=plugin_key(decided.type, decided.plugin_id),
    )
    return decided.model_dump(mode="json")


@router.post("/requests/{request_id}/reject")
async def reject(request_id: str, req: NoteRequest, request: Request, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    decided = await _call(service.decide_request(who, request_id, False, req.note))
    await _audit(
        request, who, "request_reject", "plugin_access_request", decided.id,
        **_request_detail(decided), plugin=plugin_key(decided.type, decided.plugin_id),
    )
    return decided.model_dump(mode="json")


@router.post("/requests/{request_id}/cancel")
async def cancel(request_id: str, request: Request, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    cancelled = await _call(service.cancel_request(who, request_id))
    await _audit(
        request, who, "request_cancel", "plugin_access_request", cancelled.id,
        **_request_detail(cancelled), plugin=plugin_key(cancelled.type, cancelled.plugin_id),
    )
    return cancelled.model_dump(mode="json")


@router.get(
    "/users/{user_id}/owned",
    summary="账号名下的个人插件（删除、停用账号前看）：能看到的列名字，没共享的只给个数",
)
async def owned(user_id: str, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    who = _who(user)
    if not who.is_admin and who.id != user_id:
        raise HTTPException(status_code=403, detail="仅管理员可执行该操作")
    if not enabled():
        return {"plugins": [], "hiddenCount": 0}
    return await service.owned_by(who, user_id)


@router.post("/users/{user_id}/handoff", summary="把账号名下的个人插件移交给另一个账号")
async def handoff(
    user_id: str, req: HandoffRequest, request: Request, user: AuthUser = Depends(require_user),
) -> dict[str, Any]:
    who = _who(user)
    result = await _call(service.handoff(who, user_id, req.to))
    await _audit(request, who, "handoff", "user", user_id, from_user_id=user_id, to_user_id=req.to, **result)
    return result
