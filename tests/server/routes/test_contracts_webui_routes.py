import io
import json
import zipfile
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from flocks.server.app import app
from flocks.server.auth import require_admin
from flocks.server.routes import webui as webui_routes
from flocks.contracts.webui.builder import WebUIPageBuilder
from flocks.contracts.webui.models import WebUIPageBuildMeta
from flocks.contracts.webui.store import WebUIPagesStore


def _make_page_archive(page_id: str, manifest: dict, extra_files: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    files = {
        "manifest.json": json.dumps(manifest),
        "src/index.tsx": "export default function Page(){return <div>ok</div>;}",
    }
    if extra_files:
        files.update(extra_files)
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for relative_path, content in files.items():
            zf.writestr(f"{page_id}/{relative_path}", content)
    return buffer.getvalue()


@pytest.fixture
def webui_pages_env(tmp_path, monkeypatch):
    root = tmp_path / "webui_pages"
    monkeypatch.setenv("FLOCKS_CONTRACTS_WEBUI_ROOT", str(root))
    store = WebUIPagesStore()
    builder = WebUIPageBuilder(store)
    webui_routes.reset_route_dependencies(store=store, builder=builder)
    return store


@pytest.mark.asyncio
async def test_create_and_list_webui_pages(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    create_resp = await client.post(
        "/api/contracts/webui/pages",
        json={"id": "dash-1", "title": "仪表盘"},
    )
    assert create_resp.status_code == 201, create_resp.text
    data = create_resp.json()
    assert data["manifest"]["id"] == "dash-1"

    list_resp = await client.get("/api/contracts/webui/pages", params={"enabledOnly": True})
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 1
    assert items[0]["title"] == "仪表盘"
    assert items[0]["route"] == "/contracts/webui/dash-1"


def _write_workspace(root, workspace_id: str, title: str, placement: str, pages: list[tuple[str, str, str, int]]):
    workspace_dir = root / workspace_id
    workspace_dir.mkdir(parents=True, exist_ok=True)
    (workspace_dir / "workspace.json").write_text(
        json.dumps(
            {
                "id": workspace_id,
                "title": title,
                "icon": "ShieldCheck",
                "order": 10,
                "enabled": True,
                "placement": placement,
                "defaultPageId": pages[0][0],
                "sections": [
                    {
                        "id": "operations",
                        "label": "调查列表",
                        "pageIds": [page_id for page_id, *_ in pages],
                        "defaultPageId": pages[0][0],
                        "contentPadding": "comfortable",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    for page_id, page_dir_name, page_title, order in pages:
        page_dir = workspace_dir / page_dir_name
        (page_dir / "src").mkdir(parents=True, exist_ok=True)
        (page_dir / "dist").mkdir(parents=True, exist_ok=True)
        (page_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": page_id,
                    "title": page_title,
                    "route": f"/contracts/webui/{page_id}",
                    "icon": "LayoutDashboard",
                    "order": order,
                    "enabled": True,
                    "placement": "home.after",
                    "entry": "src/index.tsx",
                    "updatedAt": 0,
                }
            ),
            encoding="utf-8",
        )


@pytest.mark.asyncio
async def test_list_webui_workspaces_returns_grouped_pages(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    _write_workspace(
        webui_pages_env.root,
        "scene_workspace",
        "场景工作区",
        "sceneWorkspace",
        [("ops-overview", "ops_overview", "运营总览", 10), ("investigation-list", "investigation_list", "调查列表", 20)],
    )

    from types import SimpleNamespace

    from flocks.hub.scenes import service as scene_service

    async def installed_suite(suite_id):
        # The suite is installed in full: the scene manager opens its workspace.
        return SimpleNamespace(installed=True, state="installed", workspaceId=None) if suite_id == "scene-suite" else None

    with patch.object(webui_routes, "scene_suite_workspace_owners", return_value={"scene_workspace": "scene-suite"}), \
            patch.object(scene_service, "_gate_entry", installed_suite):
        resp = await client.get("/api/contracts/webui/workspaces", params={"enabledOnly": True})

    assert resp.status_code == 200
    assert resp.json() == [
        {
            "id": "scene_workspace",
            "version": "0.0.0",
            "title": "场景工作区",
            "titleEn": None,
            "route": "/contracts/webui/workspaces/scene_workspace",
            "icon": "ShieldCheck",
            "order": 10,
            "enabled": True,
            "placement": "sceneWorkspace",
            "defaultPageId": "ops-overview",
            "sections": [
                {
                    "id": "operations",
                    "label": "调查列表",
                    "labelEn": None,
                    "query": {},
                    "pageIds": ["ops-overview", "investigation-list"],
                    "defaultPageId": "ops-overview",
                    "contentPadding": "comfortable",
                    "themeOverride": None,
                    "flat": False,
                    "icon": None,
                }
            ],
            "pages": [
                {
                    "id": "ops-overview",
                    "title": "运营总览",
                    "titleEn": None,
                    "route": "/contracts/webui/ops-overview",
                    "icon": "LayoutDashboard",
                    "order": 10,
                    "enabled": True,
                    "placement": "home.after",
                    "buildHash": "",
                    "buildStatus": "idle",
                    "workspaceId": "scene_workspace",
                    "workspaceTitle": "场景工作区",
                    "workspaceTitleEn": None,
                    "workspaceRoute": "/contracts/webui/workspaces/scene_workspace",
                },
                {
                    "id": "investigation-list",
                    "title": "调查列表",
                    "titleEn": None,
                    "route": "/contracts/webui/investigation-list",
                    "icon": "LayoutDashboard",
                    "order": 20,
                    "enabled": True,
                    "placement": "home.after",
                    "buildHash": "",
                    "buildStatus": "idle",
                    "workspaceId": "scene_workspace",
                    "workspaceTitle": "场景工作区",
                    "workspaceTitleEn": None,
                    "workspaceRoute": "/contracts/webui/workspaces/scene_workspace",
                },
            ],
            "suiteId": "scene-suite",
            "native": False,
            "locked": False,
            "lockReason": None,
            # A suite installed before scene instances existed keeps its header tab.
            "navPlacement": "top",
        }
    ]


@pytest.mark.asyncio
async def test_list_webui_workspaces_hides_scene_workspaces_without_a_suite(
    client: AsyncClient, webui_pages_env: WebUIPagesStore
):
    """A scene directory left behind by another build has no suite in this
    catalog (and no backend here): it must not become a navigation entry.
    Workbench workspaces are not scenes and are kept as they are."""
    _write_workspace(
        webui_pages_env.root, "soc_ui", "SOC 工作区", "sceneWorkspace", [("soc-overview", "soc_overview", "SOC 总览", 10)]
    )
    _write_workspace(
        webui_pages_env.root,
        "code_security",
        "代码审计",
        "sceneWorkspace",
        [("code-security-workspace", "code_security_workspace", "代码审计首页", 10)],
    )
    _write_workspace(
        webui_pages_env.root, "bench_ui", "工作台页面", "aiWorkbench", [("bench-page", "bench_page", "工作台页", 10)]
    )

    with patch.object(webui_routes, "scene_suite_workspace_owners", return_value={"soc_ui": "soc-workspace"}):
        resp = await client.get("/api/contracts/webui/workspaces")

    assert resp.status_code == 200
    assert sorted((item["id"], item["suiteId"]) for item in resp.json()) == [
        ("bench_ui", None),
        ("soc_ui", "soc-workspace"),
    ]

    # The catalog being unreadable must not hide every scene.
    with patch.object(webui_routes, "scene_suite_workspace_owners", side_effect=RuntimeError("hub down")):
        fallback = await client.get("/api/contracts/webui/workspaces")

    assert fallback.status_code == 200
    assert sorted(item["id"] for item in fallback.json()) == ["bench_ui", "code_security", "soc_ui"]


@pytest.mark.asyncio
async def test_list_webui_workspaces_keeps_project_scenes_without_a_suite(
    client: AsyncClient, tmp_path, monkeypatch
):
    """A scene checked into the project root is development work, not a leftover:
    it stays reachable even though no suite in the catalog references it."""
    user_root = tmp_path / "user_webui"
    project_root = tmp_path / "project_webui"
    monkeypatch.setenv("FLOCKS_CONTRACTS_WEBUI_ROOT", str(user_root))
    store = WebUIPagesStore(root=user_root, project_root=project_root)
    webui_routes.reset_route_dependencies(store=store, builder=WebUIPageBuilder(store))
    _write_workspace(project_root, "draft_scene", "开发中的场景", "sceneWorkspace", [("draft-page", "draft_page", "草稿页", 10)])
    _write_workspace(user_root, "leftover_scene", "残留场景", "sceneWorkspace", [("left-page", "left_page", "残留页", 10)])

    with patch.object(webui_routes, "scene_suite_workspace_owners", return_value={}):
        resp = await client.get("/api/contracts/webui/workspaces")

    assert resp.status_code == 200
    assert [(item["id"], item["native"], item["suiteId"]) for item in resp.json()] == [("draft_scene", True, None)]


@pytest.mark.asyncio
async def test_legacy_user_defined_pages_api_alias_uses_contract_routes(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
):
    create_resp = await client.post(
        "/api/user-defined-pages",
        json={"id": "legacy-dash", "title": "旧页面"},
    )
    assert create_resp.status_code == 201, create_resp.text
    assert create_resp.json()["manifest"]["route"] == "/contracts/webui/legacy-dash"

    list_resp = await client.get("/api/user-defined-pages", params={"enabledOnly": True})
    assert list_resp.status_code == 200
    assert list_resp.json()[0]["route"] == "/contracts/webui/legacy-dash"


@pytest.mark.asyncio
async def test_legacy_user_defined_pages_runtime_aliases(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
):
    create_resp = await client.post(
        "/api/user-defined-pages",
        json={"id": "legacy-runtime", "title": "旧运行时"},
    )
    assert create_resp.status_code == 201, create_resp.text

    bundle_path = webui_pages_env.bundle_path("legacy-runtime")
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.write_text("export default function Page(){return null;}", encoding="utf-8")
    webui_pages_env.write_build_meta(
        "legacy-runtime",
        WebUIPageBuildMeta(status="ready", hash="legacy-hash", builtAt=1),
    )
    bundle_resp = await client.get("/api/user-defined-pages/legacy-runtime/bundle.js")
    assert bundle_resp.status_code == 200
    assert "application/javascript" in bundle_resp.headers.get("content-type", "")

    asset_path = webui_pages_env.asset_path("legacy-runtime", "logo.txt")
    asset_path.parent.mkdir(parents=True, exist_ok=True)
    asset_path.write_text("asset-ok", encoding="utf-8")
    asset_resp = await client.get("/api/user-defined-pages/legacy-runtime/assets/logo.txt")
    assert asset_resp.status_code == 200
    assert asset_resp.text == "asset-ok"

    webui_pages_env.save_source_file(
        "legacy-runtime",
        "api/routes.yaml",
        "routes:\n  - method: GET\n    path: /stats\n    handler: handlers.get_stats\n",
    )
    webui_pages_env.save_source_file(
        "legacy-runtime",
        "api/handlers.py",
        "def get_stats(ctx, request):\n    return {'ok': True}\n",
    )
    list_api_resp = await client.get("/api/user-defined-pages/legacy-runtime/api")
    assert list_api_resp.status_code == 200
    assert list_api_resp.json()[0]["path"] == "/stats"
    reload_resp = await client.post("/api/user-defined-pages/legacy-runtime/api/reload")
    assert reload_resp.status_code == 200
    dispatch_resp = await client.get("/api/user-defined-pages/legacy-runtime/api/stats")
    assert dispatch_resp.status_code == 200
    assert dispatch_resp.json()["ok"] is True

    export_resp = await client.get("/api/user-defined-pages/legacy-runtime/export")
    assert export_resp.status_code == 200
    assert export_resp.headers.get("content-type", "").startswith("application/zip")

    archive = _make_page_archive(
        "legacy-imported",
        {
            "id": "legacy-imported",
            "title": "旧导入",
            "route": "/user-defined-pages/legacy-imported",
            "icon": "LayoutDashboard",
            "order": 10,
            "enabled": True,
            "placement": "home.after",
            "entry": "src/index.tsx",
            "updatedAt": 1,
        },
    )
    import_resp = await client.post(
        "/api/user-defined-pages/import",
        files={"file": ("legacy-imported.zip", archive, "application/zip")},
    )
    assert import_resp.status_code == 200, import_resp.text
    assert import_resp.json()["manifest"]["route"] == "/contracts/webui/legacy-imported"


@pytest.mark.asyncio
async def test_save_source_triggers_build_and_event(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    await client.post("/api/contracts/webui/pages", json={"id": "live-page", "title": "实时页"})
    source = webui_pages_env.read_source_file("live-page", "src/Page.tsx")

    with patch("flocks.server.routes.webui._builder.build") as build_mock:
        build_mock.return_value = WebUIPageBuildMeta(
            status="ready",
            hash="abc123",
            builtAt=1,
            error=None,
        )
        with patch("flocks.server.routes.webui.publish_event", new_callable=AsyncMock) as publish_mock:
            save_resp = await client.put(
                "/api/contracts/webui/pages/live-page",
                json={"sourcePath": "src/Page.tsx", "sourceContent": source},
            )

    assert save_resp.status_code == 200, save_resp.text
    body = save_resp.json()
    assert body["build"]["status"] == "ready"
    publish_mock.assert_any_await("contracts.webui.pages.updated", {"id": "live-page", "hash": "abc123"})


@pytest.mark.asyncio
async def test_bundle_endpoint_available_after_create(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    await client.post("/api/contracts/webui/pages", json={"id": "empty-page", "title": "空页面"})
    bundle_path = webui_pages_env.bundle_path("empty-page")
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.write_text("export default function Page(){return null;}", encoding="utf-8")
    webui_pages_env.write_build_meta(
        "empty-page",
        WebUIPageBuildMeta(status="ready", hash="test-hash", builtAt=1),
    )
    bundle_resp = await client.get("/api/contracts/webui/pages/empty-page/bundle.js")
    assert bundle_resp.status_code == 200
    assert "application/javascript" in bundle_resp.headers.get("content-type", "")
    assert "content-disposition" not in bundle_resp.headers
    assert bundle_resp.text.strip()


@pytest.mark.asyncio
async def test_reject_invalid_page_id_on_create(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    resp = await client.post("/api/contracts/webui/pages", json={"id": "../bad", "title": "坏页面"})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_admin_required_for_create(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    from fastapi import HTTPException, Request

    def _deny_admin(_request: Request):
        raise HTTPException(status_code=403, detail="仅管理员可执行该操作")

    app.dependency_overrides[require_admin] = _deny_admin
    try:
        resp = await client.post("/api/contracts/webui/pages", json={"id": "denied-page", "title": "禁止"})
        assert resp.status_code == 403
    finally:
        app.dependency_overrides.pop(require_admin, None)


@pytest.mark.asyncio
async def test_admin_required_for_build_and_api_reload(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    from fastapi import HTTPException, Request

    await client.post("/api/contracts/webui/pages", json={"id": "admin-guard-page", "title": "权限页"})
    webui_pages_env.save_source_file(
        "admin-guard-page",
        "api/routes.yaml",
        "routes:\n  - method: GET\n    path: /x\n    handler: handlers.x\n",
    )
    webui_pages_env.save_source_file(
        "admin-guard-page",
        "api/handlers.py",
        "def x(ctx, request):\n    return {'ok': True}\n",
    )

    def _deny_admin(_request: Request):
        raise HTTPException(status_code=403, detail="仅管理员可执行该操作")

    app.dependency_overrides[require_admin] = _deny_admin
    try:
        build_resp = await client.post("/api/contracts/webui/pages/admin-guard-page/build")
        assert build_resp.status_code == 403

        reload_resp = await client.post("/api/contracts/webui/pages/admin-guard-page/api/reload")
        assert reload_resp.status_code == 403
    finally:
        app.dependency_overrides.pop(require_admin, None)


@pytest.mark.asyncio
async def test_page_api_routes_reload_and_dispatch(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    await client.post("/api/contracts/webui/pages", json={"id": "api-page", "title": "接口页"})
    webui_pages_env.save_source_file(
        "api-page",
        "api/routes.yaml",
        "routes:\n  - method: GET\n    path: /stats\n    handler: handlers.get_stats\n",
    )
    webui_pages_env.save_source_file(
        "api-page",
        "api/handlers.py",
        "def get_stats(ctx, request):\n    return {'ok': True}\n",
    )

    list_resp = await client.get("/api/contracts/webui/pages/api-page/api")
    assert list_resp.status_code == 200
    assert list_resp.json()[0]["path"] == "/stats"

    reload_resp = await client.post("/api/contracts/webui/pages/api-page/api/reload")
    assert reload_resp.status_code == 200
    assert reload_resp.json()["routes"][0]["handler"] == "handlers.get_stats"

    dispatch_resp = await client.get("/api/contracts/webui/pages/api-page/api/stats")
    assert dispatch_resp.status_code == 200
    assert dispatch_resp.json()["ok"] is True


@pytest.mark.asyncio
async def test_export_and_import_webui_page(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    await client.post("/api/contracts/webui/pages", json={"id": "backup-page", "title": "备份页"})
    await client.put(
        "/api/contracts/webui/pages/backup-page",
        json={"sourcePath": "src/Page.tsx", "sourceContent": "export default function Page(){return <div>backup</div>;}"},
    )

    export_resp = await client.get("/api/contracts/webui/pages/backup-page/export")
    assert export_resp.status_code == 200
    assert export_resp.headers.get("content-type", "").startswith("application/zip")

    import_resp = await client.post(
        "/api/contracts/webui/pages/import?overwrite=true",
        files={"file": ("backup-page.zip", export_resp.content, "application/zip")},
    )
    assert import_resp.status_code == 200
    assert import_resp.json()["manifest"]["id"] == "backup-page"


@pytest.mark.asyncio
async def test_import_normalizes_manifest_identity(client: AsyncClient, webui_pages_env: WebUIPagesStore):
    archive = _make_page_archive(
        "fixed-page",
        {
            "id": "wrong-page",
            "title": "导入页",
            "route": "/contracts/webui/wrong-page",
            "icon": "LayoutDashboard",
            "order": 10,
            "enabled": True,
            "placement": "home.after",
            "entry": "src/index.tsx",
            "updatedAt": 1,
        },
    )

    import_resp = await client.post(
        "/api/contracts/webui/pages/import",
        files={"file": ("fixed-page.zip", archive, "application/zip")},
    )

    assert import_resp.status_code == 200, import_resp.text
    body = import_resp.json()
    assert body["manifest"]["id"] == "fixed-page"
    assert body["manifest"]["route"] == "/contracts/webui/fixed-page"

    list_resp = await client.get("/api/contracts/webui/pages")
    assert list_resp.status_code == 200
    assert list_resp.json()[0]["id"] == "fixed-page"
    assert list_resp.json()[0]["route"] == "/contracts/webui/fixed-page"


@pytest.mark.asyncio
async def test_import_rejects_archives_with_too_many_files(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
    monkeypatch,
):
    monkeypatch.setattr(webui_routes, "MAX_IMPORT_FILES", 1)
    archive = _make_page_archive(
        "too-many",
        {
            "id": "too-many",
            "title": "过多文件",
            "route": "/contracts/webui/too-many",
            "icon": "LayoutDashboard",
            "order": 10,
            "enabled": True,
            "placement": "home.after",
            "entry": "src/index.tsx",
            "updatedAt": 1,
        },
    )

    import_resp = await client.post(
        "/api/contracts/webui/pages/import",
        files={"file": ("too-many.zip", archive, "application/zip")},
    )

    assert import_resp.status_code == 400
    assert "too many files" in import_resp.text


# INC-B9A11FE3: the page host tells a user, once per version, that a page's server code changed.


def _server_code_url(page_id: str) -> str:
    return f"/api/contracts/webui/pages/{page_id}/server-code"


@pytest.mark.asyncio
async def test_page_server_code_version_follows_every_file_under_api(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
):
    from flocks.contracts.webui.api_code import api_code_digest

    store = webui_pages_env
    store.create_page(page_id="versioned", title="版本页")
    no_api = await client.get(_server_code_url("versioned"))
    assert no_api.status_code == 200, no_api.text
    assert no_api.json() == {"pageId": "versioned", "codeSha256": None}

    store.save_source_file(
        "versioned", "api/routes.yaml",
        "routes:\n  - method: GET\n    path: /ping\n    handler: handlers.ping\n",
    )
    store.save_source_file("versioned", "api/handlers.py", "def ping(ctx, request):\n    return {'ok': True}\n")
    first = (await client.get(_server_code_url("versioned"))).json()["codeSha256"]
    assert first == api_code_digest(store.routes_path("versioned").parent)
    assert (await client.get(_server_code_url("Versioned"))).json() == {"pageId": "versioned", "codeSha256": first}

    # Any file under api/ is server code: the same digest a policy over page code is asked about.
    store.save_source_file("versioned", "api/helper.py", "X = 1\n")
    second = (await client.get(_server_code_url("versioned"))).json()["codeSha256"]
    assert second != first
    assert second == api_code_digest(store.routes_path("versioned").parent)
    # Front-end source is not server code.
    store.save_source_file("versioned", "src/index.tsx", "export default function Page(){return <div>v2</div>;}")
    assert (await client.get(_server_code_url("versioned"))).json()["codeSha256"] == second


@pytest.mark.asyncio
async def test_page_server_code_version_tells_missing_bad_and_unreadable_pages_apart(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
    monkeypatch,
):
    missing = await client.get(_server_code_url("no-such-page"))
    assert missing.status_code == 404
    assert missing.json() == {"error": "HTTPException", "message": "page not found: no-such-page"}
    bad = await client.get(_server_code_url("bad_id!"))
    assert bad.status_code == 400
    assert bad.json()["error"] == "HTTPException" and "invalid page id" in bad.json()["message"]

    # A leftover directory without a manifest, or with one that does not parse, is no page,
    # as for the detail route; nothing is recorded for it.
    store = webui_pages_env
    store.create_page(page_id="leftover", title="残留")
    (store.page_dir("leftover") / "manifest.json").unlink()
    store.create_page(page_id="broken", title="坏清单")
    (store.page_dir("broken") / "manifest.json").write_text("{not json", encoding="utf-8")
    for page_id in ("leftover", "broken"):
        assert (await client.get(f"/api/contracts/webui/pages/{page_id}")).status_code == 404
        assert (await client.get(_server_code_url(page_id))).status_code == 404
        assert (await client.post(_server_code_url(page_id) + "/seen")).status_code == 404

    # Files that cannot be read are not "no server code": nothing is answered for them.
    store.create_page(page_id="unreadable", title="读不了")
    store.save_source_file("unreadable", "api/routes.yaml", "routes: []\n")

    def _denied(*_args, **_kwargs):
        raise PermissionError("denied")

    digest = webui_routes.api_code_digest
    monkeypatch.setattr(webui_routes, "api_code_digest", _denied)
    resp = await client.get(_server_code_url("unreadable"))
    assert resp.status_code == 503, resp.text
    assert resp.json() == {"error": "HTTPException", "message": "the page's server code could not be read"}
    seen = await client.post(_server_code_url("unreadable") + "/seen")
    assert seen.status_code == 503
    monkeypatch.setattr(webui_routes, "api_code_digest", digest)
    monkeypatch.setattr(webui_routes._store, "page_dir", _denied)  # a directory that cannot be listed
    assert (await client.get(_server_code_url("unreadable"))).status_code == 503
    assert "Traceback" not in resp.text


async def _seen(client: AsyncClient, page_id: str) -> dict:
    resp = await client.post(_server_code_url(page_id) + "/seen")
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_a_user_is_told_once_per_version_of_a_pages_server_code(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
):
    store = webui_pages_env
    store.create_page(page_id="noticed", title="提示页")
    store.save_source_file("noticed", "api/routes.yaml", "routes: []\n")
    store.save_source_file("noticed", "api/handlers.py", "V = 1\n")

    first = await _seen(client, "noticed")
    assert first["updated"] is False, "a first visit only learns the version"
    v1 = first["codeSha256"]
    assert v1 and (await _seen(client, "noticed"))["updated"] is False

    store.save_source_file("noticed", "api/handlers.py", "V = 2\n")
    changed = await _seen(client, "noticed")
    assert changed["updated"] is True and changed["codeSha256"] != v1
    assert (await _seen(client, "noticed"))["updated"] is False, "told once per version"

    store.save_source_file("noticed", "api/handlers.py", "V = 1\n")
    rolled_back = await _seen(client, "noticed")
    assert rolled_back["codeSha256"] == v1 and rolled_back["updated"] is False, "a version already met is not news"


@pytest.mark.asyncio
async def test_server_code_added_to_a_page_already_opened_is_news(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
):
    store = webui_pages_env
    store.create_page(page_id="grows-api", title="后来加接口")
    assert await _seen(client, "grows-api") == {"pageId": "grows-api", "codeSha256": None, "updated": False}

    store.save_source_file("grows-api", "api/routes.yaml", "routes: []\n")
    store.save_source_file("grows-api", "api/handlers.py", "V = 1\n")
    added = await _seen(client, "grows-api")
    assert added["codeSha256"] and added["updated"] is True


@pytest.mark.asyncio
async def test_server_code_seen_is_kept_per_user_and_told_once_to_tabs_opening_together(
    webui_pages_env: WebUIPagesStore,
):
    import asyncio

    record = webui_routes._record_server_code_seen
    assert await record("usr-a", "shared", "a" * 64) is False
    assert await record("usr-b", "shared", "a" * 64) is False, "another account has its own first visit"
    assert await record("usr-a", "shared", "b" * 64) is True
    # Four tabs of one account open on a new version at once: one of them is told.
    told = await asyncio.gather(*(record("usr-b", "shared", "b" * 64) for _ in range(4)))
    assert sorted(told) == [False, False, False, True]
    # A rollback to a version met long ago is not news, however many came since.
    for n in range(30):
        assert await record("usr-c", "shared", f"{n:064x}") is (n > 0)
    assert await record("usr-c", "shared", f"{0:064x}") is False


@pytest.mark.asyncio
async def test_an_api_directory_that_cannot_be_listed_is_unreadable_not_empty(
    client: AsyncClient,
    webui_pages_env: WebUIPagesStore,
):
    """Listing the files for the digest skips a directory it cannot open; the version query does not."""
    import os
    import sys

    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("directory permissions do not stop this user from listing")
    store = webui_pages_env
    store.create_page(page_id="locked-api", title="锁住的目录")
    store.save_source_file("locked-api", "api/routes.yaml", "routes: []\n")
    store.save_source_file("locked-api", "api/lib/helper.py", "X = 1\n")
    api_dir = store.page_dir("locked-api") / "api"
    locked = api_dir / "lib"
    locked.chmod(0)
    try:
        assert (await client.get(_server_code_url("locked-api"))).status_code == 503
        assert (await client.post(_server_code_url("locked-api") + "/seen")).status_code == 503
    finally:
        locked.chmod(0o755)
    first = await _seen(client, "locked-api")
    assert first["updated"] is False, "the unreadable answers recorded nothing: this is the first visit"

    # Directories the digest does not cover (caches, hidden ones) may be unreadable: the version stands.
    for name in ("__pycache__", ".cache"):
        (api_dir / name).mkdir()
        (api_dir / name).chmod(0)
    try:
        resp = await client.get(_server_code_url("locked-api"))
        assert resp.status_code == 200 and resp.json()["codeSha256"] == first["codeSha256"]
    finally:
        for name in ("__pycache__", ".cache"):
            (api_dir / name).chmod(0o755)
