"""
Plugin page groups: the names and order of the groups a page sorts its items into.

``flocks.plugin.groups`` keeps them.  Reading needs a signed-in user; changing
needs whoever may set the group of that page's items (``SCOPES``).  Each change
carries ``layout``, the groups the page's items show in its order, so groups that
only its items named so far are kept from then on too.
"""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from flocks.auth.context import AuthUser
from flocks.plugin import groups as plugin_groups
from flocks.plugin.groups import normalize_group_name, normalize_layout
from flocks.server.auth import require_user

router = APIRouter()


class GroupList(BaseModel):
    scope: str
    groups: List[str] = Field(description="The page's groups, in the order it shows them")
    stored: bool = Field(description="Whether the page's list was ever changed (else it holds no names)")
    editable: bool = Field(description="Whether the signed-in user may change it")


class LayoutRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    layout: List[str] = Field(
        default_factory=list,
        max_length=plugin_groups.MAX_GROUPS,
        description="The groups the page's items show, in its order (not names it has only from the list)",
    )


class CreateRequest(LayoutRequest):
    name: str


class RenameRequest(LayoutRequest):
    from_: str = Field(alias="from")
    to: str


class DeleteRequest(LayoutRequest):
    name: str


class OrderRequest(LayoutRequest):
    groups: List[str] = Field(max_length=plugin_groups.MAX_GROUPS)


def _refuse(exc: plugin_groups.GroupListError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message})


def _scope(scope: str) -> str:
    try:
        return plugin_groups.check_scope(scope)
    except plugin_groups.GroupListError as exc:
        raise _refuse(exc) from exc


def _editor(scope: str, request: Request) -> tuple[str, AuthUser]:
    scope = _scope(scope)
    user = require_user(request)
    if not plugin_groups.can_change(scope, user.role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员可执行该操作")
    return scope, user


async def _answer(scope: str, user: AuthUser) -> GroupList:
    groups, stored = await plugin_groups.get_groups(scope)
    return GroupList(scope=scope, groups=groups, stored=stored, editable=plugin_groups.can_change(scope, user.role))


@router.get("/{scope}", response_model=GroupList, summary="A plugin page's groups")
async def get_plugin_groups(scope: str, request: Request) -> GroupList:
    return await _answer(_scope(scope), require_user(request))


@router.post("/{scope}/groups", response_model=GroupList, summary="Add a group (it may stay empty)")
async def create_plugin_group(scope: str, body: CreateRequest, request: Request) -> GroupList:
    scope, user = _editor(scope, request)
    try:
        await plugin_groups.create(scope, normalize_group_name(body.name), normalize_layout(body.layout))
    except plugin_groups.GroupListError as exc:
        raise _refuse(exc) from exc
    return await _answer(scope, user)


@router.post("/{scope}/rename", response_model=GroupList, summary="Rename a group in the list")
async def rename_plugin_group(scope: str, body: RenameRequest, request: Request) -> GroupList:
    scope, user = _editor(scope, request)
    try:
        await plugin_groups.rename(
            scope, normalize_group_name(body.from_), normalize_group_name(body.to), normalize_layout(body.layout),
        )
    except plugin_groups.GroupListError as exc:
        raise _refuse(exc) from exc
    return await _answer(scope, user)


@router.post("/{scope}/delete", response_model=GroupList, summary="Drop a group from the list")
async def delete_plugin_group(scope: str, body: DeleteRequest, request: Request) -> GroupList:
    scope, user = _editor(scope, request)
    try:
        await plugin_groups.delete(scope, normalize_group_name(body.name), normalize_layout(body.layout))
    except plugin_groups.GroupListError as exc:
        raise _refuse(exc) from exc
    return await _answer(scope, user)


@router.put("/{scope}/order", response_model=GroupList, summary="Put the groups in order")
async def order_plugin_groups(scope: str, body: OrderRequest, request: Request) -> GroupList:
    scope, user = _editor(scope, request)
    try:
        await plugin_groups.reorder(scope, normalize_layout(body.groups), normalize_layout(body.layout))
    except plugin_groups.GroupListError as exc:
        raise _refuse(exc) from exc
    return await _answer(scope, user)


@router.post("/{scope}/keep", response_model=GroupList, summary="Keep the groups the page shows")
async def keep_plugin_groups(scope: str, body: LayoutRequest, request: Request) -> GroupList:
    scope, user = _editor(scope, request)
    try:
        await plugin_groups.keep(scope, normalize_layout(body.layout))
    except plugin_groups.GroupListError as exc:
        raise _refuse(exc) from exc
    return await _answer(scope, user)
