"""Filesystem store for WebUI pages."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, NamedTuple, Optional

from flocks.contracts.webui.models import (
    WebUIPageApiMeta,
    WebUIPageBuildMeta,
    WebUIPageDetail,
    WebUIPageListItem,
    WebUIPageManifest,
    WebUIWorkspaceListItem,
    WebUIWorkspaceManifest,
)
from flocks.utils.file_modes import ensure_owner_writable
from flocks.utils.log import Log
from flocks.config.config import get_user_plugins_root

log = Log.create(service="webui-pages-store")

PAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
WORKSPACE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")
MAX_SOURCE_FILE_BYTES = 512_000
ALLOWED_WRITE_PREFIXES = ("src/", "assets/", "api/")
# Workspaces are disabled from the UI without touching the plugin files, so a
# suite update never resurrects a workspace the operator turned off.
WORKSPACE_STATE_FILE = ".workspace-state.json"
ALLOWED_WRITE_FILES = frozenset({"manifest.json"})
WORKSPACE_MANIFEST_FILE = "workspace.json"
_SOURCE_SUFFIXES = {".tsx", ".ts", ".jsx", ".js", ".css", ".json"}
_API_SUFFIXES = {".py", ".yaml", ".yml"}
_MIGRATION_TEXT_SUFFIXES = _SOURCE_SUFFIXES | _API_SUFFIXES
_PROJECT_ROOT_UNSET = object()
_LEGACY_ROOT_UNSET = object()
WEBUI_CONTRACT_ROUTE_PREFIX = "/contracts/webui"
WEBUI_CONTRACT_SDK_IMPORT = "@flocks/webui-contract-sdk"
LEGACY_WEBUI_PAGE_ROUTE_PREFIX = "/user-defined-pages"
LEGACY_WEBUI_PAGE_SDK_IMPORT = "@flocks/user-defined-page-sdk"
LEGACY_WEBUI_PAGE_SDK_GLOBAL = "__FLOCKS_USER_DEFINED_PAGE_SDK__"
WEBUI_CONTRACT_SDK_GLOBAL = "__FLOCKS_WEBUI_CONTRACT_SDK__"


def _default_page_tsx(title: str) -> str:
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    return f"""import {{ useEffect, useState }} from 'react';
import {{ Card }} from '{WEBUI_CONTRACT_SDK_IMPORT}';

export default function Page() {{
  const [ready, setReady] = useState(false);

  useEffect(() => {{
    setReady(true);
  }}, []);

  return (
    <Card title="{safe_title}">
      {{ready ? 'Ready' : 'Loading...'}}
    </Card>
  );
}}
"""

_DEFAULT_INDEX_TSX = """import Page from './Page';

export default Page;
"""


def webui_contract_page_route(page_id: str) -> str:
    return f"{WEBUI_CONTRACT_ROUTE_PREFIX}/{page_id}"


def webui_contract_workspace_route(workspace_id: str, page_id: Optional[str] = None) -> str:
    base = f"{WEBUI_CONTRACT_ROUTE_PREFIX}/workspaces/{workspace_id}"
    return f"{base}/{page_id}" if page_id else base


def get_webui_pages_root() -> Path:
    """Return the canonical user-space write root for WebUI pages."""
    override = os.environ.get("FLOCKS_CONTRACTS_WEBUI_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    return (get_user_plugins_root() / "contracts" / "webui").resolve()


def get_legacy_webui_pages_root() -> Path:
    """Return the legacy user-space root used before WebUI contracts."""
    override = os.environ.get("FLOCKS_USER_DEFINED_PAGES_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    return (get_user_plugins_root() / "user_defined_pages").resolve()


def get_project_webui_pages_root(project_dir: Optional[Path] = None) -> Path:
    """Return the project-space read root for checked-in WebUI pages."""
    base = project_dir or Path.cwd()
    return (base / ".flocks" / "plugins" / "contracts" / "webui").resolve()


def _replace_with_retry(src: Path, dst: Path, attempts: int = 4) -> None:
    """``os.replace`` that survives a reader holding ``dst`` open on Windows.

    Windows refuses to replace a file another handle has open (WinError 32);
    a reader on a worker thread only holds it for microseconds, so a few short
    retries are enough. Other platforms never raise here.
    """
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


class WebUIPageIdMismatch(ValueError):
    """The folder named after a page holds a manifest of another id."""

    def __init__(self, page_id: str, found: str) -> None:
        super().__init__(f"id is {found!r}, not {page_id!r}")
        self.found = found


class WebUIPageFolderTaken(ValueError):
    """A folder named after the page's id is not the page's: looked up by its id, that folder is found."""


class WebUIWorkspacePackage(NamedTuple):
    """A page package with a workspace, read the way the store lists it once it is in place."""

    workspace: WebUIWorkspaceManifest
    # The pages it lists, by id (a page is found by the id in its manifest, whatever its folder is called).
    pages: dict[str, Path]
    # Pages its workspace names that are there but cannot be listed, and why.
    unreadable: dict[str, Exception]
    # Pages its workspace names that are nowhere in it.
    missing: list[str]

    def shows(self, page_id: str) -> bool:
        """Whether opening the workspace can land on that page: one its sections name, any when it has none."""
        if not self.workspace.sections:
            return page_id in self.pages
        return page_id in self.pages and any(page_id in section.pageIds for section in self.workspace.sections)

    @property
    def opens(self) -> bool:
        """Whether opening the workspace lands on a page."""
        return any(self.shows(page_id) for page_id in self.pages)


class WebUIPagesStore:
    """CRUD and scan helpers for user-space WebUI pages."""

    def __init__(
        self,
        root: Optional[Path] = None,
        *,
        project_root: Optional[Path] | object = _PROJECT_ROOT_UNSET,
        legacy_root: Optional[Path] | object = _LEGACY_ROOT_UNSET,
        project_dir: Optional[Path] = None,
    ) -> None:
        env_override = os.environ.get("FLOCKS_CONTRACTS_WEBUI_ROOT")
        self._root = (root or get_webui_pages_root()).resolve()
        if project_root is _PROJECT_ROOT_UNSET:
            project_root = None if root is not None or env_override else get_project_webui_pages_root(project_dir)
        if legacy_root is _LEGACY_ROOT_UNSET:
            legacy_env = os.environ.get("FLOCKS_USER_DEFINED_PAGES_ROOT")
            legacy_root = get_legacy_webui_pages_root() if legacy_env or (root is None and not env_override) else None
        self._project_root = project_root.resolve() if isinstance(project_root, Path) else None
        self._legacy_root = legacy_root.resolve() if isinstance(legacy_root, Path) else None
        self._read_roots = self._dedupe_roots(self._root, self._legacy_root, self._project_root)
        self._legacy_migration_done = False

    @property
    def root(self) -> Path:
        return self._root

    @property
    def read_roots(self) -> tuple[Path, ...]:
        return self._read_roots

    def ensure_root(self) -> Path:
        self._root.mkdir(parents=True, exist_ok=True)
        self._migrate_legacy_pages()
        return self._root

    @staticmethod
    def validate_page_id(page_id: str) -> str:
        normalized = (page_id or "").strip().lower()
        if not PAGE_ID_RE.fullmatch(normalized):
            raise ValueError("invalid page id: use lowercase letters, numbers, and hyphens")
        return normalized

    @staticmethod
    def validate_workspace_id(workspace_id: str) -> str:
        normalized = (workspace_id or "").strip().lower()
        if not WORKSPACE_ID_RE.fullmatch(normalized):
            raise ValueError("invalid workspace id: use lowercase letters, numbers, and underscores")
        return normalized

    def page_dir(self, page_id: str) -> Path:
        page_id = self.validate_page_id(page_id)
        existing = self._find_page_dir(page_id)
        if existing is not None:
            return existing
        return self._page_dir_in_root(self._root, page_id)

    def root_page_dir(self, page_id: str) -> Path:
        """Return the canonical user-root path for a page without copying."""
        return self._page_dir_in_root(self._root, self.validate_page_id(page_id))

    def writable_page_dir(self, page_id: str) -> Path:
        """Return a writable page directory, copying read-only pages on write."""
        page_id = self.validate_page_id(page_id)
        self.ensure_root()
        target = self._page_dir_in_root(self._root, page_id)
        if target.is_dir():
            return target

        source = self._find_page_dir(page_id)
        if source is not None:
            try:
                source.resolve().relative_to(self._root.resolve())
                return source
            except ValueError:
                pass
        if source is not None and source != target:
            shutil.copytree(source, target)
            # The copy keeps a read-only source's permission bits; it is the
            # user's own page now and gets written to right after.
            ensure_owner_writable(target)
            self._normalize_migrated_page(target, page_id)
            log.info("webui_pages.materialized", {"pageId": page_id, "source": str(source), "target": str(target)})
        return target

    def page_exists(self, page_id: str) -> bool:
        return self._find_page_dir(self.validate_page_id(page_id)) is not None

    def page_place(self, page_id: str) -> tuple[bool, Optional[str]]:
        """(whether the page is there, the workspace it belongs to) from one lookup of its folder."""
        page_dir = self._find_page_dir(self.validate_page_id(page_id))
        if page_dir is None:
            return False, None
        return True, self.workspace_id_for_path(page_dir)

    def workspace_id_for_page(self, page_id: str) -> Optional[str]:
        """The workspace an existing page belongs to; None for a standalone page."""
        page_dir = self._find_page_dir(self.validate_page_id(page_id))
        if page_dir is None:
            return None
        return self.workspace_id_for_path(page_dir)

    def _assert_writable_relative(self, relative_path: str) -> Path:
        if not relative_path or Path(relative_path).is_absolute():
            raise ValueError("absolute path is not allowed")
        rel = relative_path.replace("\\", "/").lstrip("/")
        if rel in ALLOWED_WRITE_FILES:
            return Path(rel)
        if any(rel.startswith(prefix) for prefix in ALLOWED_WRITE_PREFIXES):
            parts = rel.split("/")
            if ".." in parts:
                raise ValueError("path traversal is not allowed")
            if any(part.startswith(".") for part in parts if part):
                raise ValueError("hidden path is not allowed")
            return Path(rel)
        raise ValueError(f"writes are not allowed for path: {relative_path}")

    def _workspace_state_path(self) -> Path:
        return self._root / WORKSPACE_STATE_FILE

    def read_workspace_enabled_overrides(self) -> dict[str, bool]:
        """Operator overrides of `enabled`, keyed by workspace id."""
        try:
            raw = self._workspace_state_path().read_text(encoding="utf-8")
        except OSError:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            log.warning("webui.workspace_state.invalid", {"path": str(self._workspace_state_path())})
            return {}
        enabled = data.get("enabled") if isinstance(data, dict) else None
        if not isinstance(enabled, dict):
            return {}
        return {str(key): bool(value) for key, value in enabled.items()}

    def set_workspace_enabled(self, workspace_id: str, enabled: bool) -> WebUIWorkspaceListItem:
        workspace_id = self.validate_workspace_id(workspace_id)
        overrides = self.read_workspace_enabled_overrides()
        overrides[workspace_id] = bool(enabled)
        self.ensure_root()
        # Readers may run on a worker thread; swap the file in whole so they
        # never see a truncated state.
        state_path = self._workspace_state_path()
        tmp_path = state_path.with_name(f"{state_path.name}.tmp-{os.getpid()}")
        tmp_path.write_text(
            json.dumps({"enabled": overrides}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        _replace_with_retry(tmp_path, state_path)
        for workspace in self.list_workspaces():
            if workspace.id == workspace_id:
                return workspace
        raise FileNotFoundError(f"工作区不存在: {workspace_id}")

    def list_pages(self, *, enabled_only: bool = False) -> list[WebUIPageListItem]:
        self.ensure_root()
        items: list[WebUIPageListItem] = []
        seen_keys: set[str] = set()
        overrides = self.read_workspace_enabled_overrides()
        for root in self._read_roots:
            if not root.is_dir():
                continue
            for page_dir, page_id in self._iter_page_dirs(root):
                if page_id in seen_keys:
                    continue
                manifest = self._read_manifest_at(page_dir, page_id)
                if manifest is None:
                    continue
                if page_id in seen_keys or manifest.id in seen_keys:
                    continue
                seen_keys.update({page_id, manifest.id})
                workspace = self._workspace_for_page_dir(root, page_dir)
                # A page of a disabled workspace is off too, so old links to it
                # stop resolving until the workspace is enabled again.
                page_enabled = manifest.enabled and (
                    overrides.get(workspace.id, True) if workspace else True
                )
                if enabled_only and not page_enabled:
                    continue
                build = self._read_build_meta_at(page_dir)
                items.append(
                    WebUIPageListItem(
                        id=manifest.id,
                        title=manifest.title,
                        titleEn=manifest.titleEn,
                        route=manifest.route,
                        icon=manifest.icon,
                        order=manifest.order,
                        enabled=page_enabled,
                        placement=manifest.placement,
                        buildHash=build.hash,
                        buildStatus=build.status,
                        workspaceId=workspace.id if workspace else None,
                        workspaceTitle=workspace.title if workspace else None,
                        workspaceTitleEn=workspace.titleEn if workspace else None,
                        workspaceRoute=webui_contract_workspace_route(workspace.id) if workspace else None,
                    )
                )
        items.sort(key=lambda item: (item.order, item.title))
        return items

    def list_workspaces(self, *, enabled_only: bool = False) -> list[WebUIWorkspaceListItem]:
        self.ensure_root()
        workspaces: list[WebUIWorkspaceListItem] = []
        seen_workspace_ids: set[str] = set()
        overrides = self.read_workspace_enabled_overrides()
        for root in self._read_roots:
            if not root.is_dir():
                continue
            for workspace_dir, manifest in self._iter_workspace_dirs(root):
                if manifest.id in seen_workspace_ids:
                    continue
                seen_workspace_ids.add(manifest.id)
                workspace_enabled = overrides.get(manifest.id, manifest.enabled)
                if enabled_only and not workspace_enabled:
                    continue

                pages: list[WebUIPageListItem] = []
                seen_page_ids: set[str] = set()
                for page_dir, page_id in self._iter_page_dirs(workspace_dir):
                    if page_id in seen_page_ids:
                        continue
                    page_manifest = self._read_manifest_at(page_dir, page_id)
                    if page_manifest is None:
                        continue
                    seen_page_ids.add(page_manifest.id)
                    page_enabled = page_manifest.enabled and workspace_enabled
                    if enabled_only and not page_enabled:
                        continue
                    build = self._read_build_meta_at(page_dir)
                    pages.append(
                        WebUIPageListItem(
                            id=page_manifest.id,
                            title=page_manifest.title,
                            titleEn=page_manifest.titleEn,
                            route=page_manifest.route,
                            icon=page_manifest.icon,
                            order=page_manifest.order,
                            enabled=page_enabled,
                            placement=page_manifest.placement,
                            buildHash=build.hash,
                            buildStatus=build.status,
                            workspaceId=manifest.id,
                            workspaceTitle=manifest.title,
                            workspaceTitleEn=manifest.titleEn,
                            workspaceRoute=webui_contract_workspace_route(manifest.id),
                        )
                    )
                pages.sort(key=lambda item: (item.order, item.title))
                workspaces.append(
                    WebUIWorkspaceListItem(
                        id=manifest.id,
                        version=manifest.version,
                        title=manifest.title,
                        titleEn=manifest.titleEn,
                        route=webui_contract_workspace_route(manifest.id),
                        icon=manifest.icon,
                        order=manifest.order,
                        enabled=workspace_enabled,
                        placement=manifest.placement,
                        defaultPageId=manifest.defaultPageId,
                        sections=manifest.sections,
                        pages=pages,
                        native=self._project_root is not None and root == self._project_root,
                    )
                )
        workspaces.sort(key=lambda item: (item.order, item.title))
        return workspaces

    def get_page(self, page_id: str) -> WebUIPageDetail:
        self.ensure_root()
        page_dir = self.page_dir(page_id)
        if not page_dir.is_dir():
            raise FileNotFoundError(f"page not found: {page_id}")
        manifest = self._read_manifest(page_id)
        if manifest is None:
            raise FileNotFoundError(f"manifest missing for page: {page_id}")
        build = self._read_build_meta(page_id)
        source_files = sorted(
            str(path.relative_to(page_dir)).replace("\\", "/")
            for path in page_dir.rglob("*")
            if path.is_file() and "dist/" not in str(path.relative_to(page_dir)).replace("\\", "/")
        )
        return WebUIPageDetail(manifest=manifest, build=build, sourceFiles=source_files)

    def create_page(
        self,
        *,
        page_id: str,
        title: str,
        icon: str = "LayoutDashboard",
        order: int = 100,
    ) -> WebUIPageDetail:
        page_id = self.validate_page_id(page_id)
        if self.page_exists(page_id):
            raise FileExistsError(f"page already exists: {page_id}")
        page_dir = self._page_dir_in_root(self._root, page_id)

        now_ms = int(time.time() * 1000)
        manifest = WebUIPageManifest(
            id=page_id,
            title=title.strip() or page_id,
            route=webui_contract_page_route(page_id),
            icon=icon,
            order=order,
            enabled=True,
            placement="home.after",
            entry="src/index.tsx",
            updatedAt=now_ms,
        )

        page_dir.mkdir(parents=True, exist_ok=False)
        (page_dir / "src").mkdir(parents=True, exist_ok=True)
        (page_dir / "api").mkdir(parents=True, exist_ok=True)
        (page_dir / "assets").mkdir(parents=True, exist_ok=True)
        (page_dir / "dist").mkdir(parents=True, exist_ok=True)

        self._write_manifest(page_id, manifest)
        self._write_source_file(page_id, "src/Page.tsx", _default_page_tsx(manifest.title))
        self._write_source_file(page_id, "src/index.tsx", _DEFAULT_INDEX_TSX)
        self._write_build_meta(
            page_id,
            WebUIPageBuildMeta(status="idle", hash="", builtAt=0, error=None),
        )
        log.info("webui_pages.created", {"pageId": page_id})
        return self.get_page(page_id)

    def save_manifest(self, page_id: str, manifest_data: dict[str, Any]) -> WebUIPageManifest:
        page_id = self.validate_page_id(page_id)
        existing = self._read_manifest(page_id)
        if existing is None:
            raise FileNotFoundError(f"page not found: {page_id}")

        merged = existing.model_dump()
        merged.update(manifest_data)
        merged["id"] = page_id
        merged["route"] = webui_contract_page_route(page_id)
        merged["updatedAt"] = int(time.time() * 1000)
        manifest = WebUIPageManifest.model_validate(merged)
        self._write_manifest(page_id, manifest)
        return manifest

    def save_source_file(self, page_id: str, relative_path: str, content: str) -> None:
        rel = self._assert_writable_relative(relative_path)
        rel_str = str(rel).replace("\\", "/")
        if rel_str.startswith("api/"):
            allowed_suffixes = _API_SUFFIXES
        else:
            allowed_suffixes = _SOURCE_SUFFIXES
        if rel.suffix not in allowed_suffixes:
            raise ValueError("unsupported source file type")
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_SOURCE_FILE_BYTES:
            raise ValueError("source file is too large")
        self._write_source_file(page_id, rel_str, content)

    def read_source_file(self, page_id: str, relative_path: str) -> str:
        self.ensure_root()
        rel = self._assert_writable_relative(relative_path)
        path = self.page_dir(page_id) / rel
        if not path.is_file():
            raise FileNotFoundError(relative_path)
        return path.read_text(encoding="utf-8")

    def bundle_path(self, page_id: str) -> Path:
        self.ensure_root()
        return self.page_dir(page_id) / "dist" / "page.js"

    def asset_path(self, page_id: str, relative_path: str) -> Path:
        self.ensure_root()
        rel = relative_path.replace("\\", "/").lstrip("/")
        if ".." in rel.split("/"):
            raise ValueError("path traversal is not allowed")
        path = (self.page_dir(page_id) / "assets" / rel).resolve()
        assets_root = (self.page_dir(page_id) / "assets").resolve()
        try:
            path.relative_to(assets_root)
        except ValueError:
            raise ValueError("invalid asset path")
        return path

    def write_build_meta(self, page_id: str, meta: WebUIPageBuildMeta) -> None:
        self._write_build_meta(page_id, meta)

    def read_build_meta(self, page_id: str) -> WebUIPageBuildMeta:
        return self._read_build_meta(page_id)

    def routes_path(self, page_id: str) -> Path:
        self.ensure_root()
        return self.page_dir(page_id) / "api" / "routes.yaml"

    def api_handlers_path(self, page_id: str) -> Path:
        self.ensure_root()
        return self.page_dir(page_id) / "api" / "handlers.py"

    def read_api_routes(self, page_id: str) -> Optional[str]:
        path = self.routes_path(page_id)
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def write_api_meta(self, page_id: str, meta: WebUIPageApiMeta) -> None:
        path = self._api_meta_path(page_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(meta.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def read_api_meta(self, page_id: str) -> WebUIPageApiMeta:
        path = self._api_meta_path(page_id)
        if not path.is_file():
            return WebUIPageApiMeta()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return WebUIPageApiMeta.model_validate(raw)
        except Exception:
            return WebUIPageApiMeta()

    def _manifest_path(self, page_id: str) -> Path:
        return self.page_dir(page_id) / "manifest.json"

    def _build_meta_path(self, page_id: str) -> Path:
        return self.page_dir(page_id) / "dist" / "meta.json"

    def _api_meta_path(self, page_id: str) -> Path:
        return self.page_dir(page_id) / "dist" / "api-meta.json"

    def _read_manifest(self, page_id: str) -> Optional[WebUIPageManifest]:
        return self._read_manifest_at(self.page_dir(page_id), page_id)

    def read_page_manifest(self, page_id: str) -> tuple[Path, Optional[WebUIPageManifest]]:
        """The page's directory and its manifest (None when missing or invalid), found once and read only.

        Unlike get_page this creates nothing and does not list the page's files.
        """
        page_dir = self.page_dir(page_id)
        return page_dir, self._read_manifest_at(page_dir, page_id)

    def _read_manifest_at(self, page_dir: Path, page_id: str) -> Optional[WebUIPageManifest]:
        if not (page_dir / "manifest.json").is_file():
            return None
        try:
            return self.parse_page_manifest(page_dir, page_id)
        except Exception as exc:
            log.warning("webui_pages.manifest.invalid", {"pageId": page_id, "error": str(exc)})
            return None

    @staticmethod
    def parse_page_manifest(page_dir: Path, page_id: str) -> WebUIPageManifest:
        """The page's manifest as it is served; raises when there is none or it cannot be read."""
        raw = json.loads((page_dir / "manifest.json").read_text(encoding="utf-8"))
        manifest = WebUIPageManifest.model_validate(raw)
        expected_route = webui_contract_page_route(page_id)
        if manifest.id != page_id or manifest.route != expected_route:
            return manifest.model_copy(update={"id": page_id, "route": expected_route})
        return manifest

    def _write_manifest(self, page_id: str, manifest: WebUIPageManifest) -> None:
        self._write_manifest_at(self.writable_page_dir(page_id), manifest)

    def _read_build_meta(self, page_id: str) -> WebUIPageBuildMeta:
        return self._read_build_meta_at(self.page_dir(page_id))

    @staticmethod
    def _read_build_meta_at(page_dir: Path) -> WebUIPageBuildMeta:
        path = page_dir / "dist" / "meta.json"
        if not path.is_file():
            return WebUIPageBuildMeta()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return WebUIPageBuildMeta.model_validate(raw)
        except Exception:
            return WebUIPageBuildMeta()

    def _write_build_meta(self, page_id: str, meta: WebUIPageBuildMeta) -> None:
        self._write_build_meta_at(self.writable_page_dir(page_id), meta)

    @staticmethod
    def _write_manifest_at(page_dir: Path, manifest: WebUIPageManifest) -> None:
        path = page_dir / "manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _write_build_meta_at(page_dir: Path, meta: WebUIPageBuildMeta) -> None:
        path = page_dir / "dist" / "meta.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_source_file(self, page_id: str, relative_path: str, content: str) -> None:
        rel = self._assert_writable_relative(relative_path)
        target = self.writable_page_dir(page_id) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def _migrate_legacy_pages(self) -> None:
        if self._legacy_migration_done:
            return
        self._legacy_migration_done = True
        legacy_root = self._legacy_root
        if legacy_root is None or not legacy_root.is_dir() or legacy_root == self._root:
            return

        for child in sorted(legacy_root.iterdir()):
            if not child.is_dir():
                continue
            try:
                page_id = self.validate_page_id(child.name)
                target = self._page_dir_in_root(self._root, page_id)
            except ValueError:
                continue
            if target.exists() or self._find_page_dir_in_root(self._root, page_id) is not None:
                continue
            try:
                shutil.copytree(child, target)
                ensure_owner_writable(target)
                self._normalize_migrated_page(target, page_id)
                log.info("webui_pages.legacy_migrated", {"pageId": page_id, "source": str(child), "target": str(target)})
            except Exception as exc:
                log.warning("webui_pages.legacy_migration_failed", {"pageId": child.name, "error": str(exc)})

    def _normalize_migrated_page(self, page_dir: Path, page_id: str) -> None:
        manifest_path = page_dir / "manifest.json"
        if manifest_path.is_file():
            try:
                raw = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest = WebUIPageManifest.model_validate(raw).model_copy(
                    update={
                        "id": page_id,
                        "route": webui_contract_page_route(page_id),
                        "updatedAt": int(time.time() * 1000),
                    }
                )
                self._write_manifest_at(page_dir, manifest)
            except Exception as exc:
                log.warning("webui_pages.legacy_manifest_normalize_failed", {"pageId": page_id, "error": str(exc)})

        replacements = {
            LEGACY_WEBUI_PAGE_SDK_IMPORT: WEBUI_CONTRACT_SDK_IMPORT,
            LEGACY_WEBUI_PAGE_SDK_GLOBAL: WEBUI_CONTRACT_SDK_GLOBAL,
            f"{LEGACY_WEBUI_PAGE_ROUTE_PREFIX}/": f"{WEBUI_CONTRACT_ROUTE_PREFIX}/",
            "/api/user-defined-pages/": "/api/contracts/webui/pages/",
        }
        for path in page_dir.rglob("*"):
            if not path.is_file() or path.suffix not in _MIGRATION_TEXT_SUFFIXES:
                continue
            rel = str(path.relative_to(page_dir)).replace("\\", "/")
            if not (rel.startswith("src/") or rel.startswith("api/") or rel == "dist/page.js"):
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            updated = content
            for old, new in replacements.items():
                updated = updated.replace(old, new)
            if updated != content:
                path.write_text(updated, encoding="utf-8")

        self._write_build_meta_at(page_dir, WebUIPageBuildMeta(status="idle", hash="", builtAt=0, error=None))

    @staticmethod
    def _dedupe_roots(*roots: Optional[Path]) -> tuple[Path, ...]:
        result: list[Path] = []
        seen: set[Path] = set()
        for root in roots:
            if root is None:
                continue
            resolved = root.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            result.append(resolved)
        return tuple(result)

    def _find_page_dir(self, page_id: str) -> Optional[Path]:
        for root in self._read_roots:
            page_dir = self._find_page_dir_in_root(root, page_id)
            if page_dir is not None:
                return page_dir
        return None

    def _find_page_dir_in_root(self, root: Path, page_id: str) -> Optional[Path]:
        candidate = self._page_dir_in_root(root, page_id)
        if candidate.is_dir():
            return candidate
        if not root.is_dir():
            return None
        for page_dir, manifest_page_id in self._iter_page_dirs(root):
            if manifest_page_id == page_id:
                return page_dir
        return None

    def page_id_for_path(self, path: Path) -> Optional[str]:
        resolved_path = path.resolve(strict=False)
        for root in self._read_roots:
            if not root.is_dir():
                continue
            resolved_root = root.resolve()
            try:
                resolved_path.relative_to(resolved_root)
            except ValueError:
                continue

            probe = resolved_path if resolved_path.is_dir() else resolved_path.parent
            while True:
                try:
                    probe.relative_to(resolved_root)
                except ValueError:
                    break
                page_id = self._manifest_page_id_at(probe / "manifest.json")
                if page_id is not None:
                    return page_id
                if probe == resolved_root:
                    break
                probe = probe.parent
        return None

    def workspace_id_for_path(self, path: Path) -> Optional[str]:
        resolved_path = path.resolve(strict=False)
        for root in self._read_roots:
            if not root.is_dir():
                continue
            resolved_root = root.resolve()
            try:
                resolved_path.relative_to(resolved_root)
            except ValueError:
                continue

            probe = resolved_path if resolved_path.is_dir() else resolved_path.parent
            while True:
                try:
                    probe.relative_to(resolved_root)
                except ValueError:
                    break
                manifest = self._read_workspace_manifest_at(probe)
                if manifest is not None:
                    return manifest.id
                if probe == resolved_root:
                    break
                probe = probe.parent
        return None

    def _iter_page_manifests(self, root: Path) -> list[Path]:
        return [
            manifest_path
            for manifest_path in sorted(
                root.rglob("manifest.json"),
                key=lambda path: (len(path.relative_to(root).parts), str(path.relative_to(root))),
            )
            if manifest_path.parent != root and not self._is_hidden_relative(manifest_path.parent, root)
        ]

    def _iter_page_dirs(self, root: Path) -> list[tuple[Path, str]]:
        page_dirs: list[tuple[Path, str]] = []
        for manifest_path in self._iter_page_manifests(root):
            page_id = self._manifest_page_id_at(manifest_path)
            if page_id is None:
                continue
            page_dirs.append((manifest_path.parent, page_id))
        return page_dirs

    def _manifest_page_id_at(self, manifest_path: Path) -> Optional[str]:
        if not manifest_path.is_file():
            return None
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            return self.validate_page_id(str(raw.get("id", "")))
        except Exception:
            return None

    def _iter_workspace_dirs(self, root: Path) -> list[tuple[Path, WebUIWorkspaceManifest]]:
        workspaces: list[tuple[Path, WebUIWorkspaceManifest]] = []
        for manifest_path in sorted(
            root.rglob(WORKSPACE_MANIFEST_FILE),
            key=lambda path: (len(path.relative_to(root).parts), str(path.relative_to(root))),
        ):
            workspace_dir = manifest_path.parent
            if workspace_dir == root:
                continue
            if self._is_hidden_relative(workspace_dir, root):
                continue
            manifest = self._read_workspace_manifest_at(workspace_dir)
            if manifest is None:
                continue
            workspaces.append((workspace_dir, manifest))
        return workspaces

    def _workspace_for_page_dir(self, root: Path, page_dir: Path) -> Optional[WebUIWorkspaceManifest]:
        resolved_root = root.resolve()
        probe = page_dir.resolve().parent
        while True:
            try:
                probe.relative_to(resolved_root)
            except ValueError:
                return None
            manifest = self._read_workspace_manifest_at(probe)
            if manifest is not None:
                return manifest
            if probe == resolved_root:
                return None
            probe = probe.parent

    def _read_workspace_manifest_at(self, workspace_dir: Path) -> Optional[WebUIWorkspaceManifest]:
        path = workspace_dir / WORKSPACE_MANIFEST_FILE
        if not path.is_file():
            return None
        try:
            return self.parse_workspace_manifest(workspace_dir)
        except Exception as exc:
            log.warning("webui_pages.workspace_manifest.invalid", {"path": str(path), "error": str(exc)})
            return None

    @classmethod
    def parse_workspace_manifest(cls, workspace_dir: Path) -> WebUIWorkspaceManifest:
        """The workspace's manifest as it is listed; raises when there is none or it cannot be read."""
        raw = json.loads((workspace_dir / WORKSPACE_MANIFEST_FILE).read_text(encoding="utf-8"))
        manifest = WebUIWorkspaceManifest.model_validate(raw)
        workspace_id = cls.validate_workspace_id(manifest.id)
        default_page_id = cls.validate_page_id(manifest.defaultPageId) if manifest.defaultPageId else None
        sections = []
        sections_changed = False
        for section in manifest.sections:
            section_id = cls.validate_workspace_id(section.id)
            page_ids = []
            for page_id in section.pageIds:
                normalized_page_id = cls.validate_page_id(page_id)
                if normalized_page_id not in page_ids:
                    page_ids.append(normalized_page_id)
            section_default_page_id = cls.validate_page_id(section.defaultPageId) if section.defaultPageId else None
            if section_default_page_id and section_default_page_id not in page_ids:
                page_ids.insert(0, section_default_page_id)
            updated_section = section.model_copy(
                update={
                    "id": section_id,
                    "pageIds": page_ids,
                    "defaultPageId": section_default_page_id,
                }
            )
            sections.append(updated_section)
            sections_changed = sections_changed or updated_section != section
        if manifest.id != workspace_id or manifest.defaultPageId != default_page_id or sections_changed:
            return manifest.model_copy(update={"id": workspace_id, "defaultPageId": default_page_id, "sections": sections})
        return manifest

    @classmethod
    def read_workspace_package(cls, package: Path) -> WebUIWorkspacePackage:
        """Read a page package with a workspace; raises when its workspace.json is absent or cannot be read."""
        package = package.resolve()
        workspace = cls.parse_workspace_manifest(package)
        store = cls(root=package, project_root=None, legacy_root=None)
        pages: dict[str, Path] = {}
        broken: dict[str, Exception] = {}
        # Folders of pages that are never found (no usable id), by the page they are named after.
        strays: dict[str, Path] = {}
        for manifest_path in store._iter_page_manifests(package):
            page_id = store._manifest_page_id_at(manifest_path)
            if page_id is None:
                strays.setdefault(manifest_path.parent.name.lower().replace("_", "-"), manifest_path)
            elif page_id not in pages:
                try:
                    cls.parse_page_manifest(manifest_path.parent, page_id)
                    if store._find_page_dir_in_root(package, page_id) != manifest_path.parent:
                        raise WebUIPageFolderTaken(f"another folder is named {page_id!r}")
                except Exception as exc:
                    broken.setdefault(page_id, exc)
                else:
                    pages[page_id] = manifest_path.parent
        named = [page_id for section in workspace.sections for page_id in section.pageIds]
        if workspace.defaultPageId:
            named.append(workspace.defaultPageId)
        unreadable: dict[str, Exception] = {}
        missing: list[str] = []
        for page_id in dict.fromkeys(named):
            if page_id in pages:
                continue
            if page_id in broken:
                unreadable[page_id] = broken[page_id]
            elif page_id in strays:
                unreadable[page_id] = cls._stray_page_problem(strays[page_id], page_id)
            else:
                missing.append(page_id)
        return WebUIWorkspacePackage(workspace=workspace, pages=pages, unreadable=unreadable, missing=missing)

    @staticmethod
    def _stray_page_problem(manifest_path: Path, page_id: str) -> Exception:
        """Why the page a folder is named after is not found by its id."""
        try:
            found = WebUIPageManifest.model_validate(json.loads(manifest_path.read_text(encoding="utf-8"))).id
        except Exception as exc:
            return exc
        return WebUIPageIdMismatch(page_id, found)

    def workspace_dir(self, workspace_id: str) -> Optional[Path]:
        """The folder of the workspace listed under that id, or None (reads only)."""
        for root in self._read_roots:
            if not root.is_dir():
                continue
            for workspace_dir, manifest in self._iter_workspace_dirs(root):
                if manifest.id == workspace_id:
                    return workspace_dir
        return None

    def _page_dir_in_root(self, root: Path, page_id: str) -> Path:
        page_path = (root / page_id).resolve()
        self._assert_inside_root(page_path, root)
        return page_path

    @staticmethod
    def _is_hidden_relative(path: Path, root: Path) -> bool:
        """True when *path* lives under a dot-prefixed dir relative to *root*.

        The Hub installer stages WebUI packages into sibling scratch dirs
        named ``.<plugin>.<rand>`` / ``.<plugin>.bak`` inside this very root
        before the atomic swap. On Windows that swap can fail (WinError 5)
        while the page watcher holds the tree open, leaving those dot-dirs
        behind. Scans must skip them so half-written or stale copies never
        surface as real pages (and duplicate the live ones).
        """
        try:
            rel = path.relative_to(root)
        except ValueError:
            return False
        return any(part.startswith(".") for part in rel.parts)

    @staticmethod
    def _assert_inside_root(path: Path, root: Path) -> None:
        try:
            path.relative_to(root)
        except ValueError:
            raise ValueError("invalid page path")
