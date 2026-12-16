"""Scene suites as the scene manager lists, checks and runs them.

The hub catalog says which suites exist, which version is installed and
whether one is complete; this module adds the instance (its install time,
whether it is on, where its entry is listed), the configuration and its
check, the operation records and each user's groups, and applies what the
registered hub access policies say (``flocks.hub.access``): which suites a
user may not see, which are locked and why.

A suite installed before instances were kept has none.  It keeps working as
it did: switched on as its workspace is, its configuration counted as
checked and its top-level tab kept.  The first change made through the scene
manager writes its instance with those same values.
"""

from __future__ import annotations

import asyncio
import contextvars
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, NamedTuple, Optional

from pydantic import BaseModel, Field

from flocks.hub import access as hub_access
from flocks.hub import local
from flocks.hub.catalog import list_catalog, load_manifest, load_taxonomy, scene_suite
from flocks.hub.models import HubCatalogEntry, HubFileContent, HubFileNode, HubPluginManifest
from flocks.hub.paths import safe_relative_path
from flocks.hub.scenes import clock
from flocks.hub.scenes import config as scene_config
from flocks.hub.scenes import meta as scene_meta_mod
from flocks.hub.scenes import store
from flocks.hub.scenes.models import (
    Availability,
    ConfigState,
    NavPlacement,
    PreparedConfig,
    SceneCapability,
    SceneCheck,
    SceneConfigVersion,
    SceneGroup,
    SceneGroups,
    SceneInstance,
    SceneOperationRecord,
    SceneOrigin,
    ScenePins,
    SceneValidationResult,
    SceneVisibility,
)
from flocks.hub.scenes.store import now_ms
from flocks.utils.log import Log

log = Log.create(service="hub.scenes")

_INSTALLED_STATES = {"installed", "partial", "updateAvailable", "localOnly", "broken"}
_COMPLETE_STATES = {"installed", "updateAvailable", "localOnly"}
UNCATEGORIZED = "未分类"


class SceneError(Exception):
    """A request the scene manager refuses; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str, code: str = "scene_error"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


NOT_ACCESSIBLE = "场景不可访问"
UNLICENSED_DETAIL = "当前场景尚未获得有效授权，请先申请授权后查看详情。"
COMING_SOON = "该场景即将上线，敬请期待。"
BUSY = "该场景正在安装、更新或卸载，请等这次操作结束后再试。"
NOT_DELETABLE = "只有自定义场景可以删除。"
STILL_INSTALLED = "场景还没有卸载，请先卸载再删除。"


# ── one change at a time per suite ───────────────────────────────────────────

_SCENE_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_LOCKS_HELD: contextvars.ContextVar[frozenset[tuple[str, int]]] = contextvars.ContextVar("hub_scene_locks_held", default=frozenset())
# Suite id -> the id of the install, update or uninstall running on it (one at a time per suite).
_RUNNING_OPERATIONS: dict[str, str] = {}
# Ids of the operation records whose operation is running in this process.
_RUNNING_RECORDS: set[str] = set()


@asynccontextmanager
async def scene_lock(suite_id: str) -> AsyncIterator[None]:
    """Changes to one suite's instance and configuration run one after another.

    Every writer of a suite's instance or configuration holds it while it
    reads, decides and writes, so a check never commits a result for a
    configuration that changed meanwhile.  Re-entrant within one task only
    (saving and then checking takes it once): a task started while it is
    held waits for it like any other.
    """
    task = asyncio.current_task()
    mark = (suite_id, id(task))
    held = _LOCKS_HELD.get()
    if mark in held:
        yield
        return
    loop_key = (id(asyncio.get_running_loop()), suite_id)
    lock = _SCENE_LOCKS.get(loop_key)
    if lock is None:
        lock = _SCENE_LOCKS[loop_key] = asyncio.Lock()
    async with lock:
        token = _LOCKS_HELD.set(held | {mark})
        try:
            yield
        finally:
            _LOCKS_HELD.reset(token)


def claim_operation(suite_id: str) -> str:
    """Start an install, update or uninstall of the suite; one runs at a time. Returns its id:
    what it later releases, and the mark of what it wrote for itself (a first install's instance)."""
    if suite_id in _RUNNING_OPERATIONS:
        raise SceneError(409, BUSY, "scene_busy")
    operation_id = f"sop_{uuid.uuid4().hex}"
    _RUNNING_OPERATIONS[suite_id] = operation_id
    clock.changed(suite_id)
    return operation_id


def release_operation(suite_id: str, operation_id: str) -> None:
    """End the operation *operation_id*: a later operation that claimed the suite meanwhile keeps it."""
    if _RUNNING_OPERATIONS.get(suite_id) == operation_id:
        del _RUNNING_OPERATIONS[suite_id]
        clock.changed(suite_id)


def _require_idle(suite_id: str) -> None:
    """Nothing is configured or switched while the suite's files are being replaced."""
    if suite_id in _RUNNING_OPERATIONS:
        raise SceneError(409, BUSY, "scene_busy")


class SceneSuiteEntry(BaseModel):
    """A scene suite as the scene manager shows it: catalog state, workspace state and instance."""

    id: str
    name: str
    nameCn: Optional[str] = None
    description: str = ""
    descriptionCn: Optional[str] = None
    version: str = "0.0.0"
    installedVersion: Optional[str] = None
    edition: str = "oss"
    state: str = "available"
    workspaceId: Optional[str] = None
    workspaceTitle: Optional[str] = None
    workspaceRoute: Optional[str] = None
    workspaceEnabled: Optional[bool] = None
    # The suite's page package has its own version; an update can be pending
    # there while the suite version itself has not moved.
    workspaceVersion: Optional[str] = None
    workspaceLatestVersion: Optional[str] = None
    # Filled in by a hub access policy (flocks.hub.access), when one is
    # registered: a locked suite is listed but does not install; what else
    # the policy knows about it is for its own part of the page.
    locked: Optional[bool] = None
    lockReason: Optional[str] = None
    annotations: dict[str, Any] = Field(default_factory=dict)
    # Where the suite comes from: shipped with this version (builtin) or
    # added in this deployment (custom: set by the policy that added it).
    origin: SceneOrigin = "builtin"
    visibility: SceneVisibility = "builtin"
    ownerName: Optional[str] = None
    # A custom scene its policy can delete (卸载并删除, see delete_suite): set by that policy.
    deletable: bool = False
    tags: list[str] = Field(default_factory=list)
    useCases: list[str] = Field(default_factory=list)
    trust: str = "community"
    category: str = UNCATEGORIZED
    categoryEn: Optional[str] = None
    icon: Optional[str] = None
    packageOrder: int = 0
    availability: Availability = "available"
    composition: list[str] = Field(default_factory=list)
    hasWebui: bool = False
    installed: bool = False
    enabled: Optional[bool] = None
    installedAt: Optional[int] = None
    navPlacement: Optional[NavPlacement] = None
    configDeclared: Optional[bool] = None
    configState: Optional[ConfigState] = None
    configured: Optional[bool] = None
    canMaintain: bool = False
    # Place of the suite's tab among the scenes the user pinned to the top
    # navigation (0 first); None when it is not pinned. Only the listing says.
    pinOrder: Optional[int] = None


# ── listing ──────────────────────────────────────────────────────────────────


def _base_entries() -> list[tuple[SceneSuiteEntry, Optional[HubPluginManifest]]]:
    """Every suite of the catalog with its workspace state (directory scans: run in a thread)."""
    from flocks.contracts.webui.store import WebUIPagesStore, webui_contract_workspace_route

    catalog = list_catalog()
    entries = [entry for entry in catalog if entry.type == "component"]
    catalog_by_key = {(entry.type, entry.id): entry for entry in catalog}
    workspaces = {item.id: item for item in WebUIPagesStore().list_workspaces()}
    result: list[tuple[SceneSuiteEntry, Optional[HubPluginManifest]]] = []
    for position, entry in enumerate(entries):
        try:
            manifest: Optional[HubPluginManifest] = load_manifest("component", entry.id)
        except Exception:
            manifest = None
        meta = scene_meta_mod.scene_meta(manifest) if manifest is not None else None
        workspace_id = meta.workspaceId if meta else None
        workspace = workspaces.get(workspace_id) if workspace_id else None
        child = catalog_by_key.get(("webui", workspace_id)) if workspace_id else None
        order = meta.order if meta and meta.order is not None else 1000 + position
        result.append((
            SceneSuiteEntry(
                id=entry.id,
                name=entry.name,
                nameCn=entry.nameCn,
                description=entry.description,
                descriptionCn=entry.descriptionCn,
                version=entry.version,
                installedVersion=entry.installedVersion,
                edition=entry.edition,
                state=entry.state,
                workspaceId=workspace_id,
                workspaceTitle=workspace.title if workspace else None,
                workspaceRoute=webui_contract_workspace_route(workspace.id) if workspace else None,
                workspaceEnabled=workspace.enabled if workspace else None,
                workspaceVersion=child.installedVersion if child is not None else None,
                workspaceLatestVersion=child.version if child is not None else None,
                tags=list(entry.tags),
                useCases=list(entry.useCases),
                trust=entry.trust,
                category=(meta.category if meta and meta.category else UNCATEGORIZED),
                categoryEn=meta.categoryEn if meta else None,
                icon=meta.icon if meta else None,
                packageOrder=order,
                availability=meta.availability if meta else "available",
                composition=[scene_meta_mod.COMPOSITION_LABELS[kind] for kind in (meta.composition if meta else [])],
                hasWebui=bool(meta and meta.hasWebui),
                installed=entry.state in _INSTALLED_STATES,
            ),
            manifest,
        ))
    return result


def _declared(manifest: Optional[HubPluginManifest], suite_id: str, installed: bool) -> Optional[bool]:
    if manifest is None:
        return None
    root = scene_root(suite_id, installed=installed)
    return scene_meta_mod.read_declaration(manifest, root).declared


def _with_instance(entry: SceneSuiteEntry, instance: Optional[SceneInstance]) -> SceneSuiteEntry:
    """The instance view of one suite (see the module docstring for one with no instance)."""
    if not entry.installed:
        return entry.model_copy(update={
            "enabled": None,
            "installedAt": None,
            "navPlacement": None,
            "configState": None,
            "configured": None,
        })
    if instance is None:
        record = local.get_record("component", entry.id)
        enabled = entry.workspaceEnabled if entry.hasWebui and entry.workspaceEnabled is not None else True
        return entry.model_copy(update={
            "enabled": enabled,
            "installedAt": record.installedAt if record else None,
            "navPlacement": "top",
            "configState": "validated",
            "configured": True,
        })
    enabled = entry.workspaceEnabled if entry.hasWebui and entry.workspaceEnabled is not None else instance.enabled
    return entry.model_copy(update={
        "enabled": enabled,
        "installedAt": instance.installedAt,
        "navPlacement": instance.navPlacement,
        "configState": instance.configState,
        "configured": instance.configState == "validated",
    })


def sort_key(entry: SceneSuiteEntry) -> tuple:
    """Built-in scenes first in their package order, then custom ones newest install first."""
    if entry.origin == "builtin":
        return (0, entry.packageOrder, 0, entry.id)
    installed_at = entry.installedAt if entry.installed and entry.installedAt else None
    return (1, 0 if installed_at else 1, -(installed_at or 0), entry.packageOrder, entry.id)


VISIBILITY_CHANGING = "场景目录正在更新，请稍后再试。"


async def _visibly(read):
    """*read* (hub content, then what policies hide from the user) as of one state of ownership:
    see :func:`flocks.hub.access.consistent`; still changing after a few tries, a 503."""
    try:
        return await hub_access.consistent(read)
    except hub_access.VisibilityChanging as exc:
        raise SceneError(503, VISIBILITY_CHANGING, "hub_visibility_changing") from exc


async def list_suites(user: Any) -> list[SceneSuiteEntry]:
    return await _visibly(lambda: _list_suites_once(user))


async def _list_suites_once(user: Any) -> list[SceneSuiteEntry]:
    pairs = await asyncio.to_thread(_base_entries)
    instances = await store.list_instances()
    entries = [_with_instance(entry, instances.get(entry.id)) for entry, _manifest in pairs]

    def declared_of(entry: SceneSuiteEntry, manifest: Optional[HubPluginManifest]) -> Optional[bool]:
        instance = instances.get(entry.id)
        if entry.installed and instance is not None and instance.installedDeclared is not None:
            return instance.installedDeclared
        return _declared(manifest, entry.id, entry.installed)

    declared = await asyncio.to_thread(
        lambda: {entry.id: declared_of(entry, manifest) for entry, manifest in pairs}
    )
    entries = [entry.model_copy(update={"configDeclared": declared.get(entry.id)}) for entry in entries]
    entries = list(await hub_access.decorate_scene_suites(entries))
    hidden = await hub_access.hidden_plugins(user)
    entries = [entry for entry in entries if ("component", entry.id) not in hidden]
    maintainer = _is_maintainer(user)
    entries = [entry.model_copy(update={"canMaintain": maintainer and not entry.locked}) for entry in entries]
    entries.sort(key=sort_key)
    return entries


async def get_suite(suite_id: str, user: Any) -> SceneSuiteEntry:
    for entry in await list_suites(user):
        if entry.id == suite_id:
            return entry
    raise SceneError(404, NOT_ACCESSIBLE, "scene_not_accessible")


def _is_maintainer(user: Any) -> bool:
    return getattr(user, "role", None) == "admin"


def _require_maintainer(user: Any) -> None:
    if not _is_maintainer(user):
        raise SceneError(403, "当前账号没有场景维护权限，请联系管理员。", "scene_forbidden")


async def _current_installed(suite_id: str, user: Any, *, message: str = "场景尚未安装") -> SceneSuiteEntry:
    """The suite as it is now (read with its lock held): still visible, open and installed."""
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    if not entry.installed:
        raise SceneError(409, message, "scene_not_installed")
    return entry


def _require_open(entry: SceneSuiteEntry) -> None:
    if entry.availability == "comingSoon" and not entry.installed:
        raise SceneError(409, COMING_SOON, "scene_coming_soon")
    if entry.locked:
        raise SceneError(403, UNLICENSED_DETAIL, "scene_locked")


# ── files of a suite ─────────────────────────────────────────────────────────


def scene_root(suite_id: str, *, installed: bool) -> Optional[Path]:
    """The suite's own directory: the installed copy when installed, else the catalog's."""
    if installed:
        record = local.get_record("component", suite_id)
        candidates = []
        if record and record.installPath:
            candidates.append(Path(record.installPath))
        candidates.append(local.install_dir("component", suite_id))
        for candidate in candidates:
            if candidate.is_dir() and (candidate / "component.json").is_file():
                return candidate
    try:
        from flocks.hub.files import _preview_root

        root = _preview_root("component", suite_id)
    except Exception:
        return None
    return root if root.is_dir() else None


def _tree(root: Path) -> HubFileNode:
    from flocks.hub.files import _node

    return _node(root, root)


def file_tree(suite_id: str, installed: bool) -> Optional[HubFileNode]:
    root = scene_root(suite_id, installed=installed)
    return _tree(root) if root else None


def file_content(suite_id: str, installed: bool, rel_path: str) -> HubFileContent:
    from flocks.hub.files import _MAX_PREVIEW_BYTES, _TEXT_EXTENSIONS, _checksum

    root = scene_root(suite_id, installed=installed)
    if root is None:
        raise SceneError(404, "场景文件不可用")
    try:
        path = (root / safe_relative_path(rel_path)).resolve()
    except ValueError as exc:
        raise SceneError(400, str(exc)) from exc
    if root.resolve() not in path.parents or not path.is_file():
        raise SceneError(404, "文件不存在")
    if path.suffix.lower() not in _TEXT_EXTENSIONS or path.stat().st_size > _MAX_PREVIEW_BYTES:
        raise SceneError(415, "该文件不能在这里查看")
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SceneError(415, "文件不是 UTF-8 文本") from exc
    language = {".md": "markdown", ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".py": "python"}.get(path.suffix.lower())
    return HubFileContent(
        path=path.relative_to(root.resolve()).as_posix(),
        content=content,
        size=path.stat().st_size,
        checksum=_checksum(path),
        language=language,
    )


# ── detail ───────────────────────────────────────────────────────────────────


class VersionEntry(scene_meta_mod.VersionChange):
    status: str = "history"  # current | available | history


class SceneDetail(BaseModel):
    suite: SceneSuiteEntry
    manifestPath: Optional[str] = None
    tagLabels: dict[str, str] = Field(default_factory=dict)
    useCaseLabels: dict[str, str] = Field(default_factory=dict)
    capabilities: list[SceneCapability] = Field(default_factory=list)
    readme: Optional[str] = None
    readmeMissing: bool = False
    dependencies: dict[str, Any] = Field(default_factory=dict)
    permissions: dict[str, Any] = Field(default_factory=dict)
    localVersion: Optional[str] = None
    installedVersion: Optional[str] = None
    sourceLabel: str = "内置场景"
    installPath: Optional[str] = None
    versions: list[VersionEntry] = Field(default_factory=list)
    versionsNote: Optional[str] = None
    updateRecords: list[SceneOperationRecord] = Field(default_factory=list)
    exportVersion: Optional[str] = None


def _labels(values: list[str], mapping: dict[str, dict[str, str]]) -> dict[str, str]:
    result = {}
    for value in values:
        label = mapping.get(value, {})
        result[value] = label.get("nameCn") or label.get("name") or value
    return result


def _child_names(manifest: HubPluginManifest) -> dict[tuple[str, str], str]:
    names: dict[tuple[str, str], str] = {}
    catalog = {(entry.type, entry.id): entry for entry in list_catalog()}
    for ref in manifest.components:
        entry: Optional[HubCatalogEntry] = catalog.get((ref.type, ref.id))
        if entry is not None:
            names[(ref.type, ref.id)] = entry.nameCn or entry.name
    return names


_UNFINISHED = "操作没有正常结束（服务中断，或结果没有记录下来），请检查场景状态后重试"


def _settled(record: SceneOperationRecord) -> SceneOperationRecord:
    """A record still marked running whose own operation no longer runs here ended without its
    result being written (the service stopped, or writing the end failed): it reads as interrupted.

    By the record's id, not by whether its suite is busy: an operation that began after this one
    stopped does not make this one's record running again, and a check or a configuration change
    (which claims no suite) reads as running while it runs.  Operations run in this one server process.
    """
    if record.status != "running" or record.id in _RUNNING_RECORDS:
        return record
    return record.model_copy(update={"status": "cancelled", "reason": record.reason or _UNFINISHED})


async def _records(suite_id: str) -> list[SceneOperationRecord]:
    return [_settled(record) for record in await store.list_records(suite_id)]


async def detail(suite_id: str, user: Any) -> SceneDetail:
    return await _visibly(lambda: _detail_once(suite_id, user))


async def _detail_once(suite_id: str, user: Any) -> SceneDetail:
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    records = await _records(suite_id)
    # Parts the user may not see are not named (another user's private scene may hold that id).
    hidden_parts = {(kind, plugin_id.casefold()) for kind, plugin_id in await hub_access.hidden_plugins(user)}

    def build() -> SceneDetail:
        try:
            manifest = load_manifest("component", suite_id)
        except Exception as exc:
            raise SceneError(404, f"场景清单读取失败：{exc}") from exc
        root = scene_root(suite_id, installed=entry.installed)
        readme = scene_meta_mod.read_text_file(root, scene_meta_mod.README_FILE)
        changelog = scene_meta_mod.parse_changelog(scene_meta_mod.read_text_file(root, scene_meta_mod.CHANGELOG_FILE))
        # The catalog's copy may be newer than the installed one: its history lists the update.  So
        # for an installed copy left incomplete by a newer version (one adding parts): its update too.
        newer_offered = entry.state == "updateAvailable" or (
            entry.state == "partial" and bool(entry.installedVersion)
            and scene_meta_mod.version_key(entry.version) > scene_meta_mod.version_key(entry.installedVersion)
        )
        if entry.installed and newer_offered:
            catalog_root = scene_root(suite_id, installed=False)
            newer = scene_meta_mod.parse_changelog(scene_meta_mod.read_text_file(catalog_root, scene_meta_mod.CHANGELOG_FILE))
            if newer:
                changelog = newer
        installed_version = entry.installedVersion if entry.installed else None
        local_version = entry.version
        versions: list[VersionEntry] = []
        for change in changelog:
            status = "history"
            key = scene_meta_mod.version_key(change.version)
            if installed_version and key == scene_meta_mod.version_key(installed_version):
                status = "current"
            elif installed_version and key > scene_meta_mod.version_key(installed_version) and key <= scene_meta_mod.version_key(local_version):
                status = "available"
            elif not installed_version and key == scene_meta_mod.version_key(local_version):
                status = "available"
            versions.append(VersionEntry(**change.model_dump(), status=status))
        taxonomy = load_taxonomy()
        try:
            from flocks.hub.catalog import manifest_relative_path

            manifest_path = manifest_relative_path("component", suite_id)
        except Exception:
            manifest_path = None
        return SceneDetail(
            suite=entry,
            manifestPath=manifest_path,
            tagLabels=_labels(entry.tags, taxonomy.tagLabels),
            useCaseLabels=_labels(entry.useCases, taxonomy.useCaseLabels),
            capabilities=[
                capability for capability in scene_meta_mod.capabilities(manifest, _child_names(manifest))
                if (capability.type, capability.id.casefold()) not in hidden_parts
            ],
            readme=readme,
            readmeMissing=readme is None,
            dependencies={
                "components": [ref.model_dump() for ref in manifest.components
                               if (ref.type, ref.id.casefold()) not in hidden_parts],
                **manifest.dependencies.model_dump(),
            },
            permissions={"permissions": manifest.permissions.model_dump(), "risk": manifest.risk.model_dump()},
            localVersion=local_version,
            installedVersion=installed_version,
            sourceLabel="自定义场景" if entry.origin == "custom" else "内置场景",
            installPath=str(root) if entry.installed and root else None,
            versions=versions,
            versionsNote=None if changelog else "当前版本未提供版本变更说明。",
            updateRecords=[record for record in records if record.type == "update"],
            exportVersion=installed_version or local_version,
        )

    return await asyncio.to_thread(build)


# ── lifecycle ────────────────────────────────────────────────────────────────


def _operator(user: Any) -> tuple[Optional[str], Optional[str]]:
    return getattr(user, "id", None), getattr(user, "username", None)


async def start_record(
    suite_id: str,
    kind: str,
    user: Any,
    *,
    from_version: Optional[str] = None,
    to_version: Optional[str] = None,
) -> SceneOperationRecord:
    operator_id, operator_name = _operator(user)
    record = SceneOperationRecord(
        id=f"op_{uuid.uuid4().hex[:16]}",
        suiteId=suite_id,
        type=kind,  # type: ignore[arg-type]
        status="running",
        fromVersion=from_version,
        toVersion=to_version,
        operatorId=operator_id,
        operatorName=operator_name,
        startedAt=now_ms(),
    )
    _RUNNING_RECORDS.add(record.id)
    try:
        return await store.put_record(record)
    except BaseException:
        _RUNNING_RECORDS.discard(record.id)
        raise


async def finish_record(
    record: SceneOperationRecord,
    status: str,
    *,
    reason: Optional[str] = None,
    config_preserved: Optional[bool] = None,
) -> SceneOperationRecord:
    finished = record.model_copy(update={
        "status": status,
        "finishedAt": now_ms(),
        "reason": reason,
        "configPreserved": config_preserved,
    })
    try:
        return await store.put_record(finished)
    finally:
        # Not running any more, written or not (unwritten, it reads as interrupted).
        _RUNNING_RECORDS.discard(record.id)


@asynccontextmanager
async def _recorded(record: Optional[SceneOperationRecord]) -> AsyncIterator[None]:
    """Work a started record stands for: when it raises, the record ends failed (cancelled when the
    work was) with the error, instead of staying "running" (None: no record to end)."""
    try:
        yield
    except BaseException as exc:
        if record is not None:
            cancelled = isinstance(exc, asyncio.CancelledError)
            try:
                await finish_record(
                    record, "cancelled" if cancelled else "failed",
                    reason=_UNFINISHED if cancelled else (str(exc) or type(exc).__name__),
                )
            except BaseException as write_error:
                _RUNNING_RECORDS.discard(record.id)
                log.warning("hub.scenes.record_failed", {"id": record.id, "error": str(write_error)})
        raise


def _declaration_snapshot(suite_id: str) -> Optional[tuple[bool, Optional[dict[str, Any]]]]:
    """What the version just installed declares, to keep with its instance (None: not readable now)."""
    record = local.get_record("component", suite_id)
    try:
        manifest = load_manifest("component", suite_id)
    except Exception:
        return None
    if record is None or manifest.version != record.version:
        # The catalog moved on meanwhile: its manifest is not the installed one's.
        return None
    return _snapshot_of(scene_meta_mod.read_declaration(manifest, scene_root(suite_id, installed=True)))


def _snapshot_of(result: scene_meta_mod.DeclarationResult) -> Optional[tuple[bool, Optional[dict[str, Any]]]]:
    if result.error:
        return None
    if not result.declared or result.declaration is None:
        return (False, None)
    return (True, result.declaration.model_dump(mode="json"))


def _with_snapshot(instance: SceneInstance, snapshot: Optional[tuple[bool, Optional[dict[str, Any]]]]) -> SceneInstance:
    if snapshot is None:
        return instance.model_copy(update={"installedDeclared": None, "installedDeclaration": None})
    return instance.model_copy(update={"installedDeclared": snapshot[0], "installedDeclaration": snapshot[1]})


Snapshot = Optional[tuple[bool, Optional[dict[str, Any]]]]


def _staged(staged_snapshot: Optional[tuple[str, Snapshot]], version: Optional[str]) -> Optional[Snapshot]:
    """The declaration checked on the staged package, when it is of the version now installed
    (wrapped: ``None`` inside means it was read and is unknown)."""
    if staged_snapshot is None or not version or staged_snapshot[0] != version:
        return None
    return (staged_snapshot[1],)  # type: ignore[return-value]


async def after_install(
    suite_id: str,
    *,
    was_installed_before: bool,
    had_instance_before: bool,
    previous_version: Optional[str] = None,
    replaced_unknown: bool = False,
    staged_snapshot: Optional[tuple[str, Snapshot]] = None,
    declaration_changed: bool = False,
) -> None:
    """An install of the suite succeeded: start (or keep) its instance.

    A fresh install files the scene under the SOC menu, switched on; it waits
    for its configuration only when there is something to fill in (otherwise
    it is checked at once).  Repairing a suite that was already there
    keeps how it was listed, whether it was on and whether it was checked; a
    suite installed before instances existed keeps its top-level tab and
    checked state.  An install that replaced the installed version with
    another one is committed as an update.
    """
    async with scene_lock(suite_id):
        entry_version = _installed_version(suite_id)
        changed = bool(previous_version and entry_version and previous_version != entry_version)
        picked_now = _staged(staged_snapshot, entry_version)
        if was_installed_before and not changed and picked_now is not None and picked_now[0] is not None:
            current = await store.get_instance(suite_id)
            if current is not None and current.installedDeclared is not None and (
                (current.installedDeclared, current.installedDeclaration) != picked_now[0]
            ):
                changed = True  # the same version brought another declaration: checked again
        if was_installed_before and declaration_changed:
            # Found before the files moved, against the copy that was in place then (an instance
            # that kept no declaration of its own has nothing left to compare with by now).
            changed = True
        if was_installed_before and (changed or replaced_unknown):
            # Another version in place of the installed one (or of a copy whose version nobody
            # knew): committed as an update -- prepared values join, the configuration is checked.
            await _commit_update(suite_id, staged_snapshot)
            return
        picked = _staged(staged_snapshot, entry_version)
        snapshot = picked[0] if picked is not None else await asyncio.to_thread(_declaration_snapshot, suite_id)

        def change(instance: SceneInstance) -> SceneInstance:
            if was_installed_before:
                if not had_instance_before:
                    instance.navPlacement = "top"
                    instance.configState = "validated"
                    record = local.get_record("component", suite_id)
                    instance.installedAt = instance.installedAt or (record.installedAt if record else now_ms())
                instance.installedVersion = entry_version
                instance.pendingInstall = None
                return _with_snapshot(instance, snapshot)
            return _with_snapshot(SceneInstance(
                suiteId=suite_id,
                installedAt=now_ms(),
                installedVersion=entry_version,
                enabled=True,
                navPlacement="soc",
                configState="unconfigured",
            ), snapshot)

        instance = await store.update_instance(suite_id, change)
        if not was_installed_before:
            await _enable_workspace(suite_id, True)
        elif had_instance_before:
            # The reinstalled page package registers its workspace switched on:
            # a scene switched off stays off.
            await _enable_workspace(suite_id, instance.enabled)
        # Only a scene with something to fill in waits for its configuration (待配置): a first
        # install, and a repair of one an earlier version left waiting.
        await _check_when_nothing_to_fill(suite_id)


async def _check_when_nothing_to_fill(suite_id: str, *, keep_failure: bool = True) -> None:
    """A scene still waiting for its configuration (待配置) is checked at once when its installed
    version asks for nothing: only one with something to fill in waits.  Caller holds the scene's lock.

    The scene's own switch being off does not fail this check: the scene shows as off, not as
    failed, and switching it on checks it again with the switch counted (``set_enabled``).  Only
    that switch, the one the gate reads (``_runtime_block_once``): a scene switched on but shown off
    for its workspace is checked in full.  A check that cannot run leaves the scene waiting as
    before; with *keep_failure* False so does one that does not pass (the pass over what earlier
    versions left, at startup).
    """
    try:
        instance = await store.get_instance(suite_id)
        if instance is None or instance.configState != "unconfigured":
            return
        if await _nothing_to_fill(instance):
            await _run_validation(
                suite_id, None, record_operation=False, switch_counts=instance.enabled, keep_failure=keep_failure,
            )
    except Exception as exc:  # noqa: BLE001 - what was done stands; it waits for a check as before
        # Neither the scene nor the error's own words: every signed-in user reads the log, and the
        # scene may be one only its owner sees.
        log.warning("hub.scenes.first_check_failed", {"error_type": type(exc).__name__})


async def check_waiting_scenes() -> list[str]:
    """Startup: scenes an earlier version left waiting for a configuration they do not ask for
    (待配置 with nothing to fill in) are checked once; returns the ones that passed.

    Only a first install was checked that way (since 11-26); a scene installed before, or switched
    off then, kept waiting.  One whose check does not pass here stays as it was.
    """
    passed: list[str] = []
    for suite_id, instance in (await store.list_instances()).items():
        if instance.configState != "unconfigured":
            continue
        async with scene_lock(suite_id):
            if suite_id in _RUNNING_OPERATIONS:
                continue
            await _check_when_nothing_to_fill(suite_id, keep_failure=False)
            current = await store.get_instance(suite_id)
        if current is not None and current.configState == "validated":
            passed.append(suite_id)
            # A page opened before this ended still shows the scene waiting: told to read again.
            # A scene not everyone sees is not named (publish_changed), and an event with no user
            # behind it reaches administrators only: anyone else sees it on their next refresh.
            try:
                hub_access.contents_changed()
                await publish_changed(suite_id, "validate")
            except Exception as exc:  # noqa: BLE001 - the check stands; (no scene in the log, as below)
                log.warning("hub.scenes.notify_failed", {"error_type": type(exc).__name__})
    if passed:
        log.info("hub.scenes.waiting_checked", {"count": len(passed)})  # how many, not which (see above)
    return passed


async def _nothing_to_fill(instance: SceneInstance) -> bool:
    """Whether the installed version asks for nothing: no configuration declared, or no required
    value missing (nor an invalid one) with what is saved. Not known (declaration unreadable): no."""
    if instance.installedDeclared is None:
        return False
    if not instance.installedDeclared or instance.installedDeclaration is None:
        return True
    declared = scene_meta_mod.parse_declaration(instance.installedDeclaration, "installed")
    if declared.error or declared.declaration is None:
        return False
    stored = await store.get_config(instance.suiteId)
    current = next((item for item in stored.versions if item.version == stored.current), None)
    values = dict(current.values) if current else {}
    missing = await asyncio.to_thread(scene_config.missing_fields, instance.suiteId, declared.declaration, values)
    return not missing and not scene_config.problems(declared.declaration, values)


async def after_update(suite_id: str, staged_snapshot: Optional[tuple[str, Snapshot]] = None) -> SceneValidationResult | None:
    """An update succeeded: the instance moves to the new version, the configuration stays.

    The saved configuration is checked against the new version at once; the
    instance keeps its on/off state and its install time.  A suite installed
    before instances existed gets its instance first, with the values it had.
    """
    async with scene_lock(suite_id):
        return await _commit_update(suite_id, staged_snapshot)


async def _commit_update(
    suite_id: str, staged_snapshot: Optional[tuple[str, Snapshot]] = None,
) -> SceneValidationResult | None:
    """*staged_snapshot*: (version, declaration) read on the staged package the update checked;
    used when it is the version now installed (the catalog read again here may say otherwise)."""
    version = _installed_version(suite_id)
    instance = await store.get_instance(suite_id)
    if instance is None:
        entry = next((item for item in await _all_suites() if item.id == suite_id), None)
        if entry is None or not entry.installed:
            return None
        await _ensure_instance(entry)
        instance = await store.get_instance(suite_id)
        if instance is None:
            return None
    picked = _staged(staged_snapshot, version)
    snapshot = picked[0] if picked is not None else await asyncio.to_thread(_declaration_snapshot, suite_id)
    await store.update_instance(
        suite_id,
        lambda current: _with_snapshot(current.model_copy(update={"installedVersion": version}), snapshot),
    )
    declared_fields = ((snapshot[1] or {}).get("fields") or []) if snapshot and snapshot[0] else []
    secret_keys = {str(field.get("key")) for field in declared_fields if isinstance(field, dict) and field.get("type") == "secret"}
    await _apply_prepared(suite_id, version, secret_keys)
    if instance.configState in {"validated", "failed", "pending"}:
        return await _run_validation(suite_id, None, record_operation=False)
    # Still waiting for its configuration: no longer when the new version asks for nothing.
    await _check_when_nothing_to_fill(suite_id)
    return None


async def _apply_prepared(suite_id: str, version: Optional[str], secret_keys: set[str] | frozenset[str] = frozenset()) -> None:
    """Values filled in for the version now installed join the configuration as a new version.

    A secret kept for this version waits in the secret store and is moved over by what the store
    holds, the same thing the update check counted, whether or not the record of the prepared
    values lists it (that record is written after the secret and its write can fail).
    """
    if not version:
        return
    stored = await store.get_config(suite_id)
    prepared = stored.prepared if stored.prepared is not None and stored.prepared.targetVersion == version else None
    marked = {key for key, value in (prepared.values if prepared else {}).items() if value == scene_config.SECRET_MARK}
    promoted_keys: set[str] = set()
    unpromoted: set[str] = set()
    for key in sorted(set(secret_keys) | marked):
        if await asyncio.to_thread(scene_config.promote_prepared_secret, suite_id, version, key):
            promoted_keys.add(key)
        elif key in marked and not await asyncio.to_thread(scene_config.has_secret, suite_id, key):
            unpromoted.add(key)
    if prepared is None and not promoted_keys:
        return

    def change(current_store):
        same = current_store.prepared is not None and current_store.prepared.targetVersion == version
        pending = current_store.prepared.values if same else {}
        current = next((item for item in current_store.versions if item.version == current_store.current), None)
        values = dict(current.values) if current else {}
        # Only fields the configuration does not have yet: a value saved before stays.
        for key, value in pending.items():
            if key in unpromoted:
                continue
            values.setdefault(key, value)
        for key in promoted_keys:
            values.setdefault(key, scene_config.SECRET_MARK)
        new_version = max([item.version for item in current_store.versions] + [0]) + 1
        current_store.versions.append(SceneConfigVersion(
            version=new_version, values=values, savedAt=now_ms(), packageVersion=version,
            savedBy=current.savedBy if current else None, savedByName=current.savedByName if current else None,
        ))
        current_store.current = new_version
        if same:
            # A secret that could not be moved stays prepared (its field shows as missing until entered again).
            remaining = {key: value for key, value in pending.items() if key in unpromoted}
            current_store.prepared = (
                PreparedConfig(targetVersion=version, values=remaining, savedAt=now_ms()) if remaining else None
            )
        return current_store

    await store.update_config(suite_id, change)


class UpdateCheck(BaseModel):
    ok: bool
    targetVersion: Optional[str] = None
    missing: list[dict[str, Any]] = Field(default_factory=list)
    incompatible: dict[str, str] = Field(default_factory=dict)
    prepared: dict[str, Any] = Field(default_factory=dict)
    message: Optional[str] = None


def _catalog_root(suite_id: str) -> Optional[Path]:
    """The directory of the version the catalog offers, from its published manifest.

    Read without listing the catalog (see ``update_check_core``); a suite an
    extension delivers has no readable files outside an operation, and has
    no declaration to check here.
    """
    try:
        from flocks.hub.catalog import manifest_path

        path = manifest_path("component", suite_id)
    except Exception:
        return None
    return path.parent if path.is_file() else None


def _new_declaration(suite_id: str) -> tuple[scene_meta_mod.DeclarationResult, bool]:
    """The declaration of the version the catalog offers (what an update installs), and whether it could be read.

    A suite an extension delivers has no readable files outside an operation:
    a declaration kept in a file of its package cannot be read here.
    """
    try:
        manifest = load_manifest("component", suite_id)
    except Exception as exc:
        return scene_meta_mod.DeclarationResult(declared=True, error=f"场景清单读取失败：{exc}"), True
    root = _catalog_root(suite_id)
    readable = root is not None or scene_meta_mod.declares_inline(manifest)
    return scene_meta_mod.read_declaration(manifest, root), readable


def _read_installed_declaration(entry: SceneSuiteEntry) -> scene_meta_mod.DeclarationResult:
    """The installed copy's declaration, from its files (an instance that recorded none)."""
    root = scene_root(entry.id, installed=entry.installed)
    try:
        manifest = load_manifest("component", entry.id)
    except Exception as exc:
        return scene_meta_mod.DeclarationResult(declared=True, error=f"场景清单读取失败：{exc}")
    if entry.installed and entry.installedVersion and manifest.version != entry.installedVersion:
        # The catalog's manifest is a newer version's: only the installed files speak for this one.
        return scene_meta_mod.read_declaration_file(root)
    if entry.installed and not entry.installedVersion and root is not None \
            and (root / scene_meta_mod.CONFIG_DECLARATION_FILE).is_file():
        # Which version is installed is unknown: its own declaration file speaks for it, not the
        # catalog's manifest (perhaps another version's, declaring inline).
        return scene_meta_mod.read_declaration_file(root)
    return scene_meta_mod.read_declaration(manifest, root)


async def _installed_declaration(entry: SceneSuiteEntry) -> scene_meta_mod.DeclarationResult:
    """What the installed version declares: as recorded at install or update time, else from its files."""
    if entry.installed:
        instance = await store.get_instance(entry.id)
        if instance is not None and instance.installedDeclared is not None:
            if not instance.installedDeclared or instance.installedDeclaration is None:
                return scene_meta_mod.DeclarationResult()
            return scene_meta_mod.parse_declaration(instance.installedDeclaration, "installed")
    return await asyncio.to_thread(_read_installed_declaration, entry)


async def update_check(suite_id: str, user: Any) -> UpdateCheck:
    """``update_check_core`` for a suite the user may see."""
    entry = await get_suite(suite_id, user)
    return await update_check_core(suite_id, installed=entry.installed)


async def update_check_core(
    suite_id: str, *, installed: Optional[bool] = None, staged: Optional[tuple[HubPluginManifest, Path]] = None,
) -> UpdateCheck:
    """Whether the saved configuration carries over to the version an update installs.

    Fields the installed version declares and the new one removes or retypes,
    and saved values the new one no longer accepts, make the update unable to
    keep the configuration as it is: it is refused, and the current version
    and configuration stay.  Required fields it adds must be filled in first
    (they are kept apart until the update succeeds).

    Reads the install record, the manifest and the stored configuration only:
    it runs between an update's preview and the update, which must see the
    catalog as the preview did.  With *staged* (the manifest and directory of
    the package an operation staged, just before its files go in) the check is
    of that package, not of what the catalog offers.
    """
    if staged is not None:
        target_version = staged[0].version
    else:
        try:
            target_version = load_manifest("component", suite_id).version
        except Exception:
            target_version = None
    record = local.get_record("component", suite_id)
    instance = await store.get_instance(suite_id)
    if installed is None:
        installed = record is not None or await asyncio.to_thread(local.infer_local_install, "component", suite_id) is not None
    if not installed and instance is None:
        return UpdateCheck(ok=True, targetVersion=target_version)
    if staged is not None:
        target, readable = await asyncio.to_thread(scene_meta_mod.read_declaration, staged[0], staged[1]), True
    else:
        target, readable = await asyncio.to_thread(_new_declaration, suite_id)
    if target.error:
        return UpdateCheck(ok=False, targetVersion=target_version, incompatible={"$declaration": target.error},
                           message=f"新版本的配置声明无效：{target.error}")
    if not readable:
        # The new version's files are not readable before the update (an extension
        # delivers them): what it declares is unknown, so the switch is not made.
        return UpdateCheck(
            ok=False, targetVersion=target_version, incompatible={"$declaration": "无法读取新版本的配置声明"},
            message="无法读取新版本的配置声明，不能确认当前配置能否保留，请联系场景维护方在清单中声明配置项",
        )
    installed_entry = SceneSuiteEntry(
        id=suite_id, name=suite_id, installed=True,
        installedVersion=record.version if record else (instance.installedVersion if instance else None),
    )
    installed = await _installed_declaration(installed_entry)
    installed_fields = {field.key: field for field in (installed.declaration.fields if installed.declaration else [])}
    stored = await store.get_config(suite_id)
    current = next((item for item in stored.versions if item.version == stored.current), None)
    values = dict(current.values) if current else {}
    declaration = target.declaration
    if declaration is None:
        if not installed_fields and not values:
            return UpdateCheck(ok=True, targetVersion=target_version)
        reason = "新版本不再声明配置项"
        return UpdateCheck(
            ok=False, targetVersion=target_version, incompatible={"$declaration": reason},
            message=f"{reason}，不能确认当前配置能否保留，请联系场景维护方",
        )
    target_fields = {field.key: field for field in declaration.fields}
    incompatible: dict[str, str] = {}
    for key, field in installed_fields.items():
        if key not in target_fields:
            incompatible[key] = "新版本不再提供这个配置项"
        elif target_fields[key].type != field.type:
            incompatible[key] = f"新版本把类型从 {field.type} 改成了 {target_fields[key].type}"
    for key in values:
        if key not in target_fields:
            incompatible.setdefault(key, "新版本不再提供这个配置项")
    for key, problem in scene_config.problems(declaration, values).items():
        incompatible.setdefault(key, problem)
    prepared = stored.prepared.values if stored.prepared and stored.prepared.targetVersion == target_version else {}
    combined = {**prepared, **values}
    missing = await asyncio.to_thread(
        lambda: scene_config.missing_fields(suite_id, declaration, combined, prepared_version=target_version)
    )
    message = None
    if incompatible:
        message = "当前配置与新版本不兼容，不能无损更新，请联系场景维护方提供兼容版本"
    elif missing:
        message = "新版本新增必填配置项，请先在版本页补充：" + "、".join(field.label for field in missing)
    # A prepared secret shows as set by what the secret store holds (what the check above counted
    # and what the update will move), not by the record of the prepared values alone.
    secret_fields = [field.key for field in declaration.fields if field.type == "secret"]
    kept = await asyncio.to_thread(
        lambda: {key for key in secret_fields if scene_config.has_prepared_secret(suite_id, target_version, key)}
    )
    public_prepared = {key: value for key, value in prepared.items() if value != scene_config.SECRET_MARK}
    for key in kept:
        public_prepared[key] = {"$secret": True, "set": True}
    return UpdateCheck(
        ok=not incompatible and not missing,
        targetVersion=target_version,
        missing=[field.model_dump() for field in missing],
        incompatible=incompatible,
        prepared=public_prepared,
        message=message,
    )


async def _prepare_target(suite_id: str, target_version: str, user: Any) -> scene_meta_mod.DeclarationResult:
    """The new version's declaration; call with the suite's lock held."""
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    await _require_user_may_manage(suite_id, user)
    _require_idle(suite_id)
    if not entry.installed:
        raise SceneError(409, "场景尚未安装", "scene_not_installed")
    if target_version != entry.version:
        raise SceneError(409, "可更新的版本已变化，请刷新后重新核对", "scene_update_target_changed")
    declared, _readable = await asyncio.to_thread(_new_declaration, suite_id)
    if declared.declaration is None:
        raise SceneError(422, declared.error or "新版本没有声明配置项", "scene_config_undeclared")
    return declared


async def save_prepared(suite_id: str, target_version: str, changes: dict[str, Any], user: Any) -> UpdateCheck:
    """Fill in the fields the version an update installs adds; nothing current changes."""
    async with scene_lock(suite_id):
        declared = await _prepare_target(suite_id, target_version, user)
        stored = await store.get_config(suite_id)
        base = dict(stored.prepared.values) if stored.prepared and stored.prepared.targetVersion == target_version else {}
        secrets = {key: value for key, value in base.items() if value == scene_config.SECRET_MARK}
        plain = {key: value for key, value in base.items() if value != scene_config.SECRET_MARK}
        merged, errors = scene_config.merge_values(declared.declaration, plain, changes or {})
        if errors:
            raise SceneError(422, "；".join(f"{key}：{message}" for key, message in errors.items()), "scene_config_invalid")

        def change(current_store):
            current_store.prepared = PreparedConfig(targetVersion=target_version, values={**merged, **secrets}, savedAt=now_ms())
            return current_store

        await store.update_config(suite_id, change)
    return await update_check(suite_id, user)


async def save_prepared_secret(suite_id: str, target_version: str, key: str, value: str, user: Any) -> UpdateCheck:
    """A secret field the version an update installs adds: kept apart until the update succeeds."""
    if not value or not value.strip():
        raise SceneError(422, "凭据不能为空", "scene_config_invalid")
    async with scene_lock(suite_id):
        declared = await _prepare_target(suite_id, target_version, user)
        field = next((item for item in declared.declaration.fields if item.key == key), None)
        if field is None or field.type != "secret":
            raise SceneError(422, f"{key} 不是新版本的凭据项", "scene_config_invalid")
        await asyncio.to_thread(scene_config.set_prepared_secret, suite_id, target_version, key, value.strip())

        def change(current_store):
            same = current_store.prepared is not None and current_store.prepared.targetVersion == target_version
            values = dict(current_store.prepared.values) if same else {}
            values[key] = scene_config.SECRET_MARK
            current_store.prepared = PreparedConfig(targetVersion=target_version, values=values, savedAt=now_ms())
            return current_store

        await store.update_config(suite_id, change)
    return await update_check(suite_id, user)


async def after_uninstall(suite_id: str) -> None:
    """The instance goes; its configuration stays archived for a later install to offer again."""
    async with scene_lock(suite_id):
        await store.delete_instance(suite_id)


async def delete_suite(suite_id: str, user: Any) -> None:
    """Delete a custom scene that is not installed: 卸载并删除 asks for it once the uninstall is done,
    and a custom scene never installed (or only uninstalled) is deleted the same way.

    The policy that added the scene deletes what it keeps of it (``flocks.hub.access.delete_scene``);
    checked first: the user maintains scenes and may see this one, the policy lists it deletable,
    and, with the suite's operation claimed and its lock held (no install, update or uninstall
    runs on it meanwhile), no copy of it is installed.  What the scene manager keeps of it goes as
    after an uninstall: an instance left behind is removed, its configuration archive and
    operation records stay.  The records it kept in the scene data service are deleted.
    """
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    await _require_user_may_manage(suite_id, user)
    if not entry.deletable:
        raise SceneError(409, NOT_DELETABLE, "scene_not_deletable")
    # Asked before: once the scene is deleted nothing hides it, and a private scene's id stays unsaid.
    named = await _seen_by_everyone(suite_id)
    operation_id = claim_operation(suite_id)
    try:
        async with scene_lock(suite_id):
            # Read again with the suite claimed: an install that ended meanwhile counts.
            entry = await get_suite(suite_id, user)
            if not entry.deletable:
                raise SceneError(409, NOT_DELETABLE, "scene_not_deletable")
            if entry.installed or _installed_version(suite_id) is not None:
                raise SceneError(409, STILL_INSTALLED, "scene_still_installed")
            try:
                deleted = await hub_access.delete_scene(suite_id, user)
            except hub_access.SceneDeletionRefused as exc:
                raise SceneError(exc.status, exc.message, exc.code) from exc
            if not deleted:
                raise SceneError(409, NOT_DELETABLE, "scene_not_deletable")
            await store.delete_instance(suite_id)
            await _drop_scene_data(suite_id)
    finally:
        release_operation(suite_id, operation_id)
    await notify_changed(suite_id, "delete", named=named)


async def _drop_scene_data(suite_id: str) -> None:
    """The records the deleted scene kept in the scene data service go too (卸载并删除; an uninstall
    keeps them).  The scene is already gone when this runs: a failure is logged, not raised."""
    from flocks.scene_data import client as scene_data_client
    from flocks.scene_data.protocol import SceneDataError, check_scene, drop_scene

    try:
        check_scene(suite_id)
    except SceneDataError:
        return  # not an id the service takes: nothing was kept under it
    data_store = scene_data_client.local_store()
    if data_store is None:
        log.warning("hub.scenes.scene_data_not_dropped", {
            "suiteId": suite_id, "error": "the scene data service is not running",
        })
        return
    try:
        deleted = await asyncio.to_thread(drop_scene, data_store, suite_id)
    except Exception as exc:
        log.warning("hub.scenes.scene_data_not_dropped", {"suiteId": suite_id, "error": str(exc)})
        return
    log.info("hub.scenes.scene_data_dropped", {"suiteId": suite_id, "records": deleted})


def _installed_version(suite_id: str) -> Optional[str]:
    record = local.get_record("component", suite_id)
    return record.version if record else None


async def _clocked_write(write, *args) -> Any:
    """*write* (blocking) in a thread, under way on the scene clock until the thread is done: a
    cancelled wait does not end the change while the thread may still write."""
    future = asyncio.ensure_future(asyncio.to_thread(write, *args))
    with clock.changing():
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # The write goes on in its thread: the clock says so until it has ended.
            await asyncio.wait({future})
            raise


async def _enable_workspace(suite_id: str, enabled: bool) -> None:
    from flocks.contracts.webui.store import WebUIPagesStore
    from flocks.server.routes.event import publish_event

    try:
        manifest = load_manifest("component", suite_id)
    except Exception:
        return
    workspace_id = next((ref.id for ref in manifest.components if ref.type == "webui"), None)
    if not workspace_id:
        return
    pages = WebUIPagesStore()
    try:
        current = next((item for item in await asyncio.to_thread(pages.list_workspaces) if item.id == workspace_id), None)
        if current is not None and current.enabled == enabled:
            # Already so: nothing to write, and no navigation to refresh.
            return
        # A workspace switch is part of what the scene gate reads: under way until written.
        await _clocked_write(pages.set_workspace_enabled, workspace_id, enabled)
    except (FileNotFoundError, ValueError) as exc:
        log.warning("hub.scenes.workspace_toggle_failed", {"suiteId": suite_id, "error": str(exc)})
        return
    payload: dict[str, Any] = {"enabled": enabled}
    if await _seen_by_everyone(suite_id):
        payload["workspaceId"] = workspace_id
    await publish_event("contracts.webui.pages.nav_changed", payload)


async def set_enabled(suite_id: str, enabled: bool, user: Any) -> SceneSuiteEntry:
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    await _require_user_may_manage(suite_id, user)
    if not entry.installed:
        raise SceneError(409, "场景尚未安装", "scene_not_installed")
    async with scene_lock(suite_id):
        _require_idle(suite_id)
        entry = await _current_installed(suite_id, user)
        record = await start_record(suite_id, "enable" if enabled else "disable", user, from_version=entry.installedVersion)
        async with _recorded(record):
            await _ensure_instance(entry)
            checked = False

            def switch(current: SceneInstance) -> SceneInstance:
                nonlocal checked
                update: dict[str, Any] = {"enabled": enabled}
                # Switching on checks the run conditions again (AC24). The earlier result stops counting
                # first, so nothing opens until the new check passes, and a check that cannot run leaves
                # the scene closed: a check made while it was off (the one after an update, say) failed
                # for that alone.
                if enabled and current.configState in {"validated", "failed", "pending"}:
                    checked = True
                    update["configState"] = "pending"
                return current.model_copy(update=update)

            await store.update_instance(suite_id, switch)
            if entry.hasWebui:
                await _enable_workspace(suite_id, enabled)
            if checked:
                await _run_validation(suite_id, None, record_operation=False)
            else:
                # Still waiting for its configuration: no longer when it has nothing to fill in.
                # (Switching off never marks a scene failed: it stays waiting if its check does not pass.)
                await _check_when_nothing_to_fill(suite_id, keep_failure=enabled)
        await finish_record(record, "success")
    await notify_changed(suite_id, "enable" if enabled else "disable")
    return await get_suite(suite_id, user)


async def _ensure_instance(entry: SceneSuiteEntry) -> None:
    """Write the instance of a suite installed before instances existed, with its current values."""
    if await store.get_instance(entry.id) is not None:
        return

    def change(instance: SceneInstance) -> SceneInstance:
        return SceneInstance(
            suiteId=entry.id,
            installedAt=entry.installedAt,
            installedVersion=entry.installedVersion,
            enabled=entry.enabled if entry.enabled is not None else True,
            navPlacement="top",
            configState="validated",
        )

    await store.update_instance(entry.id, change)


async def _seen_by_everyone(suite_id: str) -> bool:
    """Whether no policy hides the suite from anyone (a private scene is hidden from all but its owner)."""
    try:
        hidden = await hub_access.hidden_plugins(None)
    except Exception:
        return False
    return ("component", suite_id) not in hidden


async def publish_changed(suite_id: str, action: str, *, named: Optional[bool] = None) -> None:
    """Tell open pages a suite changed; a suite some users may not see is not named.

    *named*: whether it may be named, when that was asked before the change (a deleted suite).
    """
    from flocks.server.routes.event import publish_event

    payload: dict[str, Any] = {"action": action}
    if named is None:
        named = await _seen_by_everyone(suite_id)
    if named:
        payload["suiteId"] = suite_id
    await publish_event("hub.scene_suites.changed", payload)


async def notify_changed(suite_id: str, action: str, *, named: Optional[bool] = None) -> None:
    hub_access.contents_changed()
    try:
        await publish_changed(suite_id, action, named=named)
    except Exception as exc:
        log.warning("hub.scenes.notify_failed", {"suiteId": suite_id, "error": str(exc)})


# ── configuration ────────────────────────────────────────────────────────────


class SceneConfigView(BaseModel):
    suiteId: str
    declared: bool
    error: Optional[str] = None
    fields: list[dict[str, Any]] = Field(default_factory=list)
    values: dict[str, Any] = Field(default_factory=dict)
    version: int = 0
    state: Optional[ConfigState] = None
    configured: Optional[bool] = None
    missing: list[str] = Field(default_factory=list)
    problems: dict[str, str] = Field(default_factory=dict)
    validation: Optional[SceneValidationResult] = None
    versions: list[dict[str, Any]] = Field(default_factory=list)


async def config_view(suite_id: str, user: Any) -> SceneConfigView:
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    declared = await _installed_declaration(entry)
    stored = await store.get_config(suite_id)
    current = next((item for item in stored.versions if item.version == stored.current), None)
    values = dict(current.values) if current else {}
    instance = await store.get_instance(suite_id)
    declaration = declared.declaration
    missing = []
    problems: dict[str, str] = {}
    if declaration is not None:
        missing = [field.key for field in await asyncio.to_thread(scene_config.missing_fields, suite_id, declaration, values)]
        problems = scene_config.problems(declaration, values)
    return SceneConfigView(
        suiteId=suite_id,
        declared=declared.declared,
        error=declared.error,
        fields=[field.model_dump() for field in declaration.fields] if declaration else [],
        values=await asyncio.to_thread(scene_config.public_values, suite_id, declaration, values),
        version=stored.current,
        state=entry.configState,
        configured=entry.configured,
        missing=missing,
        problems=problems,
        validation=instance.validation if instance else None,
        versions=[
            {
                "version": item.version,
                "savedAt": item.savedAt,
                "savedByName": item.savedByName,
                "packageVersion": item.packageVersion,
                "validatedOk": item.validatedOk,
                "current": item.version == stored.current,
            }
            for item in sorted(stored.versions, key=lambda value: value.version, reverse=True)
        ],
    )


async def save_config(
    suite_id: str,
    changes: dict[str, Any],
    user: Any,
    *,
    validate: bool = False,
    expected_version: Optional[int] = None,
) -> SceneConfigView:
    """Save the values (merged into the current ones) as a new configuration version.

    *expected_version*: the configuration version the values were proposed
    against; a configuration saved since then is not overwritten.
    """
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    await _require_user_may_manage(suite_id, user)
    if not entry.installed:
        raise SceneError(409, "场景安装后才能配置", "scene_not_installed")
    async with scene_lock(suite_id):
        _require_idle(suite_id)
        entry = await _current_installed(suite_id, user, message="场景安装后才能配置")
        return await _save_config_locked(entry, changes, user, validate=validate, expected_version=expected_version)


async def _save_config_locked(
    entry: SceneSuiteEntry,
    changes: dict[str, Any],
    user: Any,
    *,
    validate: bool,
    expected_version: Optional[int] = None,
) -> SceneConfigView:
    suite_id = entry.id
    declared = await _installed_declaration(entry)
    if declared.error:
        raise SceneError(422, declared.error, "scene_config_declaration_invalid")
    declaration = declared.declaration
    stored = await store.get_config(suite_id)
    if expected_version is not None and stored.current != expected_version:
        raise SceneError(409, "配置在确认之后已被修改，请重新核对要保存的值", "scene_config_changed")
    current = next((item for item in stored.versions if item.version == stored.current), None)
    values = dict(current.values) if current else {}
    if declaration is not None:
        values, errors = scene_config.merge_values(declaration, values, changes or {})
        if errors:
            details = "；".join(f"{key}：{message}" for key, message in errors.items())
            raise SceneError(422, f"配置未保存：{details}", "scene_config_invalid")
    elif changes:
        raise SceneError(422, "这个场景没有声明配置项，不需要填写配置。", "scene_config_undeclared")
    record = await start_record(suite_id, "configure", user, from_version=entry.installedVersion)
    operator_id, operator_name = _operator(user)

    def change(current_store):
        version = max([item.version for item in current_store.versions] + [0]) + 1
        current_store.versions.append(SceneConfigVersion(
            version=version,
            values=values,
            savedAt=now_ms(),
            savedBy=operator_id,
            savedByName=operator_name,
            packageVersion=entry.installedVersion,
        ))
        current_store.current = version
        return current_store

    async with _recorded(record):
        await _write_config(entry, change)
    await finish_record(record, "success")
    if validate:
        await _run_validation(suite_id, user)
    await notify_changed(suite_id, "configure")
    return await config_view(suite_id, user)


async def _write_config(entry: SceneSuiteEntry, change) -> None:
    """A new configuration version: the earlier check stops counting before the new values take
    effect (the gate never sees new values still marked checked), the whole change under way on
    the scene clock; a write that then fails leaves the scene waiting for a check, not checked."""
    with clock.changing(entry.id):
        await _ensure_instance(entry)
        await store.update_instance(entry.id, lambda current_instance: current_instance.model_copy(update={"configState": "pending"}))
        await store.update_config(entry.id, change)


async def set_config_secret(suite_id: str, key: str, value: str, user: Any) -> SceneConfigView:
    """Store one secret field's value (from the secure card); the configuration changes version."""
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    await _require_user_may_manage(suite_id, user)
    if not entry.installed:
        raise SceneError(409, "场景安装后才能配置", "scene_not_installed")
    async with scene_lock(suite_id):
        _require_idle(suite_id)
        entry = await _current_installed(suite_id, user, message="场景安装后才能配置")
        return await _set_config_secret_locked(entry, key, value, user)


async def _set_config_secret_locked(entry: SceneSuiteEntry, key: str, value: str, user: Any) -> SceneConfigView:
    suite_id = entry.id
    declared = await _installed_declaration(entry)
    declaration = declared.declaration
    field = next((item for item in (declaration.fields if declaration else []) if item.key == key), None)
    if field is None or field.type != "secret":
        raise SceneError(422, f"{key} 不是这个场景的凭据项", "scene_config_invalid")
    if not value or not value.strip():
        raise SceneError(422, "凭据不能为空", "scene_config_invalid")
    operator_id, operator_name = _operator(user)
    # The earlier check stops counting before the new secret takes effect (see _write_config).
    with clock.changing(suite_id):
        await _ensure_instance(entry)
        await store.update_instance(suite_id, lambda current_instance: current_instance.model_copy(update={"configState": "pending"}))
        await asyncio.to_thread(scene_config.set_secret, suite_id, key, value.strip())
        stored = await store.get_config(suite_id)
        current = next((item for item in stored.versions if item.version == stored.current), None)
        values = dict(current.values) if current else {}
        values[key] = scene_config.SECRET_MARK

        def change(current_store):
            version = max([item.version for item in current_store.versions] + [0]) + 1
            current_store.versions.append(SceneConfigVersion(
                version=version, values=values, savedAt=now_ms(), savedBy=operator_id,
                savedByName=operator_name, packageVersion=entry.installedVersion,
            ))
            current_store.current = version
            return current_store

        await store.update_config(suite_id, change)
    await notify_changed(suite_id, "configure")
    return await config_view(suite_id, user)


async def restore_config(suite_id: str, version: int, user: Any) -> SceneConfigView:
    """Make an earlier configuration version the current one; it is checked again before use."""
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    await _require_user_may_manage(suite_id, user)
    async with scene_lock(suite_id):
        _require_idle(suite_id)
        entry = await _current_installed(suite_id, user, message="场景安装后才能配置")
        return await _restore_config_locked(entry, version, user)


async def _restore_config_locked(entry: SceneSuiteEntry, version: int, user: Any) -> SceneConfigView:
    suite_id = entry.id
    stored = await store.get_config(suite_id)
    target = next((item for item in stored.versions if item.version == version), None)
    if target is None:
        raise SceneError(404, "没有这个配置版本", "scene_config_version_missing")
    record = await start_record(suite_id, "restoreConfig", user, from_version=entry.installedVersion)
    operator_id, operator_name = _operator(user)

    def change(current_store):
        new_version = max([item.version for item in current_store.versions] + [0]) + 1
        current_store.versions.append(SceneConfigVersion(
            version=new_version, values=dict(target.values), savedAt=now_ms(), savedBy=operator_id,
            savedByName=operator_name, packageVersion=entry.installedVersion,
        ))
        current_store.current = new_version
        return current_store

    async with _recorded(record):
        await _write_config(entry, change)
    await finish_record(record, "success")
    await notify_changed(suite_id, "configure")
    return await config_view(suite_id, user)


async def validate(suite_id: str, user: Any) -> SceneValidationResult:
    _require_maintainer(user)
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    await _require_user_may_manage(suite_id, user)
    async with scene_lock(suite_id):
        _require_idle(suite_id)
        result = await _run_validation(suite_id, user)
    await notify_changed(suite_id, "validate")
    return result


async def _run_validation(
    suite_id: str, user: Any, *, record_operation: bool = True, switch_counts: bool = True, keep_failure: bool = True,
) -> SceneValidationResult:
    """The minimal run check: installed and complete, licensed, on, configured as declared, entry present.

    It runs no business task and reaches no external system.  *switch_counts* False: a scene
    that is off is checked for the rest only (see ``_check_when_nothing_to_fill``); *keep_failure*
    False: a check that does not pass is answered and nothing is written.
    """
    from flocks.contracts.webui.store import WebUIPagesStore

    entries = await list_suites(user) if user is not None else await _all_suites()
    entry = next((item for item in entries if item.id == suite_id), None)
    if entry is None:
        raise SceneError(404, NOT_ACCESSIBLE, "scene_not_accessible")
    declared = await _installed_declaration(entry)
    stored = await store.get_config(suite_id)
    current = next((item for item in stored.versions if item.version == stored.current), None)
    values = dict(current.values) if current else {}
    checks: list[SceneCheck] = [
        SceneCheck(
            id="installed",
            label="安装完整",
            ok=entry.state in _COMPLETE_STATES,
            detail=None if entry.state in _COMPLETE_STATES else "场景组件不完整，请先补全安装",
        ),
        SceneCheck(
            id="licence",
            label="授权有效",
            ok=not entry.locked,
            detail="场景未获得有效授权" if entry.locked else None,
        ),
    ]
    off = entry.enabled is False
    if switch_counts or not off:
        checks.append(SceneCheck(id="enabled", label="已启用", ok=not off, detail="场景已停用，请先启用" if off else None))
    declaration = declared.declaration
    if declared.error:
        checks.append(SceneCheck(id="declaration", label="配置声明", ok=False, detail=declared.error))
    elif declaration is None:
        checks.append(SceneCheck(id="declaration", label="配置声明", ok=True, detail="场景未声明配置项，按原条件使用"))
    else:
        missing = await asyncio.to_thread(scene_config.missing_fields, suite_id, declaration, values)
        problems = scene_config.problems(declaration, values)
        checks.append(SceneCheck(
            id="required",
            label="必填配置",
            ok=not missing,
            detail=("待补充：" + "、".join(field.label for field in missing)) if missing else (
                "无需填写" if not declaration.fields else None
            ),
        ))
        checks.append(SceneCheck(
            id="values",
            label="配置值",
            ok=not problems,
            detail="；".join(f"{key}：{message}" for key, message in problems.items()) or None,
        ))
    if entry.hasWebui:
        workspace_ids = {item.id for item in await asyncio.to_thread(WebUIPagesStore().list_workspaces)}
        present = bool(entry.workspaceId and entry.workspaceId in workspace_ids)
        checks.append(SceneCheck(
            id="entry",
            label="场景工作区入口",
            ok=present,
            detail=None if present else "场景工作区未登记，请重新安装",
        ))
    else:
        checks.append(SceneCheck(id="entry", label="使用入口", ok=True, detail="通过 Rex 会话引用使用"))
    ok = all(check.ok for check in checks)
    result = SceneValidationResult(
        ok=ok,
        checkedAt=now_ms(),
        configVersion=stored.current,
        packageVersion=entry.installedVersion,
        checks=checks,
        message=("验证通过，启用后可以使用" if off else "验证通过，可以使用") if ok else "验证未通过：" + "；".join(
            check.detail or check.label for check in checks if not check.ok
        ),
    )
    if not ok and not keep_failure:
        return result
    record = await start_record(suite_id, "validate", user, from_version=entry.installedVersion) if record_operation else None

    def change(instance: SceneInstance) -> SceneInstance:
        # A check of an older configuration version does not decide the current one.
        return instance.model_copy(update={
            "configState": "validated" if ok else "failed",
            "validatedConfigVersion": stored.current if ok else instance.validatedConfigVersion,
            "validatedPackageVersion": entry.installedVersion if ok else instance.validatedPackageVersion,
            "validation": result,
        })

    def mark(current_store):
        for item in current_store.versions:
            if item.version == stored.current:
                item.validatedOk = ok
        return current_store

    async with _recorded(record):
        if entry.installed:
            await _ensure_instance(entry)
            await store.update_instance(suite_id, change)
            if stored.current:
                await store.update_config(suite_id, mark)
    if record is not None:
        await finish_record(record, "success" if ok else "failed", reason=None if ok else result.message)
    return result


async def _all_suites() -> list[SceneSuiteEntry]:
    """Every suite regardless of user (for checks the system runs itself, e.g. after an update)."""
    pairs = await asyncio.to_thread(_base_entries)
    instances = await store.list_instances()
    entries = [_with_instance(entry, instances.get(entry.id)) for entry, _manifest in pairs]
    return list(await hub_access.decorate_scene_suites(entries))


# ── use ──────────────────────────────────────────────────────────────────────


class SceneUse(BaseModel):
    kind: str  # webui | session
    route: Optional[str] = None
    title: Optional[str] = None
    context: Optional[str] = None
    # The scene's display name, for the 开始使用场景 entry of the session it opens.
    name: Optional[str] = None


def _usage_context(
    entry: SceneSuiteEntry,
    manifest: Optional[HubPluginManifest],
    readme: Optional[str],
    hidden_parts: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> str:
    name = entry.nameCn or entry.name
    parts = [
        f"本会话引用了已安装的场景「{name}」（场景 ID {entry.id}，版本 {entry.installedVersion or entry.version}）。",
        "使用这个场景时：先确认用户的业务目标和本次输入，核对范围和运行条件，用户明确确认后才启动任务；"
        "不要虚构场景没有的能力，查询没有结果时不能认定不存在风险。",
    ]
    if manifest is not None:
        # Parts the user may not see are not named (as in the detail: another user's private scene may hold that id).
        refs = [f"{ref.type}:{ref.id}" for ref in manifest.components
                if ref.type != "component" and (ref.type, ref.id.casefold()) not in hidden_parts]
        if refs:
            parts.append("场景包含的能力：" + "，".join(refs) + "。按需使用对应的技能、智能体、工作流和工具。")
    description = entry.descriptionCn or entry.description
    if description:
        parts.append("场景说明：" + description)
    if readme:
        parts.append("场景 README（节选）：\n" + readme[:4000])
    return "\n\n".join(parts)


def _workspace_switched_off(workspace_id: str) -> bool:
    """The workspace itself was switched off (the workspaces' own switch, not the scene's)."""
    from flocks.contracts.webui.store import WebUIPagesStore

    return WebUIPagesStore().read_workspace_enabled_overrides().get(workspace_id) is False


_GATE_ATTEMPTS = 3
_STATE_CHANGING = (503, "scene_state_changing", "场景状态正在变化，请稍后再试。")


async def runtime_block(suite_id: str, workspace_id: Optional[str] = None) -> Optional[tuple[int, str, str]]:
    """Why the suite's business entry (its workspace pages) may not serve now: (status, code, message), or None.

    The same conditions as 立即使用, read the same way: no install, update or uninstall in
    progress; every required part really there (the catalog's state of the suite: files on
    disk, or provided by the deployment); configuration checked and switched on; and its
    workspace not switched off on its own.  A suite installed before instances existed keeps
    counting as checked and on; an instance that is stored but cannot be read is not that.

    All of it as of one moment (see :mod:`flocks.hub.scenes.clock`): what changed while it was
    read is read again, and a change still under way after a few tries answers 503.
    """
    return (await runtime_gate(suite_id, workspace_id))[0]


async def runtime_gate(
    suite_id: str, workspace_id: Optional[str] = None,
) -> tuple[Optional[tuple[int, str, str]], Optional[clock.Mark]]:
    """``runtime_block`` with the clock's mark it was read at (None when it could not be read at
    one): a caller that awaits before acting on the answer compares it with ``clock.mark`` first."""
    for attempt in range(_GATE_ATTEMPTS):
        before = clock.mark(suite_id)
        if not before.busy:
            block = await _runtime_block_once(suite_id, workspace_id)
            if clock.mark(suite_id) == before:
                return block, before
        if attempt + 1 < _GATE_ATTEMPTS:
            await asyncio.sleep(0.05 * (attempt + 1))
    log.info("hub.scenes.gate_state_changing", {"suiteId": suite_id})
    return _STATE_CHANGING, None


class _GateEntry(NamedTuple):
    installed: bool
    state: str
    workspaceId: Optional[str]


async def _gate_entry(suite_id: str) -> Optional[_GateEntry]:
    """The suite the gate asks about, read as :func:`_base_entries` reads it (its catalog state and
    its own workspace) from what that suite and its parts are read from only
    (flocks.hub.catalog.scene_suite): the gate runs on every request a page makes.  None when the
    catalog lists no such suite."""
    def read() -> Optional[_GateEntry]:
        suite = scene_suite(suite_id)
        if suite is None:
            return None
        meta = scene_meta_mod.scene_meta(suite.manifest) if suite.manifest is not None else None
        return _GateEntry(suite.state in _INSTALLED_STATES, suite.state, meta.workspaceId if meta else None)

    return await asyncio.to_thread(read)


async def _runtime_block_once(suite_id: str, workspace_id: Optional[str]) -> Optional[tuple[int, str, str]]:
    if suite_id in _RUNNING_OPERATIONS:
        return 409, "scene_busy", BUSY
    unknown = (503, "scene_state_unknown", "场景状态暂时无法核对，请稍后再试。")
    try:
        instance = await store.get_instance_strict(suite_id)
    except store.RecordUnreadable:
        return unknown
    except Exception as exc:
        # The records cannot be reached (their database down, say): not the same as none at all.
        log.warning("hub.scenes.instance_unreachable", {"suiteId": suite_id, "error": str(exc)})
        return unknown
    entry = await _gate_entry(suite_id)
    if entry is None or not entry.installed or entry.state not in _COMPLETE_STATES:
        return 409, "scene_incomplete", "场景组件不完整，请先在场景管理补全安装。"
    if instance is not None:
        if instance.configState != "validated":
            return 409, "scene_not_configured", "场景配置尚未验证通过，请先在场景管理完成配置。"
        if not instance.enabled:
            return 409, "scene_disabled", "场景已停用，请先在场景管理启用。"
    # The suite's own workspace, and the one asked for when it is another of the suite's.
    for workspace in dict.fromkeys(item for item in (entry.workspaceId, workspace_id) if item):
        try:
            switched_off = await asyncio.to_thread(_workspace_switched_off, workspace)
        except Exception as exc:
            log.warning("hub.scenes.workspace_switch_unreadable", {"suiteId": suite_id, "error": str(exc)})
            return unknown
        if switched_off:
            return 409, "scene_disabled", "场景工作区已停用，请先在场景管理启用。"
    # Checked again last: an install, update or uninstall that began while this was read.
    if suite_id in _RUNNING_OPERATIONS:
        return 409, "scene_busy", BUSY
    return None


async def begin_first_install(suite_id: str, operation_id: str) -> None:
    """Write the instance of a suite about to be installed for the first time (by *operation_id*).

    A suite with no instance counts as installed before instances existed (and
    so as checked); writing it first means a first install whose own commit
    fails is still a scene waiting for its configuration, never that.
    """
    async with scene_lock(suite_id):
        await store.update_instance(suite_id, lambda current: SceneInstance(
            suiteId=suite_id, enabled=True, navPlacement="soc", configState="unconfigured",
            pendingInstall=operation_id,
        ))


async def abandon_first_install(suite_id: str, operation_id: str) -> None:
    """The first install *operation_id* failed before its files were in place: its instance goes again.

    Only its own: one a later install wrote meanwhile (this cleanup can run after the suite was
    freed) stays, as does one any commit has made the suite's.
    """
    async with scene_lock(suite_id):
        if local.get_record("component", suite_id) is not None:
            return
        current = await store.get_instance(suite_id)
        if current is not None and current.pendingInstall == operation_id:
            await store.delete_instance(suite_id)


def _require_usable(entry: SceneSuiteEntry) -> None:
    """A scene is used only installed in full, switched on and with its configuration checked."""
    if not entry.installed:
        raise SceneError(409, "场景尚未安装", "scene_not_installed")
    if entry.state not in _COMPLETE_STATES:
        raise SceneError(409, "场景组件不完整，请先补全安装", "scene_incomplete")
    if entry.enabled is False:
        raise SceneError(409, "场景已停用，请先启用", "scene_disabled")
    if not entry.configured:
        raise SceneError(409, "场景配置尚未验证通过，请先完成配置", "scene_not_configured")
    if entry.id in _RUNNING_OPERATIONS:
        raise SceneError(409, BUSY, "scene_busy")


async def prepare_use(suite_id: str, user: Any) -> SceneUse:
    """What 立即使用 opens: the scene's workspace, or a new Rex session that references it.

    Who may see what and what the context is built from (manifest, README) as of one state of
    ownership; parts hidden from the user are not named in it."""
    return await _visibly(lambda: _prepare_use_once(suite_id, user))


async def _require_user_may_manage(suite_id: str, user: Any) -> None:
    """Seeing a scene is not maintaining it: a colleague's scene whose share waits for a decision
    is looked at, not configured, switched or deleted (flocks.hub.access.manage_refusal)."""
    refusal = await hub_access.manage_refusal("component", suite_id, user)
    if refusal:
        raise SceneError(403, refusal, "scene_not_managed_by_user")


async def _require_user_may_use(suite_id: str, user: Any) -> None:
    """Seeing a scene is not using it: 立即使用 needs what the policies (plugin rules) allow."""
    refusal = await hub_access.use_refusal("component", suite_id, user)
    if refusal:
        raise SceneError(403, refusal, "scene_not_open_to_user")


async def _prepare_use_once(suite_id: str, user: Any) -> SceneUse:
    entry = await get_suite(suite_id, user)
    _require_open(entry)
    _require_usable(entry)
    await _require_user_may_use(suite_id, user)
    # The same gate the workspace's pages answer by: 立即使用 does not open what then refuses.
    block = await runtime_block(suite_id)
    if block is not None:
        status, code, message = block
        raise SceneError(status, message, code)
    if entry.hasWebui:
        if not entry.workspaceRoute:
            raise SceneError(409, "场景工作区入口不可用，请重新安装或联系管理员", "scene_entry_missing")
        return SceneUse(kind="webui", route=entry.workspaceRoute)
    try:
        manifest: Optional[HubPluginManifest] = await asyncio.to_thread(load_manifest, "component", suite_id)
    except Exception:
        manifest = None
    root = await asyncio.to_thread(scene_root, suite_id, installed=True)
    readme = await asyncio.to_thread(scene_meta_mod.read_text_file, root, scene_meta_mod.README_FILE)
    hidden_parts = {(kind, plugin_id.casefold()) for kind, plugin_id in await hub_access.hidden_plugins(user)}
    return SceneUse(
        kind="session",
        title=f"Rex · {entry.nameCn or entry.name}",
        context=_usage_context(entry, manifest, readme, hidden_parts),
        name=entry.nameCn or entry.name,
    )


async def attach_session(suite_id: str, session_id: str, user: Any) -> None:
    """Mark a new Rex session the user created as referencing the scene's current version."""
    from flocks.session.session import Session

    entry = await get_suite(suite_id, user)
    _require_open(entry)
    _require_usable(entry)
    await _require_user_may_use(suite_id, user)
    # The same gate as 立即使用 (a stored instance that cannot be read is not an old install's).
    block, seen = await runtime_gate(suite_id)
    if block is not None:
        status, code, message = block
        raise SceneError(status, message, code)
    session = await Session.get_by_id(session_id)
    if session is None:
        raise SceneError(404, "会话不存在", "session_missing")
    if session.owner_user_id and session.owner_user_id != getattr(user, "id", None):
        raise SceneError(403, "只能引用自己的会话", "session_forbidden")
    # What the gate allowed must still hold when the reference is written: a change since it was
    # read (a check failed, the scene switched off, an update began) is asked about again.
    if clock.mark(suite_id) != seen:
        block, seen = await runtime_gate(suite_id)
        if block is not None:
            status, code, message = block
            raise SceneError(status, message, code)
    metadata = dict(session.metadata or {})
    metadata["sceneSuite"] = {"id": suite_id, "version": _installed_version(suite_id) or entry.installedVersion, "attachedAt": now_ms()}
    await Session.update(session.project_id, session_id, metadata=metadata)


# ── groups ───────────────────────────────────────────────────────────────────


class GroupsView(BaseModel):
    groups: list[SceneGroup] = Field(default_factory=list)
    members: dict[str, str] = Field(default_factory=dict)


def _user_id(user: Any) -> str:
    user_id = getattr(user, "id", None)
    if not user_id:
        raise SceneError(401, "请先登录")
    return str(user_id)


async def groups_view(user: Any) -> GroupsView:
    groups = await store.get_groups(_user_id(user))
    visible = {entry.id for entry in await list_suites(user)}
    known = {group.id for group in groups.groups}
    # Members are only the user's visible scenes in groups that still exist.
    members = {suite_id: group_id for suite_id, group_id in groups.members.items() if suite_id in visible and group_id in known}
    return GroupsView(groups=groups.groups, members=members)


def _clean_name(name: str) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise SceneError(422, "请输入分组名称")
    if len(cleaned) > 32:
        raise SceneError(422, "分组名称最多 32 个字")
    return cleaned


async def create_group(user: Any, name: str, first_suite: Optional[str] = None) -> GroupsView:
    cleaned = _clean_name(name)
    if first_suite:
        await _require_groupable(first_suite, user)
    group_id = f"g_{uuid.uuid4().hex[:12]}"

    def change(groups: SceneGroups) -> SceneGroups:
        if any(group.name == cleaned for group in groups.groups):
            raise SceneError(409, "已有同名分组")
        groups.groups.append(SceneGroup(id=group_id, name=cleaned))
        if first_suite:
            groups.members[first_suite] = group_id
        return groups

    await store.update_groups(_user_id(user), change)
    return await groups_view(user)


async def rename_group(user: Any, group_id: str, name: str) -> GroupsView:
    cleaned = _clean_name(name)

    def change(groups: SceneGroups) -> SceneGroups:
        target = next((group for group in groups.groups if group.id == group_id), None)
        if target is None:
            raise SceneError(404, "分组不存在")
        if any(group.name == cleaned and group.id != group_id for group in groups.groups):
            raise SceneError(409, "已有同名分组")
        target.name = cleaned
        return groups

    await store.update_groups(_user_id(user), change)
    return await groups_view(user)


async def reorder_groups(user: Any, group_ids: list[str]) -> GroupsView:
    # Each group is named once: a repeat would be stored as a second copy of the group.
    if len(set(group_ids)) != len(group_ids):
        raise SceneError(422, "分组顺序里有重复的分组", "scene_group_order_invalid")

    def change(groups: SceneGroups) -> SceneGroups:
        by_id = {group.id: group for group in groups.groups}
        ordered = [by_id[group_id] for group_id in group_ids if group_id in by_id]
        ordered.extend(group for group in groups.groups if group.id not in set(group_ids))
        groups.groups = ordered
        return groups

    await store.update_groups(_user_id(user), change)
    return await groups_view(user)


async def delete_group(user: Any, group_id: str) -> GroupsView:
    """Only an empty group is deleted: its members are checked again right before."""
    visible = {entry.id for entry in await list_suites(user)}

    def change(groups: SceneGroups) -> SceneGroups:
        if not any(group.id == group_id for group in groups.groups):
            raise SceneError(404, "分组不存在")
        if any(member_group == group_id and suite_id in visible for suite_id, member_group in groups.members.items()):
            raise SceneError(409, "分组内还有场景，请先移出全部场景再删除")
        groups.groups = [group for group in groups.groups if group.id != group_id]
        # Members the user can no longer see go with the group; they say nothing about it.
        groups.members = {suite_id: member_group for suite_id, member_group in groups.members.items() if member_group != group_id}
        return groups

    await store.update_groups(_user_id(user), change)
    return await groups_view(user)


async def _require_groupable(suite_id: str, user: Any) -> SceneSuiteEntry:
    entry = await get_suite(suite_id, user)
    if entry.availability == "comingSoon" and not entry.installed:
        raise SceneError(409, "即将上线的场景不能分组")
    return entry


async def move_to_group(user: Any, suite_id: str, group_id: Optional[str]) -> GroupsView:
    await _require_groupable(suite_id, user)

    def change(groups: SceneGroups) -> SceneGroups:
        if group_id is None:
            groups.members.pop(suite_id, None)
            return groups
        if not any(group.id == group_id for group in groups.groups):
            raise SceneError(404, "分组不存在")
        groups.members[suite_id] = group_id
        return groups

    await store.update_groups(_user_id(user), change)
    return await groups_view(user)


# ── pins ─────────────────────────────────────────────────────────────────────

# Scenes a user pins get a tab of their own in the top navigation; the others
# are reached from scene management. The user decides how many; one who never
# chose keeps at most this many of the tabs there were before.
DEFAULT_PINNED = 3


class PinsView(BaseModel):
    ids: list[str] = Field(default_factory=list)


def _pinnable(entry: SceneSuiteEntry) -> bool:
    """A tab shows a scene's own pages: only an installed scene with a WebUI has them."""
    return entry.installed and entry.hasWebui and bool(entry.workspaceId) and entry.availability != "comingSoon"


def _effective_pins(stored: Optional[ScenePins], entries: list[SceneSuiteEntry]) -> list[str]:
    """The pins among *entries* (one user's listing), in tab order.

    Until the user chooses (*stored* None), the scenes that had a tab before the
    scene manager existed (navPlacement "top") keep it, at most DEFAULT_PINNED.
    A pin whose scene is no longer pinnable (uninstalled, hidden from the user)
    is left out.
    """
    if stored is None:
        return [entry.id for entry in entries if _pinnable(entry) and entry.navPlacement == "top"][:DEFAULT_PINNED]
    by_id = {entry.id: entry for entry in entries}
    return [suite_id for suite_id in dict.fromkeys(stored.ids) if suite_id in by_id and _pinnable(by_id[suite_id])]


async def with_pins(entries: list[SceneSuiteEntry], user: Any) -> list[SceneSuiteEntry]:
    """*entries* (the user's listing) with the place of each pinned one; a caller with no account has none."""
    user_id = getattr(user, "id", None)
    if not user_id:
        return entries
    pins = _effective_pins(await store.get_pins(str(user_id)), entries)
    order = {suite_id: index for index, suite_id in enumerate(pins)}
    return [entry.model_copy(update={"pinOrder": order[entry.id]}) if entry.id in order else entry for entry in entries]


async def pins_view(user: Any) -> PinsView:
    return PinsView(ids=_effective_pins(await store.get_pins(_user_id(user)), await list_suites(user)))


async def pin(user: Any, suite_id: str) -> PinsView:
    """Add the scene's tab after the user's other pinned scenes."""
    user_id = _user_id(user)
    entries = await list_suites(user)
    entry = next((item for item in entries if item.id == suite_id), None)
    if entry is None:
        raise SceneError(404, NOT_ACCESSIBLE, "scene_not_accessible")
    if not _pinnable(entry) or entry.locked:
        raise SceneError(409, "只有已安装、带页面的场景可以置顶。", "scene_not_pinnable")

    def change(stored: Optional[ScenePins]) -> ScenePins:
        current = _effective_pins(stored, entries)
        if suite_id in current:
            return ScenePins(ids=current)
        return ScenePins(ids=[*current, suite_id])

    return PinsView(ids=(await store.update_pins(user_id, change)).ids)


async def unpin(user: Any, suite_id: str) -> PinsView:
    user_id = _user_id(user)
    entries = await list_suites(user)
    pins = await store.update_pins(
        user_id, lambda stored: ScenePins(ids=[item for item in _effective_pins(stored, entries) if item != suite_id]),
    )
    return PinsView(ids=pins.ids)


# ── records ──────────────────────────────────────────────────────────────────


class RecordsPage(BaseModel):
    items: list[SceneOperationRecord] = Field(default_factory=list)
    total: int = 0


async def records(
    suite_id: str,
    user: Any,
    *,
    kinds: Optional[list[str]] = None,
    statuses: Optional[list[str]] = None,
    offset: int = 0,
    limit: int = 20,
) -> RecordsPage:
    await get_suite(suite_id, user)
    items = await _records(suite_id)
    if kinds:
        items = [item for item in items if item.type in kinds]
    if statuses:
        items = [item for item in items if item.status in statuses]
    return RecordsPage(items=items[offset:offset + limit], total=len(items))
