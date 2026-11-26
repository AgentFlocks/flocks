"""Scene manager routes: a scene suite's detail, files, switch, configuration, check, use, records and groups.

Listing, install, update and uninstall stay with the hub routes
(``flocks.server.routes.hub``); these add what the scene manager keeps about
each suite (``flocks.hub.scenes``), and deleting a custom scene that is not
installed (卸载并删除, done by the extension that added it).  Every route answers a suite the user may
not see as it answers one that does not exist.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from flocks.auth.context import AuthUser
from flocks.hub.models import HubFileContent, HubFileNode
from flocks.hub.scenes import service
from flocks.hub.scenes.models import SceneValidationResult
from flocks.server.auth import require_user

router = APIRouter()


def _fail(exc: service.SceneError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


async def _call(coro):
    try:
        return await coro
    except service.SceneError as exc:
        raise _fail(exc) from exc


class EnabledRequest(BaseModel):
    enabled: bool


class ConfigSaveRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    validate_after: bool = Field(False, alias="validate")

    model_config = {"populate_by_name": True}


MAX_SECRET_LENGTH = 8192


async def _body(request: Request, model: type[BaseModel]) -> Any:
    """The request body checked against *model*, refused without repeating what was sent.

    Configuration values and secrets come through these routes: the default
    validation answer would echo the submitted input back (and into logs).
    """
    try:
        raw = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=422, detail={"code": "scene_request_invalid", "message": "请求内容不是有效的 JSON"}) from exc
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        fields = sorted({".".join(str(part) for part in error.get("loc", ())) or "body" for error in exc.errors()})
        raise HTTPException(status_code=422, detail={
            "code": "scene_request_invalid",
            "message": "请求内容不符合要求：" + "、".join(fields),
        }) from None


class SecretRequest(BaseModel):
    value: str = Field(..., min_length=1, max_length=MAX_SECRET_LENGTH)


class PreparedSecretRequest(SecretRequest):
    targetVersion: str = Field(..., min_length=1, max_length=64)


class RestoreRequest(BaseModel):
    version: int


class PreparedRequest(BaseModel):
    targetVersion: str
    values: dict[str, Any] = Field(default_factory=dict)


class GroupCreateRequest(BaseModel):
    name: str
    firstSuiteId: Optional[str] = None


class GroupRenameRequest(BaseModel):
    name: str


class GroupOrderRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)


class GroupMemberRequest(BaseModel):
    groupId: Optional[str] = None


@router.get("/hub/scene-groups", response_model=service.GroupsView)
async def scene_groups(user: AuthUser = Depends(require_user)):
    return await _call(service.groups_view(user))


@router.post("/hub/scene-groups", response_model=service.GroupsView)
async def create_scene_group(req: GroupCreateRequest, user: AuthUser = Depends(require_user)):
    return await _call(service.create_group(user, req.name, req.firstSuiteId))


@router.put("/hub/scene-groups/order", response_model=service.GroupsView)
async def reorder_scene_groups(req: GroupOrderRequest, user: AuthUser = Depends(require_user)):
    return await _call(service.reorder_groups(user, req.ids))


@router.put("/hub/scene-groups/members/{suite_id}", response_model=service.GroupsView)
async def move_scene_to_group(suite_id: str, req: GroupMemberRequest, user: AuthUser = Depends(require_user)):
    return await _call(service.move_to_group(user, suite_id, req.groupId))


@router.patch("/hub/scene-groups/{group_id}", response_model=service.GroupsView)
async def rename_scene_group(group_id: str, req: GroupRenameRequest, user: AuthUser = Depends(require_user)):
    return await _call(service.rename_group(user, group_id, req.name))


@router.delete("/hub/scene-groups/{group_id}", response_model=service.GroupsView)
async def delete_scene_group(group_id: str, user: AuthUser = Depends(require_user)):
    return await _call(service.delete_group(user, group_id))


@router.get("/hub/scene-pins", response_model=service.PinsView)
async def scene_pins(user: AuthUser = Depends(require_user)):
    return await _call(service.pins_view(user))


@router.put("/hub/scene-pins/{suite_id}", response_model=service.PinsView)
async def pin_scene(suite_id: str, user: AuthUser = Depends(require_user)):
    return await _call(service.pin(user, suite_id))


@router.delete("/hub/scene-pins/{suite_id}", response_model=service.PinsView)
async def unpin_scene(suite_id: str, user: AuthUser = Depends(require_user)):
    return await _call(service.unpin(user, suite_id))


@router.get("/hub/scene-suites/{suite_id}", response_model=service.SceneDetail)
async def scene_suite_detail(suite_id: str, user: AuthUser = Depends(require_user)):
    """The detail drawer: overview, README, dependencies, permissions and versions.

    A locked (unlicensed) suite and one still to be launched have no detail.
    """
    return await _call(service.detail(suite_id, user))


@router.delete("/hub/scene-suites/{suite_id}")
async def delete_scene_suite(suite_id: str, user: AuthUser = Depends(require_user)):
    """卸载并删除 (after its uninstall) and 删除 of a custom scene that is not installed."""
    await _call(service.delete_suite(suite_id, user))
    return {"deleted": True}


@router.get("/hub/scene-suites/{suite_id}/files", response_model=Optional[HubFileNode])
async def scene_suite_files(suite_id: str, user: AuthUser = Depends(require_user)):
    # Who may see the suite and the files read, as of one state of ownership.
    async def run():
        entry = await service.get_suite(suite_id, user)
        service._require_open(entry)
        return await asyncio.to_thread(service.file_tree, suite_id, entry.installed)

    return await _call(service._visibly(run))


@router.get("/hub/scene-suites/{suite_id}/files/content", response_model=HubFileContent)
async def scene_suite_file_content(suite_id: str, path: str = Query(...), user: AuthUser = Depends(require_user)):
    async def run():
        entry = await service.get_suite(suite_id, user)
        service._require_open(entry)
        return await asyncio.to_thread(service.file_content, suite_id, entry.installed, path)

    return await _call(service._visibly(run))


@router.post("/hub/scene-suites/{suite_id}/enabled", response_model=service.SceneSuiteEntry)
async def scene_suite_enabled(suite_id: str, req: EnabledRequest, user: AuthUser = Depends(require_user)):
    return await _call(service.set_enabled(suite_id, req.enabled, user))


@router.get("/hub/scene-suites/{suite_id}/config", response_model=service.SceneConfigView)
async def scene_suite_config(suite_id: str, user: AuthUser = Depends(require_user)):
    return await _call(service.config_view(suite_id, user))


@router.put("/hub/scene-suites/{suite_id}/config", response_model=service.SceneConfigView)
async def save_scene_suite_config(suite_id: str, request: Request, user: AuthUser = Depends(require_user)):
    req = await _body(request, ConfigSaveRequest)
    return await _call(service.save_config(suite_id, req.values, user, validate=req.validate_after))


@router.put("/hub/scene-suites/{suite_id}/config/secrets/{key}", response_model=service.SceneConfigView)
async def save_scene_suite_secret(suite_id: str, key: str, request: Request, user: AuthUser = Depends(require_user)):
    req = await _body(request, SecretRequest)
    return await _call(service.set_config_secret(suite_id, key, req.value, user))


@router.post("/hub/scene-suites/{suite_id}/config/restore", response_model=service.SceneConfigView)
async def restore_scene_suite_config(suite_id: str, req: RestoreRequest, user: AuthUser = Depends(require_user)):
    return await _call(service.restore_config(suite_id, req.version, user))


@router.get("/hub/scene-suites/{suite_id}/update-check", response_model=service.UpdateCheck)
async def scene_suite_update_check(suite_id: str, user: AuthUser = Depends(require_user)):
    async def run():
        entry = await service.get_suite(suite_id, user)
        service._require_open(entry)
        return await service.update_check(suite_id, user)

    return await _call(run())


@router.put("/hub/scene-suites/{suite_id}/config/prepared", response_model=service.UpdateCheck)
async def save_scene_suite_prepared(suite_id: str, request: Request, user: AuthUser = Depends(require_user)):
    req = await _body(request, PreparedRequest)
    return await _call(service.save_prepared(suite_id, req.targetVersion, req.values, user))


@router.put("/hub/scene-suites/{suite_id}/config/prepared/secrets/{key}", response_model=service.UpdateCheck)
async def save_scene_suite_prepared_secret(suite_id: str, key: str, request: Request, user: AuthUser = Depends(require_user)):
    """A secret the version an update installs adds: kept apart until that update succeeds."""
    req = await _body(request, PreparedSecretRequest)
    return await _call(service.save_prepared_secret(suite_id, req.targetVersion, key, req.value, user))


@router.post("/hub/scene-suites/{suite_id}/validate", response_model=SceneValidationResult)
async def validate_scene_suite(suite_id: str, user: AuthUser = Depends(require_user)):
    return await _call(service.validate(suite_id, user))


@router.get("/hub/scene-suites/{suite_id}/records", response_model=service.RecordsPage)
async def scene_suite_records(
    suite_id: str,
    type: Optional[str] = Query(default=None),  # noqa: A002 - API field name
    status: Optional[str] = Query(default=None),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    user: AuthUser = Depends(require_user),
):
    kinds = [item for item in (type or "").split(",") if item] or None
    statuses = [item for item in (status or "").split(",") if item] or None
    return await _call(service.records(suite_id, user, kinds=kinds, statuses=statuses, offset=offset, limit=limit))


@router.post("/hub/scene-suites/{suite_id}/use", response_model=service.SceneUse)
async def use_scene_suite(suite_id: str, user: AuthUser = Depends(require_user)):
    """What 立即使用 opens: the workspace route, or what a new Rex session needs to reference the scene."""
    return await _call(service.prepare_use(suite_id, user))


@router.post("/hub/scene-suites/{suite_id}/sessions/{session_id}")
async def attach_scene_session(suite_id: str, session_id: str, user: AuthUser = Depends(require_user)):
    await _call(service.attach_session(suite_id, session_id, user))
    return {"ok": True}
