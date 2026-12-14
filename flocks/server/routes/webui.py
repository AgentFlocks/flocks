"""WebUI page plugin API routes."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
import weakref
import zipfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field

from flocks.server.auth import require_admin, require_user
from flocks.contracts.webui.builder import WebUIPageBuilder
from flocks.contracts.webui.api_code import api_code_digest
from flocks.contracts.webui.api_runtime import WebUIPageApiRuntime
from flocks.contracts.webui.models import (
    WebUIPageBuildMeta,
    WebUIPageDetail,
    WebUIPageListItem,
    WebUIPageManifest,
    WebUIWorkspaceListItem,
)
from flocks.contracts.webui.store import WebUIPagesStore, webui_contract_page_route
from flocks.hub import access as hub_access
from flocks.hub.catalog import scene_suite_workspace_owner_lists, scene_suite_workspace_owners
from flocks.hub.scenes import clock as scene_clock
from flocks.plugin_access import guards as plugin_access_guards
from flocks.server.routes.event import publish_event
from flocks.utils.log import Log

router = APIRouter()
log = Log.create(service="webui-pages-routes")

MAX_IMPORT_ARCHIVE_BYTES = 10_000_000
MAX_IMPORT_FILES = 500
MAX_IMPORT_FILE_BYTES = 5_000_000
MAX_IMPORT_TOTAL_BYTES = 50_000_000
_IMPORT_SOURCE_SUFFIXES = {".tsx", ".ts", ".jsx", ".js", ".css", ".json"}
_IMPORT_API_SUFFIXES = {".py", ".yaml", ".yml"}
_IMPORT_DIST_FILES = {"dist/page.js", "dist/meta.json", "dist/api-meta.json"}

_store = WebUIPagesStore()
_builder = WebUIPageBuilder(_store)
_api_runtime = WebUIPageApiRuntime(_store)


def _page_id_or_400(page_id: str) -> str:
    """Validate a page id from the URL; a malformed id is a client error, not a 500."""
    try:
        return _store.validate_page_id(page_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


class WebUIPageCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(..., description="Page identifier")
    title: str = Field(..., description="Navigation title")
    icon: str = Field("LayoutDashboard", description="Lucide icon name")
    order: int = Field(100, description="Navigation sort order")


class WebUIPageSaveRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    manifest: Optional[dict[str, Any]] = Field(None, description="Manifest fields to merge")
    sourcePath: Optional[str] = Field(None, description="Relative source path to write")
    sourceContent: Optional[str] = Field(None, description="Source file content")


class WebUIPageSaveResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, by_alias=True)

    manifest: WebUIPageManifest
    build: WebUIPageBuildMeta


async def _read_limited_upload(file: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_IMPORT_ARCHIVE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="archive is too large",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _normalize_archive_member_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid archive path")
    parts = [part for part in normalized.split("/") if part]
    if any(part.startswith(".") for part in parts):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="hidden archive paths are not allowed")
    return "/".join(parts)


def _validate_import_relative_path(relative_path: str) -> None:
    if not relative_path:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid archive structure")
    if relative_path == "manifest.json":
        return
    if relative_path.startswith("src/") and Path(relative_path).suffix in _IMPORT_SOURCE_SUFFIXES:
        return
    if relative_path.startswith("api/") and Path(relative_path).suffix in _IMPORT_API_SUFFIXES:
        return
    if relative_path.startswith("assets/"):
        return
    if relative_path in _IMPORT_DIST_FILES:
        return
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"unsupported archive file: {relative_path}")


def _validate_manifest_entry(entry: str) -> str:
    normalized = (entry or "").replace("\\", "/").lstrip("/")
    parts = [part for part in normalized.split("/") if part]
    if not parts or ".." in parts or any(part.startswith(".") for part in parts):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid manifest entry")
    if not normalized.startswith("src/") or Path(normalized).suffix not in _IMPORT_SOURCE_SUFFIXES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid manifest entry")
    return normalized


def _normalize_import_manifest(extracted_root: Path, page_id: str) -> None:
    manifest_path = extracted_root / "manifest.json"
    if not manifest_path.is_file():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="manifest.json is required")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = WebUIPageManifest.model_validate(raw)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"invalid manifest.json: {exc}") from exc

    entry = _validate_manifest_entry(manifest.entry)
    normalized = manifest.model_copy(
        update={
            "id": page_id,
            "route": webui_contract_page_route(page_id),
            "entry": entry,
            "updatedAt": int(time.time() * 1000),
        }
    )
    manifest_path.write_text(
        json.dumps(normalized.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


async def _hidden_for_reader() -> set[tuple[str, str]]:
    from flocks.auth.context import get_current_auth_user

    return await hub_access.hidden_plugins(get_current_auth_user())


async def _hidden_workspaces() -> set[str]:
    """Workspaces (page packages) an extension hides from the current user, compared without case."""
    return {plugin_id.casefold() for kind, plugin_id in await _hidden_for_reader() if kind == "webui"}


async def _consistent(read):
    """*read* -- pages or workspaces, and what policies hide from the reader -- as of one state of
    ownership (flocks.hub.access.consistent); still changing after a few tries, a 503."""
    try:
        return await hub_access.consistent(read)
    except hub_access.VisibilityChanging as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "hub_visibility_changing", "message": "场景目录正在更新，请稍后再试。"},
        ) from exc


async def _visible_owners() -> Optional[dict[str, str]]:
    """Workspace id → the suite the current user may see that ships it; None when the catalog cannot say."""
    async def read() -> Optional[dict[str, str]]:
        hidden_suites = {plugin_id for kind, plugin_id in await _hidden_for_reader() if kind == "component"}
        try:
            if hidden_suites:
                return await asyncio.to_thread(scene_suite_workspace_owners, hidden_suites)
            return await asyncio.to_thread(scene_suite_workspace_owners)
        except Exception as exc:
            log.warning("webui.workspaces.suite_lookup_failed", {"error": str(exc)})
            return None

    return await _consistent(read)


def _page_place(page_id: str) -> tuple[bool, Optional[str]]:
    """Whether the page is there, and the workspace it belongs to (None: a standalone page), from one
    lookup of its folder: a page gone between two lookups is not taken for a standalone one."""
    try:
        place = getattr(_store, "page_place", None)
        if place is not None:
            return place(page_id)
        workspace_id = _store.workspace_id_for_page(page_id)
        if workspace_id is not None:
            return True, workspace_id
        return bool(_store.page_exists(page_id)) and _store.workspace_id_for_page(page_id) is None, None
    except ValueError:
        return False, None


async def _unowned_scene_workspaces(workspace_ids: set[str]) -> set[str]:
    """Scene workspaces among *workspace_ids* (those no readable suite owns) that stay closed: all
    of them while some suite cannot be read -- their owner is unknown --, and at any time the ones a
    suite installed that is installed here no longer (what is left of it: its scene cannot be
    asked).  Any other one is on its own, as before."""
    from flocks.hub.catalog import leftover_suite_workspaces, unreadable_suites

    if not workspace_ids:
        return set()
    try:
        every = bool(await asyncio.to_thread(unreadable_suites))
        left = set() if every else await asyncio.to_thread(leftover_suite_workspaces) & workspace_ids
        if not every and not left:
            return set()
        scenes = {item.id for item in await asyncio.to_thread(_store.list_workspaces) if item.placement == "sceneWorkspace"}
    except Exception as exc:
        log.warning("webui.workspaces.ownership_unreadable", {"error": str(exc)})
        return set(workspace_ids)
    return {workspace_id for workspace_id in workspace_ids if workspace_id in scenes and (every or workspace_id in left)}


async def _closed_scene_workspaces(workspace_ids: set[str], owners: Optional[dict[str, str]]) -> dict[str, tuple[int, str, str]]:
    """Scene workspaces that must not serve now, with why (status, code, message).

    The same conditions as using the scene (flocks.hub.scenes.service.runtime_block):
    checked configuration, switched on, complete, no operation in progress.
    When a suite's state cannot be read its workspace stays closed.  A scene
    the current user may not use is closed to them (403).

    The suite *owners* names for this user is asked first.  When it does not
    serve the workspace, or names none while some suite is hidden from this
    user, every suite that ships the workspace is: a hidden one is named in
    none of their lists, and its workspace stays closed to them all the same;
    a workspace two suites share serves while either is ready and theirs to use.
    """
    from flocks.auth.context import get_current_auth_user
    from flocks.hub.scenes import service as scene_service

    closed: dict[str, tuple[int, str, str]] = {}
    unknown = (503, "scene_state_unknown", "场景状态暂时无法核对，请稍后再试。")
    if owners is None:
        # Without the catalog no workspace can be tied to its suite, nor its suite's state checked:
        # scene workspaces stay closed until it answers again (workbench pages are not scenes).
        try:
            scenes = {item.id for item in await asyncio.to_thread(_store.list_workspaces) if item.placement == "sceneWorkspace"}
        except Exception:
            scenes = set(workspace_ids)
        return {workspace_id: unknown for workspace_id in workspace_ids if workspace_id in scenes}
    user = get_current_auth_user()

    async def gate(suite_id: str, workspace_id: str) -> Optional[tuple[int, str, str]]:
        """Why *suite_id* does not serve the workspace to this user now; None when it does."""
        try:
            block = await scene_service.runtime_block(suite_id, workspace_id)
        except Exception as exc:
            log.warning("webui.workspaces.scene_state_unreadable", {"suiteId": suite_id, "error": str(exc)})
            return unknown
        if block is None:
            # Using a scene's workspace is using the scene (立即使用 asks the same).
            refusal = await hub_access.use_refusal("component", suite_id, user)
            if refusal:
                return 403, "scene_not_open_to_user", refusal
        return block

    pending: dict[str, Optional[tuple[int, str, str]]] = {}
    for workspace_id in workspace_ids:
        named = owners.get(workspace_id)
        block = await gate(named, workspace_id) if named else None
        if not named or block is not None:
            pending[workspace_id] = block
    if not pending:
        return closed
    shipped: dict[str, list[str]] = {}
    hidden = {plugin_id for kind, plugin_id in await _hidden_for_reader() if kind == "component"}
    if hidden or any(pending.values()):
        try:
            shipped = await asyncio.to_thread(scene_suite_workspace_owner_lists)
        except Exception as exc:
            log.warning("webui.workspaces.suite_lookup_failed", {"error": str(exc)})
            return await _closed_scene_workspaces(workspace_ids, None)
    unowned: Optional[set[str]] = None
    for workspace_id, block in pending.items():
        named = owners.get(workspace_id)
        others = [suite_id for suite_id in shipped.get(workspace_id, ()) if suite_id != named]
        if not named and not others:
            if unowned is None:
                unowned = await _unowned_scene_workspaces(
                    {other for other in pending if not owners.get(other) and not shipped.get(other)}
                )
            if workspace_id in unowned:
                closed[workspace_id] = unknown
            continue
        for suite_id in others:
            found = await gate(suite_id, workspace_id)
            if found is None:
                break
            block = block or found
        else:
            closed[workspace_id] = block
    return closed


async def _scene_closed_now(workspace_id: str) -> dict[str, tuple[int, str, str]]:
    """``_closed_scene_workspaces`` for one workspace, its owner and its suite's state read as of
    one moment (see flocks.hub.scenes.clock): read again while either changed meanwhile."""
    from flocks.hub.scenes import service as scene_service

    for attempt in range(scene_service._GATE_ATTEMPTS):
        before = scene_clock.mark()
        if not before.busy:
            closed = await _closed_scene_workspaces({workspace_id}, await _visible_owners())
            if scene_clock.mark() == before:
                return closed
        if attempt + 1 < scene_service._GATE_ATTEMPTS:
            await asyncio.sleep(0.05 * (attempt + 1))
    return {workspace_id: scene_service._STATE_CHANGING}


async def _require_page_access(page_id: str, *, existing: bool = True) -> None:
    """A registered hub access policy may refuse to serve a page: its source,
    bundle, assets, data contracts and server code (flocks.hub.access).

    A page of a workspace hidden from this user answers as if it did not
    exist; one of a scene whose configuration is not checked yet is refused.
    The page must be there when asked (*existing*; an import may bring a new
    one): one that appears after this check -- installed meanwhile -- would
    be served without its workspace having been looked at.
    """
    async def place() -> tuple[bool, Optional[str]]:
        present, workspace = await asyncio.to_thread(_page_place, page_id)
        if workspace and workspace.casefold() in await _hidden_workspaces():
            raise missing
        return present, workspace

    # One answer for a page that is not there and for one hidden from this user -- the one the
    # routes themselves give for a page they do not find.
    missing = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"page not found: {page_id}")
    present, workspace_id = await _consistent(place)
    if existing and not present:
        raise missing
    refusal = await hub_access.page_refusal(page_id, _store)
    if refusal is not None:
        raise HTTPException(status_code=refusal.status_code, detail=refusal.detail)
    if workspace_id:
        closed = await _scene_closed_now(workspace_id)
        if workspace_id in closed:
            code, reason, message = closed[workspace_id]
            raise HTTPException(status_code=code, detail={"code": reason, "message": message})


@router.get("/contracts/webui/pages", response_model=list[WebUIPageListItem])
async def list_webui_pages(enabled_only: bool = Query(False, alias="enabledOnly")):
    async def read() -> list[WebUIPageListItem]:
        pages = await asyncio.to_thread(_store.list_pages, enabled_only=enabled_only)
        hidden = await hub_access.hidden_pages(pages, _store)
        hidden_workspaces = await _hidden_workspaces()
        if hidden_workspaces:
            hidden |= {
                page.id for page in pages
                if page.workspaceId and page.workspaceId.casefold() in hidden_workspaces
            }
        return [page for page in pages if page.id not in hidden]

    return await _consistent(read)


@router.get("/contracts/webui/workspaces", response_model=list[WebUIWorkspaceListItem])
async def list_webui_workspaces(enabled_only: bool = Query(False, alias="enabledOnly")):
    # Directory scans plus the hub catalog signature: keep them off the event loop.
    async def read() -> tuple[Optional[dict[str, str]], list[WebUIWorkspaceListItem]]:
        owners = await _visible_owners()
        if owners is None:
            # The catalog cannot say which suite ships what. No suite is named (a second, unfiltered look
            # could name one this user may not see) and scene workspaces stay closed until it answers.
            listed = await asyncio.to_thread(lambda: _store.list_workspaces(enabled_only=enabled_only))
        else:
            listed = await asyncio.to_thread(
                lambda: _attach_scene_suites(_store.list_workspaces(enabled_only=enabled_only), owners)
            )
        hidden = await _hidden_workspaces()
        return owners, [workspace for workspace in listed if workspace.id.casefold() not in hidden]

    owners, workspaces = await _consistent(read)
    locked = await hub_access.locked_workspaces(workspaces)
    placements = await _scene_nav_placements(workspaces)
    closed = await _closed_scene_workspaces(
        {workspace.id for workspace in workspaces if workspace.suiteId or owners is None}, owners,
    )
    result = []
    for workspace in workspaces:
        if workspace.id in locked:
            workspace = workspace.model_copy(update={"locked": True, "lockReason": locked[workspace.id]})
        elif workspace.id in closed:
            # Opens once the scene can be used (場景管理: configuration checked, switched on, complete).
            reason = "unconfigured" if closed[workspace.id][1] == "scene_not_configured" else "unavailable"
            workspace = workspace.model_copy(update={"locked": True, "lockReason": reason})
        if workspace.suiteId:
            workspace = workspace.model_copy(update={"navPlacement": placements.get(workspace.suiteId, "top")})
        # The navigation (enabledOnly) leaves locked scenes out; the scene
        # manager lists them, locked.
        if enabled_only and workspace.locked:
            continue
        result.append(workspace)
    return result


async def _scene_nav_placements(workspaces: list[WebUIWorkspaceListItem]) -> dict[str, str]:
    """Where each suite's entry is listed; a suite with no instance keeps its tab ("top")."""
    if not any(workspace.suiteId for workspace in workspaces):
        return {}
    try:
        from flocks.hub.scenes import store as scene_store

        instances = await scene_store.list_instances()
    except Exception as exc:
        log.warning("webui.workspaces.scene_instances_unreadable", {"error": str(exc)})
        return {}
    return {suite_id: instance.navPlacement for suite_id, instance in instances.items()}


def _attach_scene_suites(
    workspaces: list[WebUIWorkspaceListItem],
    owners: Optional[dict[str, str]] = None,
) -> list[WebUIWorkspaceListItem]:
    """Tag each workspace with the scene suite that ships it and drop
    user-root scene workspaces no suite knows about.

    Scenes reach the user root (~/.flocks/plugins/contracts/webui) only through
    the suite manager, so a ``sceneWorkspace`` directory there without a suite
    in the catalog is a leftover (typically from a build of another branch)
    whose backend is not here; the navigation must not open it. Scenes checked
    into the project root are development work and stay, as do workbench pages,
    which are not scenes.
    """
    try:
        owners = owners if owners is not None else scene_suite_workspace_owners()
    except Exception as exc:
        # Without the catalog nothing can be verified; keep everything reachable.
        log.warning("webui.workspaces.suite_lookup_failed", {"error": str(exc)})
        return workspaces
    result: list[WebUIWorkspaceListItem] = []
    for workspace in workspaces:
        suite_id = owners.get(workspace.id)
        if suite_id is None and workspace.placement == "sceneWorkspace" and not workspace.native:
            # The list is fetched on every navigation refresh; say it once.
            if workspace.id not in _hidden_scene_workspaces_logged:
                _hidden_scene_workspaces_logged.add(workspace.id)
                log.info("webui.workspaces.unmanaged_scene_hidden", {"workspaceId": workspace.id})
            continue
        result.append(workspace.model_copy(update={"suiteId": suite_id}))
    return result


_hidden_scene_workspaces_logged: set[str] = set()


class WebUIWorkspaceEnabledRequest(BaseModel):
    enabled: bool = Field(..., description="Whether the workspace appears in navigation")


@router.patch("/contracts/webui/workspaces/{workspace_id}", response_model=WebUIWorkspaceListItem)
async def set_webui_workspace_enabled(
    workspace_id: str,
    req: WebUIWorkspaceEnabledRequest,
    _admin: object = Depends(require_admin),
):
    """Turn a scene workspace off or back on without uninstalling its suite."""
    # The id as the store will write it: one rule for the check and the change.
    normalized = (workspace_id or "").strip().lower()
    if normalized.casefold() in await _hidden_workspaces():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="workspace not found")
    try:
        # A workspace switch is part of what the scene gate reads (flocks.hub.scenes.clock).
        with scene_clock.changing():
            workspace = _store.set_workspace_enabled(workspace_id, req.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await publish_event("contracts.webui.pages.nav_changed", {"workspaceId": workspace_id, "enabled": req.enabled})
    return workspace


@router.post("/contracts/webui/pages", response_model=WebUIPageDetail, status_code=status.HTTP_201_CREATED)
async def create_webui_page(req: WebUIPageCreateRequest, _admin: object = Depends(require_admin)):
    try:
        detail = _store.create_page(
            page_id=req.id,
            title=req.title,
            icon=req.icon,
            order=req.order,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    # Who may open the new page follows the install policy, as for a plugin from the hub.
    await plugin_access_guards.installed("webui", detail.manifest.id)

    try:
        build = _builder.build(detail.manifest.id)
        if build.status == "ready":
            await publish_event("contracts.webui.pages.updated", {"id": detail.manifest.id, "hash": build.hash})
        elif build.status == "failed":
            await publish_event(
                "contracts.webui.pages.build_failed",
                {"id": detail.manifest.id, "error": build.error or "build failed"},
            )
    except Exception as exc:
        log.warning("webui_pages.create.build_failed", {"pageId": detail.manifest.id, "error": str(exc)})

    await publish_event("contracts.webui.pages.nav_changed", {"id": detail.manifest.id})
    return _store.get_page(detail.manifest.id)


@router.get("/contracts/webui/pages/{page_id}", response_model=WebUIPageDetail)
async def get_webui_page(page_id: str):
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    try:
        return _store.get_page(page_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/contracts/webui/pages/{page_id}", response_model=WebUIPageSaveResponse)
async def save_webui_page(page_id: str, req: WebUIPageSaveRequest, _admin: object = Depends(require_admin)):
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    nav_changed = False
    try:
        if req.manifest is not None:
            _store.save_manifest(page_id, req.manifest)
            nav_changed = True
        if req.sourcePath is not None:
            if req.sourceContent is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="sourceContent is required when sourcePath is provided",
                )
            _store.save_source_file(page_id, req.sourcePath, req.sourceContent)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    build = WebUIPageBuildMeta(status="idle")
    if req.sourcePath is not None:
        rel = req.sourcePath.replace("\\", "/").lstrip("/")
        if rel.startswith("api/"):
            try:
                routes = await _api_runtime.reload_page(page_id)
                await publish_event("contracts.webui.pages.api_changed", {"id": page_id, "routes": routes})
            except HTTPException as exc:
                await publish_event(
                    "contracts.webui.pages.api_failed",
                    {"id": page_id, "error": str(exc.detail)},
                )
                raise
            except Exception as exc:
                await publish_event(
                    "contracts.webui.pages.api_failed",
                    {"id": page_id, "error": str(exc)},
                )
                raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
        else:
            build = _builder.build(page_id)
            if build.status == "ready":
                await publish_event("contracts.webui.pages.updated", {"id": page_id, "hash": build.hash})
                nav_changed = True
            else:
                await publish_event(
                    "contracts.webui.pages.build_failed",
                    {"id": page_id, "error": build.error or "build failed"},
                )
    elif nav_changed:
        await publish_event("contracts.webui.pages.nav_changed", {"id": page_id})

    manifest = _store.get_page(page_id).manifest
    return WebUIPageSaveResponse(manifest=manifest, build=build)


@router.post("/contracts/webui/pages/{page_id}/build", response_model=WebUIPageBuildMeta)
async def build_webui_page(page_id: str, _admin: object = Depends(require_admin)):
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    try:
        build = _builder.build(page_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

    if build.status == "ready":
        await publish_event("contracts.webui.pages.updated", {"id": page_id, "hash": build.hash})
        await publish_event("contracts.webui.pages.nav_changed", {"id": page_id})
    else:
        await publish_event(
            "contracts.webui.pages.build_failed",
            {"id": page_id, "error": build.error or "build failed"},
        )
    return build


@router.get("/contracts/webui/pages/{page_id}/bundle.js")
async def get_webui_page_bundle(page_id: str, v: Optional[str] = Query(None)):
    from flocks.utils.http_file_read_guard import require_http_private_path_access
    await _require_page_access(_page_id_or_400(page_id))
    try:
        bundle_path = _store.bundle_path(page_id)
        require_http_private_path_access(bundle_path)
        if not bundle_path.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bundle not found")
        headers = {"Cache-Control": "no-cache"} if v else None
        return FileResponse(
            path=bundle_path,
            media_type="application/javascript",
            headers=headers,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/contracts/webui/pages/{page_id}/assets/{asset_path:path}")
async def get_webui_page_asset(page_id: str, asset_path: str):
    from flocks.utils.http_file_read_guard import require_http_private_path_access
    await _require_page_access(_page_id_or_400(page_id))
    try:
        path = _store.asset_path(page_id, asset_path)
        require_http_private_path_access(path)
        if not path.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="asset not found")
        return FileResponse(path=path)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/contracts/webui/pages/{page_id}/api")
async def list_webui_page_api_routes(page_id: str):
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    return await _api_runtime.list_routes(page_id)


class _ServerCodeUnreadable(Exception):
    """The page's server code could not be read: neither its version nor its absence is known."""


def _raise_walk_error(error: OSError) -> None:
    raise error


def _server_code_version(page_id: str) -> tuple[bool, Optional[str]]:
    """Whether the page exists, and the digest of its server code as it is now (None: it has none).

    A page exists as the detail route has it (its directory with a valid
    manifest), found once and read only.  Finding it reads the pages'
    directories and manifests: run this off the event loop.  Raises
    _ServerCodeUnreadable when the files cannot be read.
    """
    try:
        page_dir, manifest = _store.read_page_manifest(page_id)
        if manifest is None:
            return False, None
        api_dir = page_dir / "api"
        if not (api_dir / "routes.yaml").is_file():
            return True, None
        # The digest's file listing skips a directory it cannot list: walk what
        # it covers once first, so an unreadable one fails instead of passing
        # for empty.  Hidden directories and caches are not page code.
        for _root, dirs, _files in os.walk(api_dir, onerror=_raise_walk_error):
            dirs[:] = [name for name in dirs if not name.startswith(".") and name != "__pycache__"]
        return True, api_code_digest(api_dir)
    except (OSError, ValueError) as exc:
        log.warning("webui_pages.server_code.unreadable", {"pageId": page_id, "error": str(exc)})
        raise _ServerCodeUnreadable(str(exc)) from exc


async def _server_code_version_or_error(page_id: str) -> Optional[str]:
    try:
        found, version = await asyncio.to_thread(_server_code_version, page_id)
    except _ServerCodeUnreadable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="the page's server code could not be read",
        ) from None
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"page not found: {page_id}")
    return version


@router.get("/contracts/webui/pages/{page_id}/server-code")
async def get_webui_page_server_code_version(page_id: str):
    """Which version of the page's server code (``api/``) is in place, named by its digest.

    The digest is the one a policy over page code is asked about
    (flocks.contracts.webui.api_code), so any change to a file under ``api/``
    gives a new one.  ``codeSha256`` is null for a page without server code;
    files that cannot be read answer 503 rather than passing for "none".
    """
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    return {"pageId": page_id, "codeSha256": await _server_code_version_or_error(page_id)}


#: What a user met on a page without server code, so that code added later counts as a change.
_NO_SERVER_CODE = "none"
_server_code_seen_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


async def _record_server_code_seen(user_id: str, page_id: str, version: Optional[str]) -> bool:
    """Remember that this user met this version of the page's server code.

    True when it is news to them: server code (not its absence) in a version
    they have not met, on a page they had opened before; the first visit only
    learns the version.  Every version met is kept under a key of its own, so a
    rollback to one, however long ago, is not news again.  Decided under a lock
    and only once the records are written (one transaction), so two tabs of
    this process opening at once are told once, and nothing is told that is not
    remembered.
    """
    from flocks.storage.storage import Storage

    page_key = f"webui_pages/server_code_seen/{user_id}/{page_id}"
    version_key = f"{page_key}/{version or _NO_SERVER_CODE}"
    lock = _server_code_seen_locks.get(page_key)
    if lock is None:
        lock = asyncio.Lock()
        _server_code_seen_locks[page_key] = lock
    async with lock:
        if await Storage.get(version_key) is not None:
            return False
        first_visit = await Storage.get(page_key) is None
        now = int(time.time() * 1000)
        entries = [(version_key, {"metAt": now}, "json")]
        if first_visit:
            entries.append((page_key, {"firstVisitAt": now}, "json"))
        await Storage.set_many(entries)
    return not first_visit and version is not None


@router.post("/contracts/webui/pages/{page_id}/server-code/seen")
async def mark_webui_page_server_code_seen(page_id: str, request: Request):
    """The caller opened the page: remember the version of its server code for them,
    and say whether it changed since they last saw it (once per user, page and version)."""
    user = require_user(request)
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    version = await _server_code_version_or_error(page_id)
    updated = await _record_server_code_seen(str(user.id), page_id, version)
    return {"pageId": page_id, "codeSha256": version, "updated": updated}


@router.post("/contracts/webui/pages/{page_id}/api/reload")
async def reload_webui_page_api(page_id: str, _admin: object = Depends(require_admin)):
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    routes = await _api_runtime.reload_page(page_id)
    await publish_event("contracts.webui.pages.api_changed", {"id": page_id, "routes": routes})
    return {"routes": routes}


@router.api_route(
    "/contracts/webui/pages/{page_id}/api/{api_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
)
async def dispatch_webui_page_api(page_id: str, api_path: str, request: Request):
    user = require_user(request)
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    return await _api_runtime.dispatch(page_id, api_path, request, user)


@router.get("/contracts/webui/pages/{page_id}/export")
async def export_webui_page(page_id: str, _admin: object = Depends(require_admin)):
    from flocks.utils.http_file_read_guard import http_private_path_is_blocked, require_http_private_path_access
    page_id = _page_id_or_400(page_id)
    await _require_page_access(page_id)
    page_path = _store.page_dir(page_id)
    require_http_private_path_access(page_path)
    if not page_path.is_dir():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"page not found: {page_id}")

    fd, archive_path = tempfile.mkstemp(prefix=f"webui-page-{page_id}-", suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_path in page_path.rglob("*"):
                if not file_path.is_file():
                    continue
                if http_private_path_is_blocked(file_path):
                    continue
                rel_parts = file_path.relative_to(page_path).parts
                # Bytecode caches are produced when the page API is loaded and
                # are not importable page content; shipping them would make the
                # archive fail the import allow-list on the way back in.
                if "__pycache__" in rel_parts or file_path.suffix == ".pyc" or any(part.startswith(".") for part in rel_parts):
                    continue
                arc_name = "/".join(rel_parts)
                zf.write(file_path, arcname=f"{page_id}/{arc_name}")
    except Exception:
        if os.path.exists(archive_path):
            os.unlink(archive_path)
        raise
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=f"{page_id}.zip",
        background=BackgroundTask(lambda: os.path.exists(archive_path) and os.unlink(archive_path)),
    )


@router.post("/contracts/webui/pages/import")
async def import_webui_page(
    file: UploadFile = File(...),
    overwrite: bool = Query(False),
    _admin: object = Depends(require_admin),
):
    data = await _read_limited_upload(file)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty archive")
    try:
        with tempfile.TemporaryDirectory(prefix="webui-import-") as tmpdir:
            temp_root = Path(tmpdir) / "extract"
            temp_root.mkdir(parents=True, exist_ok=True)
            archive_path = Path(tmpdir) / "archive.zip"
            archive_path.write_bytes(data)
            with zipfile.ZipFile(archive_path) as zf:
                members = [member for member in zf.infolist() if not member.is_dir()]
                if not members:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="archive has no files")
                if len(members) > MAX_IMPORT_FILES:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="archive has too many files")
                names = [_normalize_archive_member_name(member.filename) for member in members]
                root_parts = {name.split("/", 1)[0] for name in names}
                if len(root_parts) != 1:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="archive must contain a single page root directory")
                page_id = _page_id_or_400(next(iter(root_parts)))
                extracted_root = temp_root / page_id
                total_uncompressed = 0
                for member, member_name in zip(members, names):
                    if "/" not in member_name:
                        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid archive structure")
                    rel_part = member_name.split("/", 1)[1]
                    _validate_import_relative_path(rel_part)
                    if member.file_size > MAX_IMPORT_FILE_BYTES:
                        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="archive file is too large")
                    total_uncompressed += member.file_size
                    if total_uncompressed > MAX_IMPORT_TOTAL_BYTES:
                        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="archive contents are too large")
                    target = (extracted_root / rel_part).resolve()
                    try:
                        target.relative_to(extracted_root.resolve())
                    except ValueError:
                        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid archive path")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(member))
            _normalize_import_manifest(extracted_root, page_id)
            replacing = _store.page_exists(page_id)
            if replacing and not overwrite:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"page already exists: {page_id}")
            # A page imported again under an id a policy guards is replaced
            # only where that page could be served (a new one may not be there yet).
            await _require_page_access(page_id, existing=False)
            # Overwritten only where it is a standalone page (here or in the project, which gets a copy
            # here): a scene workspace's page, or a workspace folder of that name, would be shadowed or
            # removed by a standalone copy.
            existing = _store.page_dir(page_id) if replacing else None
            if existing is not None and (
                _store.workspace_id_for_path(existing) is not None
                or not (existing / "manifest.json").is_file()
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"page {page_id} belongs to a workspace and cannot be replaced by an import",
                )
            target = _store.root_page_dir(page_id)
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str((temp_root / page_id).resolve()), str(target))
        if not replacing:
            # A page imported anew: who may open it follows the install policy, as for a plugin
            # from the hub.  One imported over keeps its rule.
            await plugin_access_guards.installed("webui", page_id)
        hub_access.contents_changed()
        try:
            build = _builder.build(page_id)
            if build.status == "ready":
                await publish_event("contracts.webui.pages.updated", {"id": page_id, "hash": build.hash})
            else:
                await publish_event(
                    "contracts.webui.pages.build_failed",
                    {"id": page_id, "error": build.error or "build failed"},
                )
        except Exception as exc:
            log.warning("webui_pages.import.build_failed", {"pageId": page_id, "error": str(exc)})
            await publish_event("contracts.webui.pages.build_failed", {"id": page_id, "error": str(exc)})
        if _store.routes_path(page_id).is_file():
            try:
                routes = await _api_runtime.reload_page(page_id)
                await publish_event("contracts.webui.pages.api_changed", {"id": page_id, "routes": routes})
            except Exception as exc:
                log.warning("webui_pages.import.api_reload_failed", {"pageId": page_id, "error": str(exc)})
                await publish_event("contracts.webui.pages.api_failed", {"id": page_id, "error": str(exc)})
        await publish_event("contracts.webui.pages.nav_changed", {"id": page_id})
        return _store.get_page(page_id)
    except HTTPException:
        raise
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid zip archive") from exc


@router.get("/user-defined-pages", response_model=list[WebUIPageListItem])
async def list_legacy_user_defined_pages(enabled_only: bool = Query(False, alias="enabledOnly")):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await list_webui_pages(enabled_only=enabled_only)


@router.post("/user-defined-pages", response_model=WebUIPageDetail, status_code=status.HTTP_201_CREATED)
async def create_legacy_user_defined_page(req: WebUIPageCreateRequest, _admin: object = Depends(require_admin)):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await create_webui_page(req, _admin)


@router.get("/user-defined-pages/{page_id}", response_model=WebUIPageDetail)
async def get_legacy_user_defined_page(page_id: str):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await get_webui_page(page_id)


@router.put("/user-defined-pages/{page_id}", response_model=WebUIPageSaveResponse)
async def save_legacy_user_defined_page(
    page_id: str,
    req: WebUIPageSaveRequest,
    _admin: object = Depends(require_admin),
):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await save_webui_page(page_id, req, _admin)


@router.post("/user-defined-pages/{page_id}/build", response_model=WebUIPageBuildMeta)
async def build_legacy_user_defined_page(page_id: str, _admin: object = Depends(require_admin)):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await build_webui_page(page_id, _admin)


@router.get("/user-defined-pages/{page_id}/bundle.js")
async def get_legacy_user_defined_page_bundle(page_id: str, v: Optional[str] = Query(None)):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await get_webui_page_bundle(page_id, v)


@router.get("/user-defined-pages/{page_id}/assets/{asset_path:path}")
async def get_legacy_user_defined_page_asset(page_id: str, asset_path: str):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await get_webui_page_asset(page_id, asset_path)


@router.get("/user-defined-pages/{page_id}/api")
async def list_legacy_user_defined_page_api_routes(page_id: str):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await list_webui_page_api_routes(page_id)


@router.post("/user-defined-pages/{page_id}/api/reload")
async def reload_legacy_user_defined_page_api(page_id: str, _admin: object = Depends(require_admin)):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await reload_webui_page_api(page_id, _admin)


@router.api_route(
    "/user-defined-pages/{page_id}/api/{api_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
)
async def dispatch_legacy_user_defined_page_api(page_id: str, api_path: str, request: Request):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await dispatch_webui_page_api(page_id, api_path, request)


@router.get("/user-defined-pages/{page_id}/export")
async def export_legacy_user_defined_page(page_id: str, _admin: object = Depends(require_admin)):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await export_webui_page(page_id, _admin)


@router.post("/user-defined-pages/import")
async def import_legacy_user_defined_page(
    file: UploadFile = File(...),
    overwrite: bool = Query(False),
    _admin: object = Depends(require_admin),
):
    """Compatibility alias for pre-contract WebUI page clients."""
    return await import_webui_page(file, overwrite, _admin)


def reset_route_dependencies(
    *,
    store: Optional[WebUIPagesStore] = None,
    builder: Optional[WebUIPageBuilder] = None,
    api_runtime: Optional[WebUIPageApiRuntime] = None,
) -> None:
    """Test helper to inject isolated store/builder instances."""
    global _store, _builder, _api_runtime
    _store = store or WebUIPagesStore()
    _builder = builder or WebUIPageBuilder(_store)
    _api_runtime = api_runtime or WebUIPageApiRuntime(_store)
