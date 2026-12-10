"""Plugin rules: who may see, use and edit which plugin (``/api/plugin-access``).

Every route needs a signed-in user.  What each user may do is decided in
:mod:`flocks.plugin_access.service`; these routes only turn requests into
those calls and refusals into HTTP answers.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from flocks.auth.context import AuthUser
from flocks.plugin_access import resolve, service
from flocks.plugin_access.models import PLUGIN_TYPES, AccessSettings, Grant, GrantSubject
from flocks.plugin_access.store import AccessStore
from flocks.plugin_access.users import Principal, enabled, list_users, principal_of
from flocks.server.auth import require_user

router = APIRouter()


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
async def put_settings(req: AccessSettings, user: AuthUser = Depends(require_user)) -> AccessSettings:
    return await _call(service.update_settings(_who(user), req))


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
async def create_group(req: GroupRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    group = await _call(service.create_group(_who(user), req.name, req.description, req.members))
    return group.model_dump(mode="json")


@router.put("/groups/{group_id}")
async def update_group(group_id: str, req: GroupUpdateRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    group = await _call(service.update_group(
        _who(user), group_id, name=req.name, description=req.description, disabled=req.disabled, members=req.members,
    ))
    return group.model_dump(mode="json")


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    return await _call(service.delete_group(_who(user), group_id))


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
    plugin_type: str, plugin_id: str, req: GrantsRequest, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    result = await _call(service.set_grants(_who(user), _type(plugin_type), plugin_id, req.grants, note=req.note))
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
    plugin_type: str, plugin_id: str, req: NoteRequest, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    request = await _call(service.request_use(_who(user), _type(plugin_type), plugin_id, req.note))
    return request.model_dump(mode="json")


@router.post("/plugins/{plugin_type}/{plugin_id}/transfer")
async def transfer(
    plugin_type: str, plugin_id: str, req: TransferRequest, user: AuthUser = Depends(require_user)
) -> dict[str, Any]:
    request = await _call(service.request_transfer(_who(user), _type(plugin_type), plugin_id, req.to, req.note))
    return request.model_dump(mode="json")


@router.post("/batch")
async def batch(req: BatchRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    refs = [(_type(item.type), item.id) for item in req.plugins]
    return await _call(service.batch_grant(_who(user), refs, req.subject, req.level, mode=req.mode))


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
async def approve(request_id: str, req: NoteRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    request = await _call(service.decide_request(_who(user), request_id, True, req.note))
    return request.model_dump(mode="json")


@router.post("/requests/{request_id}/reject")
async def reject(request_id: str, req: NoteRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    request = await _call(service.decide_request(_who(user), request_id, False, req.note))
    return request.model_dump(mode="json")


@router.post("/requests/{request_id}/cancel")
async def cancel(request_id: str, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    request = await _call(service.cancel_request(_who(user), request_id))
    return request.model_dump(mode="json")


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
async def handoff(user_id: str, req: HandoffRequest, user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    return await _call(service.handoff(_who(user), user_id, req.to))
