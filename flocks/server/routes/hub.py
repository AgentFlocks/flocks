"""Flocks Hub routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from flocks.hub.catalog import (
    category_counts,
    clear_catalog_caches,
    filter_catalog_entries,
    legacy_removed_plugin_message,
    list_catalog,
    load_manifest,
    load_taxonomy,
)
from flocks.hub.files import file_tree, read_file_content
from flocks.hub import access as hub_access
from flocks.hub.installer import install_plugin, preview_plan, uninstall_plugin, update_plugin
from flocks.hub.update_protection import UpdateConfirmationRequired, public_plan
from flocks.hub.models import (
    HubCatalogEntry,
    HubFileContent,
    HubFileNode,
    HubInstallProgressEvent,
    HubPluginManifest,
    InstalledPluginRecord,
    PluginType,
)
from flocks.auth.context import AuthUser
from flocks.hub.scenes import meta as scene_meta
from flocks.hub.scenes import service as scene_service
from flocks.hub.scenes.service import SceneSuiteEntry
from flocks.plugin_access import guards as plugin_access_guards
from flocks.plugin_access import hub_catalog as plugin_access_catalog
from flocks.plugin_access.users import current as current_principal
from flocks.server.auth import require_admin, require_user
from flocks.utils.log import Log


router = APIRouter()
log = Log.create(service="hub-routes")


class HubInstallRequest(BaseModel):
    scope: str = Field(default="global", description="'global' only")
    #: Who may use the plugin once installed (plugin rules): everyone, every
    #: member (the 普通成员 role), the groups below, or nobody yet; left out,
    #: the install policy decides.
    access: Optional[Literal["all", "role_member", "groups", "none"]] = None
    groups: list[str] = Field(default_factory=list, max_length=200)


class HubUpdateRequest(HubInstallRequest):
    confirmationToken: str | None = None
    confirmChanges: bool = False


class HubCatalogFacets(BaseModel):
    type: dict[str, int] = Field(default_factory=dict)
    category: dict[str, int] = Field(default_factory=dict)
    tags: dict[str, int] = Field(default_factory=dict)
    useCases: dict[str, int] = Field(default_factory=dict)
    state: dict[str, int] = Field(default_factory=dict)
    trust: dict[str, int] = Field(default_factory=dict)
    riskLevel: dict[str, int] = Field(default_factory=dict)
    #: The plugin rules' levels (view / use / edit …), only when the rules are on.
    access: dict[str, int] = Field(default_factory=dict)
    #: Admins: how many plugins name each subject (all, role:…, group:…, none), the 授权对象 row.
    subjects: dict[str, int] = Field(default_factory=dict)
    #: The plugin rules' ownership (official / personal), the 归属 row.
    ownership: dict[str, int] = Field(default_factory=dict)


class HubCatalogPageResponse(BaseModel):
    items: list[HubCatalogEntry] = Field(default_factory=list)
    total: int = Field(0)
    offset: int = Field(0)
    limit: int = Field(25)
    facets: HubCatalogFacets = Field(default_factory=HubCatalogFacets)


def _split_csv(value: Optional[str | list[str]]) -> Optional[list[str]]:
    if value is None:
        return None
    if isinstance(value, list):
        parts = value
    else:
        parts = value.split(",")
    result = [part.strip() for part in parts if part and part.strip()]
    return result or None


def _guard_legacy_removed_plugin(plugin_type: PluginType, plugin_id: str) -> None:
    detail = legacy_removed_plugin_message(plugin_type, plugin_id)
    if detail:
        raise HTTPException(status_code=410, detail=detail)


def _clear_hub_runtime_caches() -> None:
    hub_access.contents_changed()
    clear_catalog_caches()
    try:
        from flocks.tool.device.plugin_index import clear_device_template_cache

        clear_device_template_cache()
    except Exception:
        pass


def _count_hub_catalog_facet(
    items: list[HubCatalogEntry],
    attribute: str,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        values = getattr(item, attribute)
        if isinstance(values, str):
            values = [values]
        for value in values:
            counts[value] = counts.get(value, 0) + 1
    return counts


def _build_hub_catalog_facets_for_filters(
    all_entries: list[HubCatalogEntry],
    filters: dict[str, object],
) -> HubCatalogFacets:
    """Build each facet with every active filter except that facet itself."""
    dimensions = {
        "type": ("plugin_type", "type"),
        "category": ("category", "category"),
        "tags": ("tags", "tags"),
        "useCases": ("use_cases", "useCases"),
        "state": ("state", "state"),
        "trust": ("trust", "trust"),
        "riskLevel": ("risk", "riskLevel"),
    }
    counts: dict[str, dict[str, int]] = {}
    for response_field, (query_field, item_attribute) in dimensions.items():
        facet_filters = dict(filters)
        facet_filters[query_field] = None
        counts[response_field] = _count_hub_catalog_facet(
            filter_catalog_entries(all_entries, **facet_filters),
            item_attribute,
        )
    return HubCatalogFacets(**counts)


def _prioritize_installed_catalog_entries(
    entries: list[HubCatalogEntry],
) -> list[HubCatalogEntry]:
    """Put plugins that need local attention at the beginning of the catalog."""
    priority = {"partial": 0, "updateAvailable": 0, "installed": 1}
    return sorted(entries, key=lambda entry: priority.get(entry.state, 2))


def _current_user():
    from flocks.auth.context import get_current_auth_user

    return get_current_auth_user()


async def _hidden_for_current_user() -> set[tuple[str, str]]:
    return await hub_access.hidden_plugins(_current_user())


async def _assert_visible(plugin_type: PluginType, plugin_id: str) -> None:
    """A plugin a policy hides from this user answers as if it did not exist.

    Compared without case: on a case-insensitive file system another spelling
    of the id reads the same plugin's files.  A route that answers with what
    it read asks this after reading (see ``_visible_read``): what a policy
    hides is owned before it is listed and until it is gone, so a check made
    after the read covers everything the read could have seen.
    """
    wanted = plugin_id.casefold()
    if any(kind == plugin_type and hidden_id.casefold() == wanted for kind, hidden_id in await _hidden_for_current_user()):
        raise HTTPException(status_code=404, detail=scene_service.NOT_ACCESSIBLE)


async def _assert_manageable(plugin_type: PluginType, plugin_id: str) -> None:
    """Seeing a plugin is not managing it: an admin may look at a colleague's plugin whose share
    waits for a decision, not install, update or remove it (flocks.hub.access.manage_refusal)."""
    refusal = await hub_access.manage_refusal(plugin_type, plugin_id, _current_user())
    if refusal:
        raise HTTPException(status_code=403, detail=refusal)


async def _consistent(read):
    """*read* -- hub content, and what policies hide from this user -- as of one state of
    ownership (flocks.hub.access.consistent); still changing after a few tries, a 503."""
    try:
        return await hub_access.consistent(read)
    except hub_access.VisibilityChanging as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "hub_visibility_changing", "message": scene_service.VISIBILITY_CHANGING},
        ) from exc


async def _visible_read(plugin_type: PluginType, plugin_id: str, read):
    """*read* (run in a thread), answered only once the plugin is known to be visible to this user.

    The data first, who may see it after: a private plugin published between the two is owned by
    the time the second is asked; one withdrawn meanwhile (no longer owned once asked) is read
    again (see ``_consistent``).  A failure of the read is answered after the check too (it would
    say whether a hidden plugin has such a file).
    """
    async def attempt():
        try:
            result, failure = await asyncio.to_thread(read), None
        except Exception as exc:
            result, failure = None, exc
        await _assert_visible(plugin_type, plugin_id)
        return result, failure

    result, failure = await _consistent(attempt)
    if failure is not None:
        raise failure
    return result


def _load_scene_suites() -> list[SceneSuiteEntry]:
    """The suites with their catalog and workspace state only (no instance, no policy view)."""
    return [entry for entry, _manifest in scene_service._base_entries()]


@router.get("/hub/catalog", response_model=Union[list[HubCatalogEntry], HubCatalogPageResponse])
async def hub_catalog(
    type: Optional[PluginType] = Query(default=None),  # noqa: A002 - API field name
    category: Optional[str] = None,
    tags: Optional[str] = None,
    useCases: Optional[str] = None,
    state: Optional[str] = None,
    trust: Optional[str] = None,
    risk: Optional[str] = None,
    q: Optional[str] = None,
    prioritizeInstalled: bool = Query(default=False),  # noqa: N803 - API field name
    offset: int = Query(0, ge=0),
    limit: Optional[int] = Query(default=None, ge=1, le=200),
    access: Optional[str] = Query(default=None, description="Levels, comma separated: view,use,edit"),
    ownership: Optional[str] = Query(default=None, description="official or personal"),
    subject: Optional[str] = Query(default=None, description="Admins: all, role:<admin|member>, group:<id> or none"),
    sort: Optional[Literal["state", "level"]] = None,
    order: Optional[Literal["asc", "desc"]] = None,
    includeLocal: bool = Query(default=False),  # noqa: N803 - API field name
):
    principal = current_principal()
    access_filters = {
        "levels": _split_csv(access),
        "ownership": _split_csv(ownership),
        "subject": subject,
    }

    async def with_access(
        entries: list[HubCatalogEntry],
        level_counts: Optional[dict[str, int]] = None,
        subject_counts: Optional[dict[str, int]] = None,
        ownership_counts: Optional[dict[str, int]] = None,
    ) -> list[HubCatalogEntry]:
        entries = await plugin_access_catalog.annotate(
            entries, principal, **access_filters,
            level_counts=level_counts, subject_counts=subject_counts, ownership_counts=ownership_counts,
        )
        return plugin_access_catalog.sort_entries(entries, sort, order)

    async def local(listed: list[HubCatalogEntry]) -> list[HubCatalogEntry]:
        if not includeLocal:
            return []
        return await plugin_access_catalog.local_entries(principal, listed)

    filters: dict[str, object] = {
        "plugin_type": type,
        "category": _split_csv(category),
        "tags": _split_csv(tags),
        "use_cases": _split_csv(useCases),
        "state": _split_csv(state),
        "trust": _split_csv(trust),
        "risk": _split_csv(risk),
        "q": q,
    }
    # The catalog first, who may see what after (see _assert_visible), as of one state of ownership.
    if limit is None and offset == 0:
        async def read_filtered():
            listed = await asyncio.to_thread(list_catalog, **filters)
            hidden = await _hidden_for_current_user()
            return [entry for entry in listed if (entry.type, entry.id) not in hidden]

        entries = await _consistent(read_filtered)
        if includeLocal:
            entries += filter_catalog_entries(await local(await asyncio.to_thread(list_catalog)), **filters)
        if prioritizeInstalled:
            entries = _prioritize_installed_catalog_entries(entries)
        return await with_access(entries)

    async def read_all():
        return await asyncio.to_thread(list_catalog), await _hidden_for_current_user()

    catalog, hidden = await _consistent(read_all)
    catalog = list(catalog) + await local(catalog)

    def load_page() -> tuple[list[HubCatalogEntry], HubCatalogFacets]:
        all_entries = [entry for entry in catalog if (entry.type, entry.id) not in hidden]
        entries = filter_catalog_entries(all_entries, **filters)
        if prioritizeInstalled:
            entries = _prioritize_installed_catalog_entries(entries)
        facets = _build_hub_catalog_facets_for_filters(all_entries, filters)
        return entries, facets

    entries, facets = await asyncio.to_thread(load_page)
    entries = await with_access(entries, facets.access, facets.subjects, facets.ownership)

    page_limit = limit or 25
    total = len(entries)
    return HubCatalogPageResponse(
        items=entries[offset:offset + page_limit],
        total=total,
        offset=offset,
        limit=page_limit,
        facets=facets,
    )


@router.get("/hub/categories")
async def hub_categories(include_counts: bool = Query(True)):
    if not include_counts:
        return load_taxonomy().model_dump(mode="json")
    async def read():
        return await asyncio.to_thread(list_catalog), await _hidden_for_current_user()

    entries, hidden = await _consistent(read)
    return await asyncio.to_thread(category_counts, hidden, entries)


@router.get("/hub/plugins/{plugin_type}/{plugin_id}", response_model=HubPluginManifest)
async def hub_plugin(plugin_type: PluginType, plugin_id: str):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    try:
        return await _visible_read(plugin_type, plugin_id, lambda: load_manifest(plugin_type, plugin_id))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/hub/plugins/{plugin_type}/{plugin_id}/files", response_model=HubFileNode)
async def hub_plugin_files(plugin_type: PluginType, plugin_id: str):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    try:
        return await _visible_read(plugin_type, plugin_id, lambda: file_tree(plugin_type, plugin_id))
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/hub/plugins/{plugin_type}/{plugin_id}/files/content", response_model=HubFileContent)
async def hub_plugin_file_content(plugin_type: PluginType, plugin_id: str, path: str):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    try:
        return await _visible_read(plugin_type, plugin_id, lambda: read_file_content(plugin_type, plugin_id, path))
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _suite_workspace_id(plugin_id: str) -> Optional[str]:
    try:
        manifest = load_manifest("component", plugin_id)
    except Exception:
        return None
    for component in getattr(manifest, "components", []) or []:
        if getattr(component, "type", None) == "webui":
            return getattr(component, "id", None)
    return None


@router.get("/hub/scene-suites", response_model=list[SceneSuiteEntry])
async def hub_scene_suites(user: AuthUser = Depends(require_user)):
    """Scene suites with the install state of the Hub catalog, their instance and what policies say,
    and which of them the user pinned to the top navigation."""
    try:
        return await scene_service.with_pins(await scene_service.list_suites(user), user)
    except scene_service.SceneError as exc:
        raise _scene_http(exc) from exc


async def _publish_scene_suites_changed(plugin_type: PluginType, plugin_id: str, action: str) -> None:
    # What a hub access policy decided about this content may have changed with this action.
    hub_access.contents_changed()
    try:
        suite_ids = [plugin_id] if plugin_type == "component" else []
        if plugin_type != "component":
            # Updating a child also changes its suite's update/completeness
            # state. Refresh the acting user's other open scene views
            # without a manual reload.
            entries = await asyncio.to_thread(list_catalog, plugin_type="component")
            for entry in entries:
                refs = load_manifest("component", entry.id).components
                if any((ref.type, ref.id) == (plugin_type, plugin_id) for ref in refs):
                    suite_ids.append(entry.id)
        for suite_id in suite_ids:
            await scene_service.publish_changed(suite_id, action)
    except Exception as exc:
        # Notification failures must not hide the installer result or prevent
        # streaming responses from closing after a failed installation.
        log.warning("hub.scene_suites.notify_failed", {"id": plugin_id, "action": action, "error": str(exc)})


def _guard_guided_install(plugin_type: PluginType, plugin_id: str) -> None:
    """Plugins installed through a Rex conversation have no file-copy install, update or uninstall."""

    try:
        manifest = load_manifest(plugin_type, plugin_id)
    except Exception:
        return
    if getattr(manifest, "guidedInstall", None) is None:
        return
    raise HTTPException(
        status_code=409,
        detail={
            "code": "hub_guided_install",
            "message": "该插件通过 Rex 会话安装：在插件广场点击安装后，由 Rex 在新会话中完成安装与验证。",
        },
    )


async def _assert_install_allowed(plugin_type: PluginType, plugin_id: str) -> None:
    """A registered hub access policy may refuse an install or update (flocks.hub.access)."""
    refusal = await hub_access.install_refusal(plugin_type, plugin_id)
    if refusal:
        raise HTTPException(status_code=403, detail=refusal)


class _SceneBefore(BaseModel):
    installed: bool = False
    version: Optional[str] = None
    latest: Optional[str] = None
    hadInstance: bool = False
    comingSoon: bool = False


async def _scene_before(plugin_type: PluginType, plugin_id: str) -> Optional[_SceneBefore]:
    """For a scene suite: whether it was installed, at which version, with an instance."""
    if plugin_type != "component":
        return None
    from flocks.hub import local
    from flocks.hub.scenes import store as scene_store

    # From the install record and the manifest only: listing the catalog here
    # would refresh its discovery caches between an update's preview and the
    # update, and change the plan the confirmation was given for.
    record = local.get_record("component", plugin_id)
    installed = record is not None or await asyncio.to_thread(local.infer_local_install, "component", plugin_id) is not None
    try:
        manifest = load_manifest("component", plugin_id)
    except Exception:
        manifest = None
    return _SceneBefore(
        installed=installed,
        version=record.version if record else None,
        latest=manifest.version if manifest else None,
        hadInstance=await scene_store.get_instance(plugin_id) is not None,
        comingSoon=bool(manifest) and scene_meta.scene_meta(manifest).availability == "comingSoon",
    )


def _scene_http(exc: scene_service.SceneError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


def _changes_version(before: _SceneBefore, kind: str) -> bool:
    """Whether the operation puts another version in place of the installed one.

    An install over a copy with no install record replaces a version nobody
    can tell: it counts as a change, like an update.
    """
    if not before.installed or kind == "uninstall":
        return False
    if kind == "update":
        return True
    return before.version is None or bool(before.latest and before.version != before.latest)


async def _guard_scene_operation(plugin_id: str, before: Optional[_SceneBefore], kind: str) -> None:
    """One gate for every way a suite's files change (install, repair, update).

    A scene still to be launched installs nowhere; and whatever replaces the
    installed version with another one (an update, an install while a newer
    version is offered, an install over a copy of unknown version) first
    checks that the saved configuration carries over.
    """
    if before is None:
        return
    if before.comingSoon and not before.installed:
        raise HTTPException(status_code=409, detail={"code": "scene_coming_soon", "message": scene_service.COMING_SOON})
    if _changes_version(before, kind):
        await _guard_scene_update_config(plugin_id, installed=True)


_PARTS_UNAVAILABLE = "场景引用的组件当前不可用，未安装。"


async def _refuse_hidden_parts(manifest: Any) -> None:
    """A suite installs (and plans) only parts the acting user may see.

    What a suite references is resolved by id when it installs; a part some
    policy hides from this user (another user's private scene took that id)
    is never installed, planned or named through it.  Raises SceneError.
    """
    refs = getattr(manifest, "components", None) or []
    if not refs:
        return
    hidden = {(kind, hidden_id.casefold()) for kind, hidden_id in await _hidden_for_current_user()}
    if any((ref.type, ref.id.casefold()) in hidden for ref in refs):
        # Which part is not said: its id would tell this user what someone else's private scene holds.
        raise scene_service.SceneError(409, _PARTS_UNAVAILABLE, "scene_component_unavailable")


async def _guard_scene_parts_visible(plugin_id: str) -> None:
    """``_refuse_hidden_parts`` on the catalog's manifest, as an HTTP refusal (checked again on the
    package an operation stages: see ``_SceneOperation.package_check`` and the update preview)."""
    async def check() -> None:
        try:
            manifest = await asyncio.to_thread(load_manifest, "component", plugin_id)
        except Exception:
            return
        await _refuse_hidden_parts(manifest)

    try:
        await _consistent(check)
    except scene_service.SceneError as exc:
        raise _scene_http(exc) from exc


_FAILED_UNSHOWN = "操作没有完成，原因暂时无法显示，请稍后在场景管理中查看或重试"
_OWNERSHIP_MOVED = "场景目录在操作期间发生了变化，未改动任何文件，请重试"


async def _ownership_moved(since: Any) -> bool:
    """Whether who owns what changed after *since* (a ``hub_access.generation()``; None: not asked)."""
    return since is not None and await hub_access.generation() != since


async def _redacted(plugin_type: PluginType, plugin_id: str, message: str, since: Any = None) -> str:
    """An error of a suite's operation as this user may read it: one that names a part hidden
    from them says only that a part is unavailable; when who may see what cannot be read now,
    or changed since the operation began (*since*: what it read may name what is hidden only
    now -- or was until then), nothing of it is shown."""
    if plugin_type != "component" or not message:
        return message
    try:
        hidden = {hidden_id.casefold() for _kind, hidden_id in await _hidden_for_current_user()}
        if await _ownership_moved(since):
            return _FAILED_UNSHOWN
    except Exception:
        return _FAILED_UNSHOWN
    folded = message.casefold()
    return _PARTS_UNAVAILABLE if any(hidden_id and hidden_id in folded for hidden_id in hidden) else message


async def _refuse_hidden_plan(plan: dict, since: Any = None) -> None:
    """A plan (read first) names nothing this user may not see (asked after): the plugin itself
    answers as if it did not exist, a part it would install as unavailable, unnamed.  With
    *since*, a change of who owns what after it (the plan was made in between) refuses it unnamed."""
    hidden = {(kind, hidden_id.casefold()) for kind, hidden_id in await _hidden_for_current_user()}
    if await _ownership_moved(since):
        raise scene_service.SceneError(409, _OWNERSHIP_MOVED, "hub_visibility_changing")
    if (plan.get("type"), str(plan.get("id") or "").casefold()) in hidden:
        raise scene_service.SceneError(404, scene_service.NOT_ACCESSIBLE, "scene_not_accessible")
    if any((item.get("type"), str(item.get("id") or "").casefold()) in hidden for item in plan.get("items") or []):
        raise scene_service.SceneError(409, _PARTS_UNAVAILABLE, "scene_component_unavailable")


_INTERRUPTED = "服务停止，操作被中断：请检查场景状态后重试"


def _commit_failed(kind: str, exc: Exception) -> str:
    action = {"install": "安装", "update": "更新", "uninstall": "卸载"}.get(kind, "操作")
    return f"场景文件已{action}，但登记结果失败：{exc}"


class _SceneOperation:
    """One install, update or uninstall of a hub plugin, with what the scene manager keeps about a suite.

    For a suite the operation is claimed first (one at a time per suite), then
    its state is read and checked under the suite's lock, so a configuration
    change either finished before the check or is refused until the operation
    ends.  An update of a suite not installed yet (an install that needed a
    protected-change confirmation) is committed as its install.  A first
    install writes the suite's instance before any file moves.
    """

    def __init__(self, plugin_type: PluginType, plugin_id: str, kind: str):
        self.plugin_type = plugin_type
        self.plugin_id = plugin_id
        self.kind = kind
        self.commit_kind = kind
        self.scene = plugin_type == "component"
        self.operation_id: Optional[str] = None
        self.begun = False
        self.before: Optional[_SceneBefore] = None
        self.record = None
        # (version, declaration) of the staged package package_check read: what commit keeps.
        self.staged_snapshot = None
        # The same version staged again declares something else than the copy in place (found
        # before any file moves): committed as an update, its configuration checked again.
        self.declaration_changed = False
        # Who owned what when the operation began (hub_access.generation): what it reads later is
        # checked against it before anything read is named (package_check, _redacted, plans).
        self.visibility: Any = None

    async def open(self, user: Any, checks=None) -> None:
        self.visibility = await hub_access.generation()
        if self.scene:
            try:
                self.operation_id = scene_service.claim_operation(self.plugin_id)
            except scene_service.SceneError as exc:
                raise _scene_http(exc) from exc
        try:
            if self.scene:
                async with scene_service.scene_lock(self.plugin_id):
                    self.before = await _scene_before(self.plugin_type, self.plugin_id)
                    if self.kind == "update" and self.before is not None and not self.before.installed:
                        self.commit_kind = "install"
                    if self.kind != "uninstall":
                        await _guard_scene_parts_visible(self.plugin_id)
                        await _guard_scene_operation(self.plugin_id, self.before, self.commit_kind)
            if checks is not None:
                await checks()
            if self.before is not None and self.commit_kind == "install" and not self.before.installed:
                await scene_service.begin_first_install(self.plugin_id, self.operation_id)
                self.begun = True
            if self.before is not None:
                self.record = await scene_service.start_record(
                    self.plugin_id, self.commit_kind, user, from_version=self.before.version,
                    to_version=None if self.commit_kind == "uninstall" else self.before.latest,
                )
        except BaseException:
            await self.files_unchanged()
            self.release()
            raise

    async def package_check(self, manifest: Any, src: Path) -> None:
        """Just before any file moves, the package staged for the operation is the one checked.

        ``open`` checked what the catalog offered; what an extension stages can
        differ from it (or the catalog moved since): the version must be the one
        checked, and a switch of versions is checked again against the staged
        package's own declaration.  Refused, nothing has changed.
        """
        # Who may see what is asked after the package was read (see _assert_visible): one published
        # meanwhile is owned by now, whichever plugin it is -- this one or a part of it.
        hidden = {(kind, hidden_id.casefold()) for kind, hidden_id in await _hidden_for_current_user()}
        if (self.plugin_type, self.plugin_id.casefold()) in hidden:
            raise scene_service.SceneError(404, scene_service.NOT_ACCESSIBLE, "scene_not_accessible")
        # Withdrawn since the operation began, a part staged while it was owned is no longer hidden
        # now: anything that changed who owns what refuses the package, before any file moves.
        if await _ownership_moved(self.visibility):
            raise scene_service.SceneError(409, _OWNERSHIP_MOVED, "hub_visibility_changing")
        if self.before is None or self.commit_kind == "uninstall":
            return
        if any((ref.type, ref.id.casefold()) in hidden for ref in getattr(manifest, "components", None) or []):
            raise scene_service.SceneError(409, _PARTS_UNAVAILABLE, "scene_component_unavailable")
        if self.before.latest and manifest.version != self.before.latest:
            raise scene_service.SceneError(
                409, f"场景包在检查之后发生了变化（{self.before.latest} → {manifest.version}），未改动任何文件，请重试",
                "scene_package_changed",
            )
        declared = await asyncio.to_thread(scene_meta.read_declaration, manifest, src)
        if declared.error and self.before.installed:
            # A copy in use is not replaced by one whose configuration cannot be read (its checked
            # state would carry over a declaration nothing can check against).
            raise scene_service.SceneError(
                409, f"场景包的配置声明无法读取（{declared.error}），未改动任何文件", "scene_declaration_invalid",
            )
        snapshot = None if declared.error else (
            (True, declared.declaration.model_dump(mode="json")) if declared.declared and declared.declaration is not None
            else (False, None)
        )
        self.staged_snapshot = (manifest.version, snapshot)
        # Whether versions change is judged by the version actually staged (the catalog may not
        # have told it when the operation opened); the same version bringing another declaration
        # is checked like a change too, before any file moves.
        changes = _changes_version(self.before.model_copy(update={"latest": manifest.version}), self.commit_kind)
        if not changes and self.before.installed and snapshot is not None:
            from flocks.hub.scenes import store as scene_store

            current = await scene_store.get_instance(self.plugin_id)
            if current is not None and current.configState in {"validated", "failed", "pending"}:
                # An instance that kept no declaration (made before they were kept, or for a copy
                # found installed) has nothing to compare with, and the copy in place cannot say
                # what its package declared (an install keeps the package's files, not its manifest,
                # and which of them held the declaration is the manifest's to tell): taken to
                # differ.  The staged declaration is checked against the saved configuration before
                # any file moves, and the configuration again once the files are in.
                changes = self.declaration_changed = (
                    current.installedDeclared is None
                    or (current.installedDeclared, current.installedDeclaration) != snapshot
                )
        if changes:
            check = await scene_service.update_check_core(self.plugin_id, installed=True, staged=(manifest, src))
            if not check.ok:
                raise scene_service.SceneError(
                    409, check.message or "当前配置与将要安装的版本不兼容",
                    "scene_update_config_required" if check.missing and not check.incompatible else "scene_update_config_incompatible",
                )

    async def commit(self) -> None:
        """What the scene manager keeps follows the files that just changed."""
        if self.before is None:
            return
        if self.commit_kind == "install":
            await scene_service.after_install(
                self.plugin_id,
                was_installed_before=self.before.installed,
                had_instance_before=self.before.hadInstance,
                previous_version=self.before.version,
                # A copy nobody knew the version of was replaced: an update, as its check was.
                replaced_unknown=self.before.installed and self.before.version is None,
                staged_snapshot=self.staged_snapshot,
                declaration_changed=self.declaration_changed,
            )
        elif self.commit_kind == "update":
            await scene_service.after_update(self.plugin_id, self.staged_snapshot)
        elif self.commit_kind == "uninstall":
            await scene_service.after_uninstall(self.plugin_id)

    async def files_unchanged(self) -> None:
        """A first install that never put its files in place leaves no instance behind (its own only)."""
        if self.begun:
            self.begun = False
            try:
                await scene_service.abandon_first_install(self.plugin_id, self.operation_id)
            except Exception as exc:
                log.warning("hub.scene_operation.abandon_failed", {"id": self.plugin_id, "error": str(exc)})

    async def finish(self, error: Optional[str], *, cancelled: bool = False) -> bool:
        """Record how it ended; False when the record could not be written."""
        if self.record is None:
            return True
        try:
            if cancelled:
                await scene_service.finish_record(self.record, "cancelled", reason=error)
            else:
                await scene_service.finish_record(
                    self.record, "success" if error is None else "failed", reason=error,
                    config_preserved=True if self.commit_kind == "update" else None,
                )
        except Exception as exc:
            log.warning("hub.scene_operation.record_failed", {"id": self.plugin_id, "error": str(exc)})
            return False
        return True

    def release(self) -> None:
        if self.operation_id is not None:
            scene_service.release_operation(self.plugin_id, self.operation_id)


async def _run_plain(op: _SceneOperation, run):
    """A non-streamed operation: its result once the scene manager recorded it."""
    error: Optional[str] = None
    cancelled = False
    try:
        try:
            result = await run()
        except UpdateConfirmationRequired as exc:
            error, cancelled = "等待确认受保护内容的变更", True
            # The plan sent back is the one made just now (it may name other parts than the checks saw).
            try:
                await _refuse_hidden_plan(exc.plan, since=op.visibility)
            except scene_service.SceneError as refused:
                raise _scene_http(refused) from refused
            raise HTTPException(status_code=409, detail={"code": "hub_update_confirmation_required", "plan": exc.plan}) from exc
        except scene_service.SceneError as exc:
            # Refused by the check of the staged package: no file changed.
            error, cancelled = exc.message, True
            raise _scene_http(exc) from exc
        except HTTPException:
            raise
        except Exception as exc:
            raw = str(exc) or type(exc).__name__
            log.error(f"hub.{op.kind}.failed", {"type": op.plugin_type, "id": op.plugin_id, "error": raw})
            # Kept from the record and the answer until it is known to name nothing hidden.
            error = _FAILED_UNSHOWN if op.plugin_type == "component" else raw
            error = await _redacted(op.plugin_type, op.plugin_id, raw, since=op.visibility)
            raise HTTPException(status_code=422, detail=error) from exc
        try:
            await op.commit()
        except Exception as exc:
            error = _commit_failed(op.commit_kind, exc)
            log.error(f"hub.{op.kind}.commit_failed", {"id": op.plugin_id, "error": str(exc)})
            raise HTTPException(status_code=500, detail={"code": "scene_commit_failed", "message": error}) from exc
        return result
    except asyncio.CancelledError:
        error, cancelled = _INTERRUPTED, True
        raise
    finally:
        recorded = False
        try:
            if error is not None:
                await op.files_unchanged()
            recorded = await op.finish(error, cancelled=cancelled)
            await _publish_scene_suites_changed(op.plugin_type, op.plugin_id, op.commit_kind)
        finally:
            # Freed whatever happens while the end is written (a cancellation included).
            op.release()
        if error is None and not recorded:
            # The files and the instance changed; only the operation record is missing: say so.
            raise HTTPException(status_code=500, detail={
                "code": "scene_result_unrecorded",
                "message": "操作已完成，但结果记录没有写入：请刷新后在场景管理中核对状态",
            })


@router.post("/hub/plugins/{plugin_type}/{plugin_id}/install", response_model=InstalledPluginRecord)
async def hub_install_plugin(
    plugin_type: PluginType,
    plugin_id: str,
    req: HubInstallRequest = HubInstallRequest(),
    admin: Any = Depends(require_admin),
):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    await _assert_visible(plugin_type, plugin_id)
    await _assert_manageable(plugin_type, plugin_id)
    _guard_guided_install(plugin_type, plugin_id)
    await _assert_install_allowed(plugin_type, plugin_id)
    op = _SceneOperation(plugin_type, plugin_id, "install")
    await op.open(admin)
    present = await asyncio.to_thread(_parts_present, plugin_type, plugin_id)
    record = await _run_plain(op, lambda: install_plugin(
        plugin_type, plugin_id, scope=req.scope, before_files=op.package_check,
    ))
    await _apply_install_access(plugin_type, plugin_id, req, keep=present)
    return record


def _parts_present(plugin_type: str, plugin_id: str) -> set[tuple[str, str]]:
    """A suite's parts this operation will not install: their rules stay as they are.

    The installer's own tests, taken before it runs: a name the deployment
    controls (it never makes a local copy) and a payload already on disk.
    """
    if plugin_type != "component":
        return set()
    from flocks.hub.installer import _is_managed_ref
    from flocks.hub.local import infer_local_install

    try:
        parts = load_manifest(plugin_type, plugin_id).components
    except Exception:
        return set()
    return {
        (str(part.type), str(part.id)) for part in parts
        if _is_managed_ref(part.type, part.id) or infer_local_install(part.type, part.id) is not None
    }


def _parts_removed(plugin_type: str, plugin_id: str, before: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """A suite's parts its uninstall took away: on disk *before* it (``_parts_present``), no
    longer after.  Another suite's, or the deployment's, stay; and a part that was not there,
    such as an agent a user made under that name on the agents page, is not the suite's."""
    if plugin_type != "component":
        return set()
    try:
        parts = {(str(part.type), str(part.id)) for part in load_manifest(plugin_type, plugin_id).components}
    except Exception:
        return set()
    return (parts & before) - _parts_present(plugin_type, plugin_id)


async def _apply_install_access(
    plugin_type: PluginType, plugin_id: str, req: HubInstallRequest, *, keep: set[tuple[str, str]] = frozenset(),
) -> None:
    """Who may use what was just installed: the install dialog's choice, else the install policy.

    A suite's parts installed with it take the same choice, so whoever may
    use the suite may use what it is made of, and follow later changes of the
    suite (flocks.plugin_access.service._follow_suite).  Parts that were there
    before (*keep*: reused, adopted or updated by the installer) keep who may
    use them.
    """
    from flocks.hub.local import load_installed_records

    try:
        manifest = load_manifest(plugin_type, plugin_id)
        risk = manifest.risk.level
        parts = [(part.type, part.id) for part in manifest.components] if plugin_type == "component" else []
    except Exception:
        risk, parts = None, []
    paths = {
        (str(record.type), str(record.id)): record.installPath
        for record in load_installed_records().values()
    }
    await plugin_access_guards.installed(
        plugin_type, plugin_id, open_to=req.access, groups=req.groups,
        install_path=paths.get((plugin_type, plugin_id)), risk=risk,
    )
    for part_type, part_id in parts:
        if (str(part_type), str(part_id)) in keep:
            continue
        await plugin_access_guards.installed(
            part_type, part_id, open_to=req.access, groups=req.groups, install_path=paths.get((part_type, part_id)),
            suite=plugin_id,
        )


def _stream_operation(op: _SceneOperation, manifest: Any, run) -> StreamingResponse:
    """Run a suite's install or update with its progress streamed, to its end.

    The operation starts here, not when the response is read: it runs to its
    end and frees the suite whether or not the browser reads the stream (its
    result is in the suite's operation records).  The installer's own closing
    event is held back: the stream closes with "complete" only once the scene
    manager has committed and recorded the result, so a client takes nothing
    else for success.
    """
    queue: asyncio.Queue[HubInstallProgressEvent | None] = asyncio.Queue()
    held: dict[str, HubInstallProgressEvent] = {}

    def closing(event: str, message: Optional[str] = None) -> HubInstallProgressEvent:
        return HubInstallProgressEvent(
            event=event, id=manifest.id, type=manifest.type, name=manifest.name,
            nameCn=manifest.nameCn, total=len(manifest.components), message=message,
        )

    async def emit(event: HubInstallProgressEvent) -> None:
        if event.event == "complete":
            held["complete"] = event
            return
        await queue.put(event)

    started = False

    async def run_operation() -> None:
        nonlocal started
        started = True
        error: Optional[str] = None
        cancelled = False
        done: Optional[HubInstallProgressEvent] = None
        try:
            try:
                await run(emit)
            except asyncio.CancelledError:
                raise
            except scene_service.SceneError as exc:
                # Refused by the check of the staged package: no file changed.
                error, cancelled = exc.message, True
            except Exception as exc:
                raw = str(exc) or type(exc).__name__
                log.error(f"hub.{op.kind}_stream.failed", {"type": op.plugin_type, "id": op.plugin_id, "error": raw})
                # Kept from the record and the stream until it is known to name nothing hidden.
                error = _FAILED_UNSHOWN if op.plugin_type == "component" else raw
                error = await _redacted(op.plugin_type, op.plugin_id, raw, since=op.visibility)
            if error is None:
                try:
                    await op.commit()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    error = _commit_failed(op.commit_kind, exc)
                    log.error(f"hub.{op.kind}_stream.commit_failed", {"id": op.plugin_id, "error": str(exc)})
            if error is None:
                done = held.get("complete") or closing("complete", "Installed" if op.commit_kind == "install" else "Updated")
        except asyncio.CancelledError:
            error, cancelled = _INTERRUPTED, True
            raise
        finally:
            recorded = False
            try:
                if error is not None:
                    await op.files_unchanged()
                recorded = await op.finish(error, cancelled=cancelled)
                await _publish_scene_suites_changed(op.plugin_type, op.plugin_id, op.commit_kind)
            finally:
                # Freed and closed whatever happens while the end is written (a cancellation included).
                op.release()
                if done is not None and not recorded:
                    done = None
                    error = "操作已完成，但结果记录没有写入：请刷新后在场景管理中核对状态"
                # Success is sent only now, with the result recorded.
                queue.put_nowait(done if done is not None else closing("error", error or "操作未完成"))
                queue.put_nowait(None)

    def never_ran(task: asyncio.Task) -> None:
        # Cancelled before it first ran, the operation's own cleanup never runs: free the suite and
        # close the stream here; the end is recorded when the loop can still take it (otherwise the
        # record reads as interrupted, see scene_service._settled).
        _BACKGROUND_OPERATIONS.discard(task)
        if started or not task.cancelled():
            return
        op.release()
        queue.put_nowait(closing("error", _INTERRUPTED))
        queue.put_nowait(None)

        async def record_end() -> None:
            await op.files_unchanged()
            await op.finish(_INTERRUPTED, cancelled=True)

        try:
            cleanup = asyncio.get_running_loop().create_task(record_end())
        except RuntimeError:
            return
        _BACKGROUND_OPERATIONS.add(cleanup)
        cleanup.add_done_callback(_BACKGROUND_OPERATIONS.discard)

    task = asyncio.create_task(run_operation())
    _BACKGROUND_OPERATIONS.add(task)
    task.add_done_callback(never_ran)

    async def generate():
        while True:
            event = await queue.get()
            if event is None:
                break
            yield f"data: {event.model_dump_json()}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/hub/plugins/{plugin_type}/{plugin_id}/install/stream")
async def hub_install_plugin_stream(
    plugin_type: PluginType,
    plugin_id: str,
    req: HubInstallRequest = HubInstallRequest(),
    admin: Any = Depends(require_admin),
):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    await _assert_visible(plugin_type, plugin_id)
    await _assert_manageable(plugin_type, plugin_id)
    _guard_guided_install(plugin_type, plugin_id)
    await _assert_install_allowed(plugin_type, plugin_id)
    if plugin_type != "component":
        raise HTTPException(status_code=400, detail="Streaming install progress is only supported for components.")
    try:
        manifest = load_manifest(plugin_type, plugin_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    op = _SceneOperation(plugin_type, plugin_id, "install")
    await op.open(admin)

    async def run(emit) -> None:
        present = await asyncio.to_thread(_parts_present, plugin_type, plugin_id)
        await install_plugin(plugin_type, plugin_id, scope=req.scope, progress=emit, before_files=op.package_check)
        await _apply_install_access(plugin_type, plugin_id, req, keep=present)

    return _stream_operation(op, manifest, run)


_BACKGROUND_OPERATIONS: set[asyncio.Task] = set()


@router.post("/hub/plugins/{plugin_type}/{plugin_id}/update/preview")
async def hub_preview_update(
    plugin_type: PluginType, plugin_id: str,
    req: HubInstallRequest = HubInstallRequest(),
    _admin: object = Depends(require_admin),
):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    await _assert_visible(plugin_type, plugin_id)
    await _assert_manageable(plugin_type, plugin_id)
    _guard_guided_install(plugin_type, plugin_id)
    await _assert_install_allowed(plugin_type, plugin_id)
    if plugin_type == "component":
        # The plan names each part it resolves: none the user may not see (checked again on the staged package).
        await _guard_scene_parts_visible(plugin_id)
    async def read():
        try:
            plan, failure = await preview_plan(plugin_type, plugin_id, req.scope), None
        except Exception as exc:
            plan, failure = None, exc
        # Asked after the plan was made (the staged package's own parts included).
        await _refuse_hidden_plan(plan or {"type": plugin_type, "id": plugin_id})
        message = await _redacted(plugin_type, plugin_id, str(failure)) if failure is not None else None
        return plan, failure, message

    try:
        plan, failure, message = await _consistent(read)
    except scene_service.SceneError as exc:
        raise _scene_http(exc) from exc
    if failure is not None:
        raise HTTPException(status_code=422, detail=message) from failure
    return public_plan(plan)


@router.post("/hub/plugins/{plugin_type}/{plugin_id}/update", response_model=InstalledPluginRecord)
async def hub_update_plugin(
    plugin_type: PluginType,
    plugin_id: str,
    req: HubUpdateRequest = HubUpdateRequest(),
    admin: Any = Depends(require_admin),
):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    await _assert_visible(plugin_type, plugin_id)
    await _assert_manageable(plugin_type, plugin_id)
    _guard_guided_install(plugin_type, plugin_id)
    await _assert_install_allowed(plugin_type, plugin_id)
    op = _SceneOperation(plugin_type, plugin_id, "update")
    await op.open(admin)
    return await _run_plain(op, lambda: update_plugin(
        plugin_type, plugin_id, scope=req.scope,
        confirmation_token=req.confirmationToken, confirm_changes=req.confirmChanges,
        before_files=op.package_check,
    ))


async def _guard_scene_update_config(plugin_id: str, *, installed: Optional[bool] = None) -> None:
    """The saved configuration must fit the new version before the switch (see scenes.service.update_check)."""
    check = await scene_service.update_check_core(plugin_id, installed=installed)
    if not check.ok:
        raise HTTPException(status_code=409, detail={
            "code": "scene_update_config_required" if check.missing and not check.incompatible else "scene_update_config_incompatible",
            "message": check.message,
            "missing": check.missing,
            "incompatible": check.incompatible,
        })


@router.post("/hub/plugins/{plugin_type}/{plugin_id}/update/stream")
async def hub_update_plugin_stream(
    plugin_type: PluginType,
    plugin_id: str,
    req: HubUpdateRequest = HubUpdateRequest(),
    admin: Any = Depends(require_admin),
):
    """Update a scene suite with the same per-part progress as its install.

    The update keeps running when the browser goes away; its result is in the
    suite's operation records.
    """
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    await _assert_visible(plugin_type, plugin_id)
    await _assert_manageable(plugin_type, plugin_id)
    _guard_guided_install(plugin_type, plugin_id)
    await _assert_install_allowed(plugin_type, plugin_id)
    if plugin_type != "component":
        raise HTTPException(status_code=400, detail="Streaming update progress is only supported for components.")
    try:
        manifest = load_manifest(plugin_type, plugin_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    async def protected_change_confirmed() -> None:
        # Checked once the suite is claimed: a protected change needs its confirmation before anything starts.
        try:
            plan = await preview_plan(plugin_type, plugin_id, req.scope)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=await _redacted(
                plugin_type, plugin_id, str(exc), since=op.visibility,
            )) from exc
        try:
            await _refuse_hidden_plan(plan, since=op.visibility)
        except scene_service.SceneError as exc:
            raise _scene_http(exc) from exc
        if plan.get("requiresConfirmation") and not (req.confirmChanges and req.confirmationToken == plan.get("token")):
            raise HTTPException(status_code=409, detail={"code": "hub_update_confirmation_required", "plan": public_plan(plan)})

    op = _SceneOperation(plugin_type, plugin_id, "update")
    await op.open(admin, checks=protected_change_confirmed)

    async def run(emit) -> None:
        await update_plugin(
            plugin_type, plugin_id, scope=req.scope,
            confirmation_token=req.confirmationToken, confirm_changes=req.confirmChanges,
            progress=emit, before_files=op.package_check,
        )

    return _stream_operation(op, manifest, run)


@router.delete("/hub/plugins/{plugin_type}/{plugin_id}")
async def hub_uninstall_plugin(
    plugin_type: PluginType,
    plugin_id: str,
    admin: Any = Depends(require_admin),
):
    _guard_legacy_removed_plugin(plugin_type, plugin_id)
    await _assert_visible(plugin_type, plugin_id)
    await _assert_manageable(plugin_type, plugin_id)
    _guard_guided_install(plugin_type, plugin_id)
    op = _SceneOperation(plugin_type, plugin_id, "uninstall")
    await op.open(admin)
    before = await asyncio.to_thread(_parts_present, plugin_type, plugin_id)

    async def run():
        return {"removed": await uninstall_plugin(plugin_type, plugin_id)}

    result = await _run_plain(op, run)
    await plugin_access_guards.forget(plugin_type, plugin_id)
    # The parts it took away go too: installed again, they start from that install's choice.
    for part_type, part_id in await asyncio.to_thread(_parts_removed, plugin_type, plugin_id, before):
        await plugin_access_guards.forget(part_type, part_id)
    return result


@router.post("/hub/refresh")
async def hub_refresh(_admin: object = Depends(require_admin)):
    _clear_hub_runtime_caches()

    async def read():
        return await asyncio.to_thread(list_catalog), await _hidden_for_current_user()

    entries, hidden = await _consistent(read)
    return {"count": sum(1 for entry in entries if (entry.type, entry.id) not in hidden)}
