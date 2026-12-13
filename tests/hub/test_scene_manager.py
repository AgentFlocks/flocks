"""The scene manager (flocks.hub.scenes): instances, configuration, checks, groups and records.

Case list (编号 | 场景):
  SM1  listing carries the scene block: category, package order, composition, availability
  SM2  an install through the hub route starts an instance: SOC menu, on, waiting for configuration
  SM3  a suite installed before instances existed keeps its tab and counts as configured
  SM4  configuration: invalid values are refused, valid ones become a version, a secret goes
       to the secret store and is never returned, missing fields fail the check
  SM5  the check passes once everything is there; restoring an older version needs a new check
  SM6  groups are per user; a non-empty group is not deleted; members only the user's visible scenes
  SM7  only a maintainer switches a scene; switching off records the operation and keeps the config
  SM8  detail: README and CHANGELOG versions; coming-soon and locked suites have none, coming-soon
       does not install
  SM9  a policy's hidden plugins are absent from the scene listing, the catalog and every route
  SM10 an update that adds a required field waits for it; prepared values join after the update
  SM11 立即使用: a scene without a WebUI gets a session context; an unconfigured one is refused
  SM12 CHANGELOG parsing and value checks keep 0, False and chosen options as they are
  SM13 a scene without a category in its scene block takes the one of its taxonomy domain
  SM14 a refused configuration or secret request never repeats the submitted value
  SM15 a hidden plugin is left out of category counts, refresh counts, update previews (any
       spelling of its id), device templates, workspaces, pages, page access and change events
  SM16 one gate for install and update: no update before an install, an install that changes the
       version checks the configuration like an update
  SM17 the update check compares the installed version's recorded declaration with the new one:
       a retyped or removed field, or a removed declaration, refuses the update
  SM18 a secret the new version adds is filled in before the update and joins after it; a suite
       installed before instances existed gets its instance and its prepared values on update
  SM19 configuration writes and checks of one suite run one after another (no lost save)
  SM20 one install, update or uninstall per suite at a time; a repair keeps a scene switched off
  SM21 a streamed operation ends with "complete" only after its result is recorded; a failed
       commit ends with "error", an interrupted one is recorded as cancelled
  SM22 立即使用 needs a complete install; a scene workspace opens once its configuration is checked
  SM23 Rex saves only proposed values, confirmed by the user's next message exactly, once
  SM30 switching a scene on checks it again: a check failed only for being off does not keep it closed
  SM46 a suite whose WebUI workspace (or a page it lists) cannot be read is never reported installed:
       a first install leaves nothing, an update keeps the installed version
  SM47 pins are per user: until a user chooses, the scenes that had a tab keep it (at most three);
       the user pins as many as they like, only installed scenes with a WebUI; a pinned scene that
       goes leaves its place
  SM48 a first install waits for its configuration (待配置) only when something is to be filled in:
       nothing declared, no fields, or none required is checked at once and ready to use
  SM50 a scene still waiting for its configuration (待配置) that asks for nothing is checked wherever
       it is next touched (a repair, an update, the switch) and once at startup (what an earlier
       version left); being switched off does not fail that check, and one with something to fill
       in keeps waiting
  SM49 卸载并删除: a policy deletes a custom scene it lists deletable, only for a maintainer who may
       see it, once no copy is installed and no other operation runs on it; its refusal is answered
       as it said; with no policy nothing is deletable; a deleted private scene is not named
  SM51 a group order names each group once: one naming a group twice is refused (a group deleted
       meanwhile is passed over); a group an earlier version stored twice reads, and is kept, once
  SM52 the page gate (run on every request a scene page sends) reads only the suite asked about,
       read again only when a file that suite or its parts are read from moved: a part's manifest
       removed or put back in place is seen on the next request, another plugin added is not looked at
  SM53 ... also a dependency the skill page deletes (it tells the catalog nothing: it removes the
       folder and the record), and one put back as an install does
  SM54 ... also a tool part losing the last payload below its folder (folder and record kept), and
       one put back there
  SM55 a newer version that adds parts leaves the installed one incomplete: 补全安装 and the update
       both wait for the configuration the version adds (filled in on the version page), and the
       update installs the new parts with the suite
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user
from flocks.extensions import register_hub_access_policy, register_hub_root, unregister_hub_access_policy, unregister_hub_root
from flocks.hub.catalog import clear_catalog_caches
from flocks.hub.scenes import config as scene_config
from flocks.hub.scenes import meta as scene_meta
from flocks.hub.scenes.models import SceneConfigDeclaration, SceneConfigField, SceneConfigOption
from flocks.server.auth import require_admin, require_user

pytestmark = pytest.mark.asyncio

SUITE = "demo-scene"
SKILL = "demo-skill"
SOON = "soon-scene"
ADMIN = AuthUser(id="u-admin", username="admin", role="admin")
MEMBER = AuthUser(id="u-member", username="member", role="member")

DECLARATION = {
    "schemaVersion": "scene.config.v1",
    "fields": [
        {"key": "asset_source", "label": "资产来源", "type": "enum", "required": True,
         "options": [{"value": "cmdb", "label": "CMDB"}, {"value": "scan", "label": "扫描结果"}]},
        {"key": "region", "label": "区域", "type": "string", "required": True, "dependsOn": "asset_source"},
        {"key": "threshold", "label": "阈值", "type": "integer", "min": 0, "max": 100, "default": 50},
        {"key": "verbose", "label": "详细模式", "type": "boolean"},
        {"key": "api_token", "label": "接口令牌", "type": "secret", "required": True},
    ],
}

CHANGELOG = """# 版本变更

## v1.1 · 2026-10-30 · 结果依据与异常提示优化
- 扩充漏洞情报中的产品与版本条件识别
- 优化资产与组件证据关联
配置影响：兼容更新，已有配置全部保留
组成与依赖：复用已安装的 Skill

## v1.0 (2026-10-15) 首个稳定版本
- 首次发布
"""


def _manifest(plugin_type: str, plugin_id: str, version: str = "1.0.0", **extra) -> dict:
    return {
        "schemaVersion": "hub.plugin.v1", "id": plugin_id, "type": plugin_type, "name": plugin_id,
        "nameCn": f"{plugin_id} 中文", "description": f"{plugin_id} description", "version": version,
        "category": "threat-intel", "tags": ["vulnerability"], "useCases": ["vulnerability-management"],
        "trust": "official", "edition": "oss",
        "source": {"kind": "bundled", "path": f"plugins/{plugin_type}s/{plugin_id}"}, **extra,
    }


def _write_root(root: Path, *, suite_version: str = "1.0.0", declaration: dict | None = DECLARATION, inline: bool = False) -> None:
    scene = {"category": "风险与漏洞", "order": 5, "icon": "Search"}
    if inline and declaration is not None:
        # Declared in the manifest itself: the installed copy has no file for it.
        scene["config"] = declaration
    suite = _manifest(
        "component", SUITE, suite_version,
        components=[{"type": "skill", "id": SKILL}], entrypoints=["component.json"],
        scene=scene,
    )
    soon = _manifest(
        "component", SOON, components=[{"type": "skill", "id": SKILL}], entrypoints=["component.json"],
        scene={"availability": "comingSoon", "order": 6},
    )
    skill = _manifest("skill", SKILL, entrypoints=["SKILL.md"])
    for manifest in (suite, soon, skill):
        folder = root / manifest["source"]["path"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        if manifest["type"] == "component":
            (folder / "component.json").write_text(json.dumps({
                "schemaVersion": "hub.component.v1", "id": manifest["id"], "components": manifest["components"],
            }), encoding="utf-8")
    suite_dir = root / "plugins/components" / SUITE
    if declaration is not None and not inline:
        (suite_dir / "config.schema.json").write_text(json.dumps(declaration, ensure_ascii=False), encoding="utf-8")
    elif (suite_dir / "config.schema.json").exists():
        (suite_dir / "config.schema.json").unlink()
    (suite_dir / "README.md").write_text("# 示例场景\n\n## 使用方法\n1. 配置来源\n", encoding="utf-8")
    (suite_dir / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (root / "plugins/skills" / SKILL / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: demo skill for the scene tests\n---\n# demo\n", encoding="utf-8",
    )
    (root / "index.json").write_text(json.dumps({"schemaVersion": "hub.index.v1", "plugins": [
        {"id": m["id"], "type": m["type"], "name": m["name"], "nameCn": m["nameCn"], "version": m["version"],
         "category": m["category"], "tags": m["tags"], "useCases": m["useCases"], "trust": "official",
         "edition": "oss", "manifestPath": f"{m['source']['path']}/manifest.json"}
        for m in (suite, soon, skill)
    ]}, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()


@pytest.fixture(autouse=True)
def _no_operation_left_claimed():
    """A test that stops half way does not leave its scene claimed for the next one."""
    from flocks.hub.scenes import service as scene_service

    yield
    scene_service._RUNNING_OPERATIONS.clear()
    scene_service._RUNNING_RECORDS.clear()


@pytest.fixture()
def scene_root(isolated_hub_env, tmp_path):
    from flocks.storage.storage import Storage

    # The scene manager keeps its records in Storage: one database per test.
    Storage._db_path = None
    Storage._initialized = False
    root = tmp_path / "scene-hub"
    _write_root(root)
    register_hub_root("scenetest", root)
    try:
        yield root
    finally:
        unregister_hub_root("scenetest")
        clear_catalog_caches()


class _Secrets:
    def __init__(self, stored: dict[str, str]):
        self.stored = stored

    def get(self, secret_id: str):
        return self.stored.get(secret_id)

    def set(self, secret_id: str, value: str) -> None:
        self.stored[secret_id] = value

    def delete(self, secret_id: str) -> bool:
        return self.stored.pop(secret_id, None) is not None


@pytest.fixture()
def secrets(monkeypatch):
    import flocks.security.secrets as secret_module

    stored: dict[str, str] = {}
    manager = _Secrets(stored)
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: manager)  # secret-guard: allow (function name, no secret)
    return stored


def _app(user: AuthUser) -> FastAPI:
    from flocks.server.routes import hub as hub_routes
    from flocks.server.routes import hub_scenes

    app = FastAPI()
    app.include_router(hub_routes.router)
    app.include_router(hub_scenes.router)
    app.dependency_overrides[require_user] = lambda: user
    if user.role == "admin":
        app.dependency_overrides[require_admin] = lambda: user

    @app.middleware("http")
    async def act_as(request, call_next):
        token = set_current_auth_user(user)
        try:
            return await call_next(request)
        finally:
            reset_current_auth_user(token)

    return app


def _client(user: AuthUser = ADMIN) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=_app(user)), base_url="http://test")


async def _suite(client: AsyncClient, suite_id: str = SUITE) -> dict:
    response = await client.get("/hub/scene-suites")
    assert response.status_code == 200, response.text
    return next(item for item in response.json() if item["id"] == suite_id)


async def test_listing_carries_scene_block(scene_root):
    async with _client() as client:
        suite = await _suite(client)
        soon = await _suite(client, SOON)
        soc = await _suite(client, "soc-workspace")
    assert suite["category"] == "风险与漏洞"
    assert suite["packageOrder"] == 5
    assert suite["composition"] == ["Skill"]
    assert suite["hasWebui"] is False
    assert suite["installed"] is False and suite["configured"] is None
    assert suite["configDeclared"] is True
    assert soon["availability"] == "comingSoon"
    assert soc["category"] == "安全运营" and soc["hasWebui"] is True
    assert soc["composition"] == ["Workflow", "Tool", "WebUI"]
    assert suite["canMaintain"] is True


async def test_route_install_starts_instance(scene_root):
    async with _client() as client:
        response = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert response.status_code == 200, response.text
        suite = await _suite(client)
        records = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()
    assert suite["installed"] is True
    assert suite["navPlacement"] == "soc"
    assert suite["enabled"] is True
    assert suite["configState"] == "unconfigured" and suite["configured"] is False
    assert suite["installedAt"]
    assert records["items"][0]["type"] == "install" and records["items"][0]["status"] == "success"


async def test_suite_installed_without_instance_is_legacy(scene_root):
    from flocks.hub.installer import install_plugin

    await install_plugin("component", SUITE)
    async with _client() as client:
        suite = await _suite(client)
    assert suite["navPlacement"] == "top"
    assert suite["configured"] is True and suite["configState"] == "validated"


async def test_configuration_save_secret_and_check(scene_root, secrets):
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        bad = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"threshold": 101}})
        assert bad.status_code == 422 and "不能大于" in bad.text
        secret_in_chat = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"api_token": "x"}})
        assert secret_in_chat.status_code == 422
        unknown = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"nope": 1}})
        assert unknown.status_code == 422
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {
            "asset_source": "扫描结果", "threshold": 0, "verbose": False,
        }})
        assert saved.status_code == 200, saved.text
        view = saved.json()
        assert view["version"] == 1 and view["state"] == "pending"
        assert view["values"]["asset_source"] == "scan"
        assert view["values"]["threshold"] == 0 and view["values"]["verbose"] is False
        assert set(view["missing"]) == {"region", "api_token"}
        check = (await client.post(f"/hub/scene-suites/{SUITE}/validate")).json()
        assert check["ok"] is False and "区域" in check["message"]
        assert (await _suite(client))["configState"] == "failed"
        secret = await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": "s3cret"})
        assert secret.status_code == 200
        assert secret.json()["values"]["api_token"] == {"$secret": True, "set": True}
        assert "s3cret" not in secret.text
        done = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华东"}, "validate": True})
        assert done.status_code == 200
        suite = await _suite(client)
        assert suite["configured"] is True and suite["configState"] == "validated"
        # an earlier version made current again must be checked again
        restored = await client.post(f"/hub/scene-suites/{SUITE}/config/restore", json={"version": 1})
        assert restored.status_code == 200
        assert (await _suite(client))["configured"] is False
    assert secrets == {f"scene_config:{SUITE}:api_token": "s3cret"}


async def test_groups_are_per_user(scene_root):
    async with _client() as admin, _client(MEMBER) as member:
        created = (await admin.post("/hub/scene-groups", json={"name": "日常运营", "firstSuiteId": SUITE})).json()
        group_id = created["groups"][0]["id"]
        assert created["members"] == {SUITE: group_id}
        assert (await member.get("/hub/scene-groups")).json() == {"groups": [], "members": {}}
        refused = await admin.delete(f"/hub/scene-groups/{group_id}")
        assert refused.status_code == 409
        renamed = (await admin.patch(f"/hub/scene-groups/{group_id}", json={"name": "风险汇报"})).json()
        assert renamed["groups"][0]["name"] == "风险汇报"
        assert (await admin.post("/hub/scene-groups", json={"name": "风险汇报"})).status_code == 409
        moved = (await admin.put(f"/hub/scene-groups/members/{SUITE}", json={"groupId": None})).json()
        assert moved["members"] == {}
        assert (await admin.delete(f"/hub/scene-groups/{group_id}")).json()["groups"] == []
        assert (await admin.put(f"/hub/scene-groups/members/{SOON}", json={"groupId": None})).status_code == 409


async def test_group_order_names_each_group_once(scene_root):
    """SM51: an order naming a group twice is refused; a group stored twice reads, and is kept, once."""
    from flocks.hub.scenes import store as scene_store
    from flocks.storage.storage import Storage

    key = scene_store._key("groups", ADMIN.id)
    async with _client() as admin:
        daily = (await admin.post("/hub/scene-groups", json={"name": "日常运营"})).json()["groups"][0]["id"]
        report = (await admin.post("/hub/scene-groups", json={"name": "风险汇报"})).json()["groups"][1]["id"]
        stored = await Storage.get(key)
        refused = await admin.put("/hub/scene-groups/order", json={"ids": [daily, daily, report]})
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["code"] == "scene_group_order_invalid"
        assert await Storage.get(key) == stored  # nothing written, not even a copy read away later
        assert [group["id"] for group in (await admin.get("/hub/scene-groups")).json()["groups"]] == [daily, report]
        # A group deleted in another tab meanwhile is passed over, as before.
        moved = await admin.put("/hub/scene-groups/order", json={"ids": [report, "g_gone", daily]})
        assert moved.status_code == 200, moved.text
        assert [group["id"] for group in moved.json()["groups"]] == [report, daily]

        # What the order route stored before it checked this: one group twice.
        await Storage.set(key, {
            "groups": [{"id": daily, "name": "日常运营"}, {"id": report, "name": "风险汇报"}, {"id": daily, "name": "日常运营"}],
            "members": {},
        })
        assert [group["id"] for group in (await admin.get("/hub/scene-groups")).json()["groups"]] == [daily, report]
        renamed = (await admin.patch(f"/hub/scene-groups/{daily}", json={"name": "每日运营"})).json()["groups"]
        assert [(group["id"], group["name"]) for group in renamed] == [(daily, "每日运营"), (report, "风险汇报")]
        # The next change stores the group once.
        assert [group["id"] for group in (await Storage.get(key))["groups"]] == [daily, report]


async def test_switch_needs_maintainer_and_is_recorded(scene_root, secrets):
    async with _client() as admin, _client(MEMBER) as member:
        assert (await admin.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await member.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})).status_code == 403
        off = await admin.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})
        assert off.status_code == 200 and off.json()["enabled"] is False
        member_view = await _suite(member)
        assert member_view["canMaintain"] is False and member_view["enabled"] is False
        kinds = [item["type"] for item in (await admin.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]]
        assert kinds[0] == "disable"


async def test_detail_versions_and_closed_suites(scene_root):
    async with _client() as client:
        detail = (await client.get(f"/hub/scene-suites/{SUITE}")).json()
        assert detail["readme"].startswith("# 示例场景")
        assert [item["version"] for item in detail["versions"]] == ["1.1", "1.0"]
        assert detail["versions"][0]["configImpact"].startswith("兼容更新")
        assert detail["versions"][0]["changes"][0].startswith("扩充")
        assert detail["capabilities"][0]["type"] == "skill" and detail["capabilities"][0]["recognized"] is False
        files = (await client.get(f"/hub/scene-suites/{SUITE}/files")).json()
        assert {child["name"] for child in files["children"]} >= {"README.md", "manifest.json", "config.schema.json"}
        content = (await client.get(f"/hub/scene-suites/{SUITE}/files/content", params={"path": "README.md"})).json()
        assert content["language"] == "markdown"
        assert (await client.get(f"/hub/scene-suites/{SUITE}/files/content", params={"path": "../x"})).status_code == 400
        assert (await client.get(f"/hub/scene-suites/{SOON}")).status_code == 409
        soon_install = await client.post(f"/hub/plugins/component/{SOON}/install", json={})
        assert soon_install.status_code == 409


class _LockAndHide:
    async def decorate_scene_suites(self, suites):
        return [suite.model_copy(update={"locked": True, "lockReason": "license"}) if suite.id == SUITE else suite for suite in suites]

    async def hidden_plugins(self, user):
        return {("component", SOON)} if getattr(user, "id", None) == MEMBER.id else set()


async def test_policy_locks_and_hides(scene_root):
    policy = _LockAndHide()
    register_hub_access_policy(policy)
    try:
        async with _client(MEMBER) as member, _client() as admin:
            ids = {item["id"] for item in (await member.get("/hub/scene-suites")).json()}
            assert SOON not in ids and SUITE in ids
            assert SOON in {item["id"] for item in (await admin.get("/hub/scene-suites")).json()}
            assert (await member.get(f"/hub/scene-suites/{SOON}")).status_code == 404
            assert (await member.get(f"/hub/plugins/component/{SOON}")).status_code == 404
            catalog = (await member.get("/hub/catalog")).json()
            assert all(item["id"] != SOON for item in catalog)
            locked = await member.get(f"/hub/scene-suites/{SUITE}")
            assert locked.status_code == 403 and "授权" in locked.text
    finally:
        unregister_hub_access_policy(policy)


async def test_update_waits_for_new_required_fields(scene_root, secrets):
    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}, "validate": True})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "owner", "label": "负责人", "type": "string", "required": True},
        ]})
        assert (await _suite(client))["state"] == "updateAvailable"
        blocked = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "scene_update_config_required"
        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert [field["key"] for field in check["missing"]] == ["owner"]
        prepared = await client.put(f"/hub/scene-suites/{SUITE}/config/prepared", json={"targetVersion": "1.1.0", "values": {"owner": "安全组"}})
        assert prepared.status_code == 200 and prepared.json()["ok"] is True
        # nothing current changed yet
        assert (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()["values"] == {"region": "华北"}
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text
        config = (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()
        assert config["values"] == {"region": "华北", "owner": "安全组"}
        suite = await _suite(client)
        assert suite["installedVersion"] == "1.1.0" and suite["configured"] is True
        kinds = [(item["type"], item["status"]) for item in (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]]
        assert ("update", "success") in kinds


async def test_update_refuses_incompatible_configuration(scene_root, secrets):
    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "zone", "label": "区域", "type": "string"},
        ]})
        blocked = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "scene_update_config_incompatible"
        assert (await _suite(client))["installedVersion"] == "1.0.0"


async def test_use_needs_configuration(scene_root, secrets):
    async with _client() as client:
        # Required fields not filled in yet: waiting for its configuration, not usable.
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        refused = await client.post(f"/hub/scene-suites/{SUITE}/use")
    assert refused.status_code == 409


async def test_use_gives_a_session_context(scene_root, secrets):
    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": []})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        # Nothing to fill in: checked at install, usable at once.
        use = (await client.post(f"/hub/scene-suites/{SUITE}/use")).json()
    assert use["kind"] == "session"
    assert SUITE in use["context"] and "skill:demo-skill" in use["context"]
    assert use["title"].endswith(f"{SUITE} 中文")


@pytest.mark.parametrize("declaration", [
    None,
    {"schemaVersion": "scene.config.v1", "fields": []},
    {"schemaVersion": "scene.config.v1", "fields": [{"key": "note", "label": "备注", "type": "string", "required": False}]},
], ids=["undeclared", "no-fields", "optional-only"])
async def test_first_install_with_nothing_to_fill_is_ready(scene_root, secrets, declaration):
    """SM48: only a scene with something to fill in waits for its configuration (待配置)."""
    async with _client() as client:
        _write_root(scene_root, declaration=declaration)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        suite = await _suite(client)
        records = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()
    assert suite["installed"] is True and suite["navPlacement"] == "soc"
    assert suite["configState"] == "validated" and suite["configured"] is True
    # The check is part of the install, not an operation of its own.
    assert [item["type"] for item in records["items"]] == ["install"]


async def test_first_install_with_nothing_to_fill_whose_check_fails_says_so(scene_root, secrets, monkeypatch):
    """SM48: nothing to fill in, but its check does not pass (an optional workspace that could not be
    put in place): checked failed at once, not usable; a check that cannot run leaves it waiting."""
    from flocks.hub import installer
    from flocks.hub.scenes import service

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root, _NO_TITLE, optional=True)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        suite = await _suite(client)
        refused = await client.post(f"/hub/scene-suites/{SUITE}/use")
    assert suite["configState"] == "failed" and suite["configured"] is False
    assert refused.status_code == 409


@pytest.mark.parametrize("step", ["_nothing_to_fill", "_run_validation"])
async def test_first_install_stands_when_its_check_cannot_run(scene_root, secrets, monkeypatch, step):
    from flocks.hub.scenes import service

    async def broken(*args, **kwargs):
        raise OSError("configuration store unreadable")

    _write_root(scene_root, declaration=None)
    monkeypatch.setattr(service, step, broken)
    async with _client() as client:
        installed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        suite = await _suite(client)
    assert installed.status_code == 200, installed.text
    assert suite["installed"] is True and suite["configState"] == "unconfigured"


NOTHING_TO_FILL = {"schemaVersion": "scene.config.v1", "fields": []}


async def _left_waiting(**update) -> None:
    """The instance as an earlier version left it: installed, never checked (待配置)."""
    from flocks.hub.scenes import store

    await store.update_instance(SUITE, lambda current: current.model_copy(update={
        "configState": "unconfigured", "validation": None, "validatedConfigVersion": None, "validatedPackageVersion": None, **update,
    }))


@pytest.mark.parametrize("declaration, state", [
    (None, "validated"), (NOTHING_TO_FILL, "validated"), (DECLARATION, "unconfigured"),
], ids=["undeclared", "no-fields", "required-field"])
async def test_sm50_scenes_an_earlier_version_left_waiting_are_checked_at_startup(scene_root, secrets, monkeypatch, declaration, state):
    from flocks.hub.scenes import service

    told: list[tuple[str, str]] = []
    real_publish = service.publish_changed

    async def publish(suite_id, action, **kwargs):
        told.append((suite_id, action))
        await real_publish(suite_id, action, **kwargs)

    async with _client() as client:
        _write_root(scene_root, declaration=declaration)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await _left_waiting()
        assert (await _suite(client))["configState"] == "unconfigured"
        monkeypatch.setattr(service, "publish_changed", publish)
        passed = await service.check_waiting_scenes()
        # Pages already open are told to read the list again, only for what changed.
        assert told == ([(SUITE, "validate")] if state == "validated" else [])
        suite = await _suite(client)
        records = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()
    assert suite["configState"] == state and suite["configured"] is (state == "validated")
    assert passed == ([SUITE] if state == "validated" else [])
    # Nobody asked for it: no operation of its own in the scene's records.
    assert [item["type"] for item in records["items"]] == ["install"]
    # Run again (the next start): nothing left to do.
    assert await service.check_waiting_scenes() == []


async def test_sm50_a_waiting_scene_switched_off_is_not_failed_for_being_off(scene_root, secrets):
    """Left waiting and switched off: it shows as off, not as waiting nor as failed; it stays closed,
    and switching it on checks it with the switch counted."""
    from flocks.hub.scenes import service

    async with _client() as client:
        _write_root(scene_root, declaration=None)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await _left_waiting(enabled=False)
        assert await service.check_waiting_scenes() == [SUITE]
        off = await _suite(client)
        config = (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()
        refused = await client.post(f"/hub/scene-suites/{SUITE}/use")
        on = await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})
        used = await client.post(f"/hub/scene-suites/{SUITE}/use")
    assert (off["enabled"], off["configState"], off["configured"]) == (False, "validated", True)
    assert [check["id"] for check in config["validation"]["checks"]] == ["installed", "licence", "declaration", "entry"]
    assert config["validation"]["message"] == "验证通过，启用后可以使用"
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_disabled"
    assert on.status_code == 200 and (on.json()["enabled"], on.json()["configState"]) == (True, "validated")
    assert used.status_code == 200


@pytest.mark.parametrize("declaration, state", [(None, "validated"), (DECLARATION, "unconfigured")], ids=["nothing-to-fill", "required-field"])
async def test_sm50_the_switch_checks_a_waiting_scene_that_asks_for_nothing(scene_root, secrets, declaration, state):
    async with _client() as client:
        _write_root(scene_root, declaration=declaration)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await _left_waiting()
        off = await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})
        assert off.status_code == 200 and (off.json()["enabled"], off.json()["configState"]) == (False, state)
        await _left_waiting()
        on = await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})
        assert on.status_code == 200 and (on.json()["enabled"], on.json()["configState"]) == (True, state)
        kinds = [item["type"] for item in (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]]
    # The check is part of the switch, not an operation of its own.
    assert kinds == ["enable", "disable", "install"]


async def test_sm50_a_repair_and_an_update_check_a_waiting_scene_that_asks_for_nothing(scene_root, secrets):
    async with _client() as client:
        _write_root(scene_root, declaration=None)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await _left_waiting()
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await _suite(client))["configState"] == "validated"
        # Switched off and left waiting, then updated: the new version asks for nothing either.
        await _left_waiting(enabled=False)
        _write_root(scene_root, suite_version="1.1.0", declaration=NOTHING_TO_FILL)
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        suite = await _suite(client)
    assert updated.status_code == 200, updated.text
    assert (suite["installedVersion"], suite["enabled"], suite["configState"]) == ("1.1.0", False, "validated")


async def test_sm50_a_startup_check_that_does_not_pass_leaves_the_scene_as_it_was(scene_root, secrets, monkeypatch):
    """At startup nobody is there to read a failure: a scene whose check does not pass, or cannot
    run, keeps waiting as before (the switch and a repair do write what they find)."""
    from flocks.hub import installer
    from flocks.hub.scenes import service

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root, _NO_TITLE, optional=True)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await _suite(client))["configState"] == "failed"  # its workspace is not there (SM48)
        await _left_waiting()
        assert await service.check_waiting_scenes() == []
        assert (await _suite(client))["configState"] == "unconfigured"

        async def broken(*args, **kwargs):
            raise OSError("configuration store unreadable")

        # (only this stub is taken back: the fixtures' own patches -- the temporary home and
        # directories -- stay for the requests that follow)
        with monkeypatch.context() as patch:
            patch.setattr(service, "_nothing_to_fill", broken)
            assert await service.check_waiting_scenes() == []
        assert (await _suite(client))["configState"] == "unconfigured"
        # Switching it off does not mark it failed either; switching it on says what it finds.
        off = await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})
        assert (off.json()["enabled"], off.json()["configState"]) == (False, "unconfigured")
        on = await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})
        assert (on.json()["enabled"], on.json()["configState"]) == (True, "failed")


async def test_sm50_the_startup_check_leaves_a_scene_in_an_operation_to_it(scene_root, secrets):
    from flocks.hub.scenes import service

    async with _client() as client:
        _write_root(scene_root, declaration=None)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        # (what an interrupted first install left on the instance does not keep it from the check)
        await _left_waiting(pendingInstall="op_interrupted")
        # Being installed, updated or uninstalled: left to that operation, checked once it is free.
        operation = service.claim_operation(SUITE)
        try:
            assert await service.check_waiting_scenes() == []
            assert (await _suite(client))["configState"] == "unconfigured"
        finally:
            service.release_operation(SUITE, operation)
        assert await service.check_waiting_scenes() == [SUITE]
        assert (await _suite(client))["configState"] == "validated"


async def test_sm50_a_scene_shown_off_for_its_workspace_is_not_passed_as_off(scene_root, secrets, monkeypatch):
    """The scene's own switch is on while its workspace is off on its own (the list shows it off):
    only the scene's own switch is left out of the check, so this one is not passed -- and its pages
    stay closed (the gate reads the scene's switch, not the workspace's manifest)."""
    from flocks.hub.scenes import service, store

    async with _client() as client:
        _write_root(scene_root, declaration=None)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await _left_waiting()
        real = service._all_suites

        async def workspace_off():
            return [entry.model_copy(update={"enabled": False}) if entry.id == SUITE else entry for entry in await real()]

        monkeypatch.setattr(service, "_all_suites", workspace_off)
        assert await service.check_waiting_scenes() == []
        instance = await store.get_instance(SUITE)
        assert (instance.enabled, instance.configState) == (True, "unconfigured")
        block = await service.runtime_block(SUITE)
        assert block is not None and block[1] == "scene_not_configured", block


async def test_sm50_the_startup_check_names_no_scene_in_the_log(scene_root, secrets, monkeypatch):
    """Every signed-in user reads the system log; a scene may be one only its owner sees."""
    from flocks.hub.scenes import service

    lines: list[str] = []

    class Recorder:
        def __getattr__(self, level):
            return lambda event, fields=None: lines.append(f"{level} {event} {fields!r}")

    async with _client() as client:
        _write_root(scene_root, declaration=None)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        monkeypatch.setattr(service, "log", Recorder())
        await _left_waiting()
        assert await service.check_waiting_scenes() == [SUITE]
        await _left_waiting()

        async def broken(*args, **kwargs):
            raise OSError(f"/data/scenes/{SUITE}/config unreadable")

        with monkeypatch.context() as patch:
            patch.setattr(service, "_nothing_to_fill", broken)
            assert await service.check_waiting_scenes() == []
        # Telling the open pages fails: the check stands, and that goes into the log without the scene too.
        await _left_waiting()
        with monkeypatch.context() as patch:
            patch.setattr(service, "publish_changed", broken)
            assert await service.check_waiting_scenes() == [SUITE]
    for event in ("waiting_checked", "first_check_failed", "notify_failed"):
        assert any(event in line for line in lines), (event, lines)
    assert not [line for line in lines if SUITE in line], lines


def test_changelog_and_value_checks():
    entries = scene_meta.parse_changelog(CHANGELOG)
    assert entries[0].version == "1.1" and entries[0].date == "2026-10-30"
    assert entries[0].title == "结果依据与异常提示优化"
    assert entries[1].title == "首个稳定版本" and entries[1].date == "2026-10-15"
    assert entries[0].dependencyImpact == "复用已安装的 Skill"
    declaration = SceneConfigDeclaration(fields=[
        SceneConfigField(key="n", label="n", type="integer"),
        SceneConfigField(key="b", label="b", type="boolean", default=True),
        SceneConfigField(key="e", label="e", type="enum", options=[SceneConfigOption(value="x", label="X")]),
    ])
    values, errors = scene_config.merge_values(declaration, {"n": 0, "b": False, "e": "x"}, {"n": 0})
    assert errors == {} and values == {"n": 0, "b": False, "e": "x"}
    # a declared default never replaces a value already there
    assert scene_config.defaults_for_new_fields(declaration, values) == {}
    assert scene_config.defaults_for_new_fields(declaration, {}) == {"b": True}
    _, errors = scene_config.merge_values(declaration, {}, {"n": "1.5", "e": "y"})
    assert set(errors) == {"n", "e"}
    bad = scene_meta.parse_declaration({"fields": [{"key": "a", "label": "a", "type": "enum"}]}, "x")
    assert bad.error and "没有选项" in bad.error


def test_sm13_category_from_domain():
    from flocks.hub.models import HubPluginManifest

    def manifest(**extra):
        return HubPluginManifest.model_validate(_manifest(
            "component", "x-scene", components=[{"type": "skill", "id": SKILL}], entrypoints=["component.json"], **extra,
        ))

    assert scene_meta.scene_meta(manifest(domains=["security-ops"])).category == "安全运营"
    assert scene_meta.scene_meta(manifest(domains=["security-ops"])).categoryEn == "Security operations"
    # A scene block's own category wins; an unknown domain leaves it uncategorised.
    assert scene_meta.scene_meta(manifest(domains=["security-ops"], scene={"category": "风险与漏洞"})).category == "风险与漏洞"
    assert scene_meta.scene_meta(manifest(domains=["unknown"])).category is None


# ── review fixes ─────────────────────────────────────────────────────────────


class _HideFromEveryone:
    """Hides the coming-soon suite (as a member's private scene is hidden, admins included)."""

    def __init__(self, extra: set[tuple[str, str]] | None = None):
        self.extra = extra or set()

    async def hidden_plugins(self, user):
        return {("component", SOON), *self.extra}


async def test_sm14_refusals_do_not_echo_values(scene_root, secrets):
    secret = "s3cret-" + "x" * 8200  # secret-guard: allow (synthetic test value)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        too_long = await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": secret})
        assert too_long.status_code == 422
        assert "s3cret-" not in too_long.text
        wrong_shape = await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": ["s3cret-list"]})
        assert wrong_shape.status_code == 422 and "s3cret-list" not in wrong_shape.text
        values_not_object = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": "s3cret-config"})
        assert values_not_object.status_code == 422 and "s3cret-config" not in values_not_object.text
        prepared = await client.put(f"/hub/scene-suites/{SUITE}/config/prepared", json={"targetVersion": 1, "values": "s3cret-prep"})
        assert prepared.status_code == 422 and "s3cret-prep" not in prepared.text
    assert not any(value.startswith("s3cret-") for value in secrets.values())


async def test_sm15_hidden_plugins_everywhere(scene_root, monkeypatch):
    from flocks.server.routes import device as device_routes
    from flocks.server.routes import hub as hub_routes
    from flocks.tool.device.models import DeviceTemplate

    async with _client() as admin:
        before_counts = (await admin.get("/hub/categories")).json()["counts"]["type"]["component"]
        before_refresh = (await admin.post("/hub/refresh")).json()["count"]
    policy = _HideFromEveryone({("device", "Hidden-Device")})
    register_hub_access_policy(policy)
    try:
        async with _client() as admin:
            assert (await admin.get("/hub/categories")).json()["counts"]["type"]["component"] == before_counts - 1
            assert (await admin.post("/hub/refresh")).json()["count"] == before_refresh - 1
            preview = await admin.post(f"/hub/plugins/component/{SOON}/update/preview", json={})
            assert preview.status_code == 404
        token = set_current_auth_user(ADMIN)
        try:
            with pytest.raises(Exception) as caught:
                await hub_routes._assert_visible("component", SOON.upper())
            assert getattr(caught.value, "status_code", None) == 404

            def template(plugin_id: str) -> DeviceTemplate:
                return DeviceTemplate(plugin_id=plugin_id, storage_key=plugin_id, service_id=plugin_id, name=plugin_id,
                                      installed=True, state="installed", source="global")

            monkeypatch.setattr(device_routes, "list_device_templates", lambda refresh=False: [template("hidden-device"), template("open-device")])
            listed = await device_routes.route_list_device_templates()
            assert [item.plugin_id for item in listed] == ["open-device"]
        finally:
            reset_current_auth_user(token)

        published: list[tuple[str, dict]] = []

        async def capture(event, payload):
            published.append((event, payload))

        import flocks.server.routes.event as event_module
        from flocks.hub.scenes import service as scene_service

        monkeypatch.setattr(event_module, "publish_event", capture)
        await scene_service.publish_changed(SOON, "install")
        await scene_service.publish_changed(SUITE, "install")
        assert published == [
            ("hub.scene_suites.changed", {"action": "install"}),
            ("hub.scene_suites.changed", {"action": "install", "suiteId": SUITE}),
        ]
    finally:
        unregister_hub_access_policy(policy)


def _workspace(workspace_id: str, suite_id: str | None = None):
    from flocks.contracts.webui.models import WebUIPageListItem, WebUIWorkspaceListItem

    page = WebUIPageListItem(id=f"{workspace_id}-home", title="home", route=f"/w/{workspace_id}/home", icon="Home",
                             order=1, enabled=True, placement="sceneWorkspace", workspaceId=workspace_id)
    return WebUIWorkspaceListItem(id=workspace_id, title=workspace_id, route=f"/w/{workspace_id}", icon="Home",
                                  order=1, enabled=True, placement="sceneWorkspace", pages=[page], suiteId=suite_id)


class _FakePages:
    def __init__(self, workspaces):
        self.workspaces = workspaces

    def list_workspaces(self, enabled_only: bool = False):
        return list(self.workspaces)

    def list_pages(self, enabled_only: bool = False):
        return [page for workspace in self.workspaces for page in workspace.pages]

    def workspace_id_for_page(self, page_id: str):
        return next((w.id for w in self.workspaces for page in w.pages if page.id == page_id), None)

    def page_exists(self, page_id: str):
        return any(page.id == page_id for workspace in self.workspaces for page in workspace.pages)


async def test_sm15_hidden_and_unconfigured_workspaces(scene_root, monkeypatch):
    from flocks.hub.scenes import store as scene_store
    from flocks.hub.scenes.models import SceneInstance
    from flocks.server.routes import webui as webui_routes

    from flocks.hub.scenes import service as scene_service

    pages = _FakePages([_workspace("private_ui", "private-scene"), _workspace("demo_ui", SUITE), _workspace("open_ui")])
    monkeypatch.setattr(webui_routes, "_store", pages)
    monkeypatch.setattr(webui_routes, "_attach_scene_suites", lambda items, owners=None: items)
    asked: list[set] = []

    def owners(excluded=()):
        asked.append(set(excluded))
        mapping = {"private_ui": "private-scene", "demo_ui": SUITE, "shared_ui": "private-scene"}
        return {workspace: suite for workspace, suite in mapping.items() if suite not in set(excluded)}

    monkeypatch.setattr(webui_routes, "scene_suite_workspace_owners", owners)
    # The suite as the catalog sees it (installed and complete, or not): what the page gate reads.
    from types import SimpleNamespace

    catalog_state = {"state": "installed"}

    async def suite(suite_id):
        if suite_id != SUITE:
            return None
        return SimpleNamespace(installed=True, state=catalog_state["state"], workspaceId="demo_ui")

    monkeypatch.setattr(scene_service, "_gate_entry", suite)
    await scene_store.update_instance(SUITE, lambda current: SceneInstance(suiteId=SUITE, configState="pending"))
    policy = _HideFromEveryone({("webui", "Private_UI"), ("component", "private-scene")})
    register_hub_access_policy(policy)
    token = set_current_auth_user(ADMIN)
    try:
        # A workspace another (hidden) scene reuses is not attributed to it.
        assert "shared_ui" not in await webui_routes._visible_owners()
        assert "private-scene" in asked[-1]
        workspaces = await webui_routes.list_webui_workspaces(enabled_only=False)
        assert [item.id for item in workspaces] == ["demo_ui", "open_ui"]
        demo = workspaces[0]
        assert demo.locked is True and demo.lockReason == "unconfigured"
        assert workspaces[1].locked is False
        assert [item.id for item in await webui_routes.list_webui_workspaces(enabled_only=True)] == ["open_ui"]
        listed_pages = await webui_routes.list_webui_pages(enabled_only=False)
        assert [page.id for page in listed_pages] == ["demo_ui-home", "open_ui-home"]
        with pytest.raises(Exception) as hidden:
            await webui_routes._require_page_access("private_ui-home")
        assert hidden.value.status_code == 404
        with pytest.raises(Exception) as pending:
            await webui_routes._require_page_access("demo_ui-home")
        assert pending.value.status_code == 409 and pending.value.detail["code"] == "scene_not_configured"
        await webui_routes._require_page_access("open_ui-home")
        await scene_store.update_instance(SUITE, lambda current: current.model_copy(update={"configState": "validated"}))
        await webui_routes._require_page_access("demo_ui-home")
        # The same conditions as using the scene: switched on, complete, no operation running.
        operation = scene_service.claim_operation(SUITE)
        try:
            with pytest.raises(Exception) as busy:
                await webui_routes._require_page_access("demo_ui-home")
            assert busy.value.detail["code"] == "scene_busy"
        finally:
            scene_service.release_operation(SUITE, operation)
        catalog_state["state"] = "partial"
        with pytest.raises(Exception) as incomplete:
            await webui_routes._require_page_access("demo_ui-home")
        assert incomplete.value.detail["code"] == "scene_incomplete"
        catalog_state["state"] = "installed"

        async def unreadable(_suite_id):
            raise RuntimeError("storage down")

        monkeypatch.setattr(scene_store, "get_instance_strict", unreadable)
        with pytest.raises(Exception) as unknown:
            await webui_routes._require_page_access("demo_ui-home")
        assert unknown.value.status_code == 503
        # A hidden workspace cannot be switched by anyone else either.
        from flocks.server.routes.webui import WebUIWorkspaceEnabledRequest

        with pytest.raises(Exception) as patch_hidden:
            await webui_routes.set_webui_workspace_enabled("Private_UI", WebUIWorkspaceEnabledRequest(enabled=False), ADMIN)
        assert patch_hidden.value.status_code == 404
    finally:
        reset_current_auth_user(token)
        unregister_hub_access_policy(policy)


async def test_sm16_one_gate_for_install_and_update(scene_root, secrets):
    async with _client() as client:
        soon = await client.post(f"/hub/plugins/component/{SOON}/update", json={})
        assert soon.status_code == 409
        # Installing through /update (after a protected-change confirmation) is a first install.
        first = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert first.status_code == 200, first.text
        suite = await _suite(client)
        assert suite["installed"] is True and suite["navPlacement"] == "soc" and suite["configState"] == "unconfigured"
        kinds = [item["type"] for item in (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]]
        assert kinds[0] == "install"
        assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code == 200
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "zone", "label": "区域", "type": "string"},
        ]})
        # An install while a newer version is offered replaces the version: it is checked as an update.
        reinstall = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert reinstall.status_code == 409
        assert reinstall.json()["detail"]["code"] == "scene_update_config_incompatible"
        assert (await _suite(client))["installedVersion"] == "1.0.0"


@pytest.mark.parametrize("inline", [False, True])
async def test_sm17_update_check_uses_installed_declaration(scene_root, secrets, inline):
    async with _client() as client:
        _write_root(scene_root, inline=inline, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "limit", "label": "上限", "type": "string"},
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"limit": "123"}})).status_code == 200
        # The value would parse as an integer: only the declarations tell the type changed.
        _write_root(scene_root, suite_version="1.1.0", inline=inline, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "limit", "label": "上限", "type": "integer"},
        ]})
        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert check["ok"] is False
        assert "integer" in check["incompatible"]["limit"]
        assert check["incompatible"]["region"] == "新版本不再提供这个配置项"
        # The configuration screen still describes the installed version.
        fields = [field["key"] for field in (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()["fields"]]
        assert fields == ["limit", "region"]
        _write_root(scene_root, suite_version="1.1.0", declaration=None, inline=inline)
        removed = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert removed["ok"] is False and "$declaration" in removed["incompatible"]
        blocked = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert blocked.status_code == 409


async def test_sm18_prepared_secret_and_legacy_update(scene_root, secrets):
    from flocks.hub.installer import install_plugin

    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}, "validate": True})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "token", "label": "令牌", "type": "secret", "required": True},
        ]})
        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert [field["key"] for field in check["missing"]] == ["token"]
        # The secure card of the current version does not know the new field.
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/token", json={"value": "t0k"})).status_code == 422
        prepared = await client.put(f"/hub/scene-suites/{SUITE}/config/prepared/secrets/token",
                                    json={"targetVersion": "1.1.0", "value": "t0k"})
        assert prepared.status_code == 200, prepared.text
        assert prepared.json()["ok"] is True and "t0k" not in prepared.text
        assert secrets == {f"scene_config_prepared:{SUITE}:1.1.0:token": "t0k"}
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text
        assert secrets == {f"scene_config:{SUITE}:token": "t0k"}
        suite = await _suite(client)
        assert suite["installedVersion"] == "1.1.0" and suite["configured"] is True

    # A suite installed before instances existed: its update applies what was prepared.
    kept = [
        {"key": "region", "label": "区域", "type": "string"},
        {"key": "token", "label": "令牌", "type": "secret", "required": True},
    ]
    _write_root(scene_root, suite_version="2.0.0", declaration={"schemaVersion": "scene.config.v1", "fields": kept})
    await install_plugin("component", SUITE)
    from flocks.hub.scenes import store as scene_store

    await scene_store.delete_instance(SUITE)
    _write_root(scene_root, suite_version="2.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
        *kept, {"key": "owner", "label": "负责人", "type": "string", "required": True},
    ]})
    async with _client() as client:
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/prepared",
                                 json={"targetVersion": "2.1.0", "values": {"owner": "安全组"}})).status_code == 200
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text
        assert (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()["values"]["owner"] == "安全组"
        suite = await _suite(client)
        assert suite["navPlacement"] == "top" and suite["configured"] is True


async def test_sm19_config_writes_do_not_lose_saves(scene_root, secrets, monkeypatch):
    import asyncio

    from flocks.hub.scenes import store as scene_store

    _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
        {"key": "region", "label": "区域", "type": "string"},
        {"key": "owner", "label": "负责人", "type": "string"},
    ]})
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        real_get = scene_store.get_config

        async def slow_get(suite_id):
            value = await real_get(suite_id)
            await asyncio.sleep(0.05)
            return value

        monkeypatch.setattr(scene_store, "get_config", slow_get)
        first, second = await asyncio.gather(
            client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}}),
            client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"owner": "安全组"}}),
        )
        assert first.status_code == 200 and second.status_code == 200
        monkeypatch.setattr(scene_store, "get_config", real_get)
        config = (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()
    assert config["values"] == {"region": "华北", "owner": "安全组"}
    assert config["version"] == 2


async def test_sm20_one_operation_and_repair_keeps_switch(scene_root, secrets, monkeypatch):
    from flocks.hub.scenes import service as scene_service

    switched: list[bool] = []

    async def record_switch(suite_id, enabled):
        switched.append(enabled)

    monkeypatch.setattr(scene_service, "_enable_workspace", record_switch)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert switched == [True]
        assert (await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})).status_code == 200
        switched.clear()
        repaired = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert repaired.status_code == 200
        assert switched == [False]
        assert (await _suite(client))["enabled"] is False

        operation = scene_service.claim_operation(SUITE)
        try:
            busy = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
            assert busy.status_code == 409 and busy.json()["detail"]["code"] == "scene_busy"
            assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code == 409
            assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {}})).status_code == 409
        finally:
            scene_service.release_operation(SUITE, operation)
        assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code == 200


def _events(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


async def test_sm21_stream_closes_after_commit(scene_root, secrets, monkeypatch):
    import asyncio

    from flocks.hub.scenes import service as scene_service
    from flocks.server.routes import hub as hub_routes

    async with _client() as client:
        ok = await client.post(f"/hub/plugins/component/{SUITE}/install/stream", json={})
        events = _events(ok.text)
        assert [event["event"] for event in events].count("complete") == 1
        assert events[-1]["event"] == "complete"
        assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code == 200

        async def broken(*_args, **_kwargs):
            raise RuntimeError("storage unavailable")

        monkeypatch.setattr(scene_service, "after_install", broken)
        failed = await client.post(f"/hub/plugins/component/{SUITE}/install/stream", json={})
        events = _events(failed.text)
        assert events[-1]["event"] == "error" and "登记结果失败" in events[-1]["message"]
        assert all(event["event"] != "complete" for event in events)
        records = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]
        assert records[0]["type"] == "install" and records[0]["status"] == "failed"

    # An operation the server stops is recorded as interrupted, never as a success.
    record = await scene_service.start_record(SUITE, "update", ADMIN)
    operation = hub_routes._SceneOperation("component", SUITE, "update")
    operation.operation_id = scene_service.claim_operation(SUITE)
    operation.record = record

    async def interrupted(_emit):
        raise asyncio.CancelledError()

    manifest = hub_routes.load_manifest("component", SUITE)
    response = hub_routes._stream_operation(operation, manifest, interrupted)
    body = [chunk async for chunk in response.body_iterator]
    assert len(body) == 1 and '"event":"error"' in body[0]
    stored = [item for item in await scene_service.store.list_records(SUITE) if item.id == record.id][0]
    assert stored.status == "cancelled"
    scene_service.release_operation(SUITE, scene_service.claim_operation(SUITE))  # released by the interrupted operation


async def test_sm22_use_needs_complete_install(scene_root, secrets):
    from flocks.hub.installer import uninstall_plugin

    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": []})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.post(f"/hub/scene-suites/{SUITE}/validate")).json()["ok"] is True
        await uninstall_plugin("skill", SKILL)
        clear_catalog_caches()
        suite = await _suite(client)
        assert suite["state"] == "partial" and suite["configured"] is True
        refused = await client.post(f"/hub/scene-suites/{SUITE}/use")
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_incomplete"


class _Ctx:
    def __init__(self, session_id: str):
        self.session_id = session_id


class _Conversation:
    """The user messages of one conversation, in the order the server keeps them, as Rex's tools read them."""

    def __init__(self, monkeypatch):
        from types import SimpleNamespace

        from flocks.session.message import Message

        self.messages: list[tuple[str, str]] = []
        self.unreadable = False

        async def listed(session_id, include_archived=False):
            if self.unreadable:
                raise RuntimeError("storage unavailable")
            return [
                SimpleNamespace(
                    info=SimpleNamespace(role="user", id=message_id),
                    parts=[SimpleNamespace(type="text", text=text, synthetic=False)] if text else [],
                )
                for message_id, text in self.messages
            ]

        monkeypatch.setattr(Message, "list_with_parts", staticmethod(listed))

    def say(self, message_id: str, text: str) -> None:
        """The user sends *message_id*; an id already sent has its text replaced (still the same message)."""
        for index, (known, _old) in enumerate(self.messages):
            if known == message_id:
                self.messages[index] = (message_id, text)
                return
        self.messages.append((message_id, text))


async def test_sm23_rex_save_needs_its_own_confirmation(scene_root, secrets, monkeypatch):
    import flocks.tool.scene as scene_tool

    _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
        {"key": "region", "label": "区域", "type": "string"},
    ]})
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    conversation = _Conversation(monkeypatch)
    conversation.say("m1", "把区域设成华北")
    ctx = _Ctx("ses_1")
    token = set_current_auth_user(ADMIN)
    try:
        async def save(values):
            return await scene_tool.scene_config_tool(ctx, action="save", suite_id=SUITE, values=values)

        async def saved_values():
            from flocks.hub.scenes import service as scene_service

            return (await scene_service.config_view(SUITE, ADMIN)).values

        first = await save({"region": "华北"})
        assert first.metadata["scene"]["pending"] is True and await saved_values() == {}
        # The same message cannot confirm what it asked for.
        conversation.say("m1", "确认保存")
        assert (await save({"region": "华北"})).metadata["scene"].get("pending") is True
        # A phrase inside other words is not a confirmation.
        conversation.say("m2", "请确认保存一下吧")
        assert (await save({"region": "华北"})).metadata["scene"].get("pending") is True
        # A confirmation of other values saves nothing.
        conversation.say("m3", "确认保存")
        assert (await save({"region": "华南"})).metadata["scene"].get("pending") is True
        assert await saved_values() == {}
        conversation.say("m4", "确认保存。")
        done = await save({"region": "华南"})
        assert done.success and done.metadata["scene"]["ok"] is True and done.metadata["scene"]["version"] == 1
        assert await saved_values() == {"region": "华南"}
        # The same reply does not confirm a second save.
        again = await save({"region": "华南"})
        assert again.metadata["scene"].get("pending") is True
        # A message with only an attachment is not a confirmation; an earlier one does not count.
        conversation.say("m5", "")
        assert (await save({"region": "华南"})).metadata["scene"].get("pending") is True
        # Nothing to save is not a save (the check of what is there is action="validate").
        conversation.say("m6", "确认保存并验证")
        empty = await save({})
        assert empty.success is False and "validate" in empty.error
        assert (await saved_values()) == {"region": "华南"}
        # Two calls answering one reply: only one saves.
        import asyncio

        conversation.say("m7", "把区域改成华北")
        assert (await save({"region": "华北"})).metadata["scene"].get("pending") is True
        conversation.say("m8", "确认保存")
        first, second = await asyncio.gather(save({"region": "华北"}), save({"region": "华北"}))
        outcomes = sorted(bool(result.metadata["scene"].get("pending")) for result in (first, second))
        assert outcomes == [False, True]
        from flocks.hub.scenes import service as scene_service

        assert (await scene_service.config_view(SUITE, ADMIN)).version == 2
    finally:
        reset_current_auth_user(token)


# ── second review round ──────────────────────────────────────────────────────


async def test_sm24_visibility_before_package_checks(scene_root, monkeypatch):
    from flocks.server.routes import hub as hub_routes

    def guided(_plugin_type, _plugin_id):
        from fastapi import HTTPException

        raise HTTPException(status_code=409, detail={"code": "hub_guided_install"})

    monkeypatch.setattr(hub_routes, "_guard_guided_install", guided)
    policy = _HideFromEveryone()
    register_hub_access_policy(policy)
    try:
        async with _client() as admin:
            for method, path in (("post", "update/preview"), ("post", "install"), ("post", "update"), ("delete", "")):
                url = f"/hub/plugins/component/{SOON}/{path}".rstrip("/")
                response = await (admin.post(url, json={}) if method == "post" else admin.delete(url))
                assert response.status_code == 404, (path, response.text)
    finally:
        unregister_hub_access_policy(policy)


async def test_sm25_update_check_unreadable_and_inferred(scene_root, secrets, monkeypatch):
    from flocks.hub.scenes import meta as meta_mod
    from flocks.hub.scenes import service as scene_service

    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": []})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": []})
        monkeypatch.setattr(scene_service, "_new_declaration", lambda suite_id: (meta_mod.DeclarationResult(), False))
        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert check["ok"] is False and "$declaration" in check["incompatible"]
        assert (await client.post(f"/hub/plugins/component/{SUITE}/update", json={})).status_code == 409
    # An install inferred from its files (no record, no instance) is still checked.
    from flocks.hub import local
    from flocks.hub.scenes import store as scene_store

    await scene_store.delete_instance(SUITE)
    monkeypatch.setattr(local, "get_record", lambda kind, plugin_id: None)
    inferred = await scene_service.update_check_core(SUITE, installed=True)
    assert inferred.ok is False


async def test_sm26_prepared_secret_is_bound_to_its_version(scene_root, secrets):
    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        with_token = {"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "token", "label": "令牌", "type": "secret", "required": True},
        ]}
        _write_root(scene_root, suite_version="1.1.0", declaration=with_token)
        prepared = await client.put(f"/hub/scene-suites/{SUITE}/config/prepared/secrets/token", json={"targetVersion": "1.1.0", "value": "t0k"})
        assert prepared.json()["ok"] is True
        # The catalog now offers another version: the secret prepared for 1.1.0 does not count for it.
        _write_root(scene_root, suite_version="1.2.0", declaration=with_token)
        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert check["ok"] is False and [field["key"] for field in check["missing"]] == ["token"]
        assert (await client.post(f"/hub/plugins/component/{SUITE}/update", json={})).status_code == 409


async def test_sm27_operation_claims_before_its_check(scene_root, secrets):
    import asyncio

    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store

    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "zone", "label": "区", "type": "string"},
        ]})
        async with scene_service.scene_lock(SUITE):
            update = asyncio.create_task(client.post(f"/hub/plugins/component/{SUITE}/update", json={}))
            for _ in range(100):
                await asyncio.sleep(0.01)
                if SUITE in scene_service._RUNNING_OPERATIONS:
                    break
            # The update claimed the scene and waits for the save in progress.
            assert SUITE in scene_service._RUNNING_OPERATIONS and not update.done()

            def stale(current):
                version = scene_service.SceneConfigVersion(version=1, values={"legacy": "x"}, savedAt=1)
                current.versions.append(version)
                current.current = 1
                return current

            await scene_store.update_config(SUITE, stale)
        response = await update
        # Its check saw the configuration that save left behind.
        assert response.status_code == 409 and response.json()["detail"]["code"] == "scene_update_config_incompatible"
        assert (await _suite(client))["installedVersion"] == "1.0.0"


async def test_sm28_stream_runs_without_a_reader_and_reports_only_recorded_results(scene_root, secrets, monkeypatch):
    import asyncio

    from flocks.hub.scenes import service as scene_service
    from flocks.server.routes import hub as hub_routes
    from flocks.server.routes.hub import HubInstallRequest

    token = set_current_auth_user(ADMIN)
    try:
        response = await hub_routes.hub_install_plugin_stream("component", SUITE, HubInstallRequest(), ADMIN)
        # Nobody reads the stream: the install still runs to its end and frees the scene.
        await asyncio.gather(*list(hub_routes._BACKGROUND_OPERATIONS))
        assert SUITE not in scene_service._RUNNING_OPERATIONS
        del response
    finally:
        reset_current_auth_user(token)
    async with _client() as client:
        assert (await _suite(client))["installed"] is True
        assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code == 200

        original = scene_service.finish_record

        async def unwritable(record, status, **kwargs):
            if status == "success":
                raise RuntimeError("records unavailable")
            return await original(record, status, **kwargs)

        monkeypatch.setattr(scene_service, "finish_record", unwritable)
        streamed = await client.post(f"/hub/plugins/component/{SUITE}/install/stream", json={})
        events = _events(streamed.text)
        assert events[-1]["event"] == "error" and all(event["event"] != "complete" for event in events)
        monkeypatch.setattr(scene_service, "finish_record", original)
        assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code == 200

        # A first install whose own commit fails is a scene waiting for its configuration, not an old install.
        async def broken(*_args, **_kwargs):
            raise RuntimeError("storage unavailable")

        monkeypatch.setattr(scene_service, "after_install", broken)
        failed = await client.post(f"/hub/plugins/component/{SUITE}/install/stream", json={})
        assert _events(failed.text)[-1]["event"] == "error"
        suite = await _suite(client)
        assert suite["installed"] is True and suite["configState"] == "unconfigured" and suite["configured"] is False



# ── third review round ───────────────────────────────────────────────────────


async def test_sm29_last_local_fixes(scene_root, secrets, monkeypatch):
    import asyncio

    from flocks.hub.installer import uninstall_plugin
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200

        # A configuration write decides on the suite as it is once the lock is held.
        async with scene_service.scene_lock(SUITE):
            save = asyncio.create_task(client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}}))
            await asyncio.sleep(0.2)
            await uninstall_plugin("component", SUITE)
            await scene_store.delete_instance(SUITE)
            clear_catalog_caches()
        response = await save
        assert response.status_code == 409 and response.json()["detail"]["code"] == "scene_not_installed"
        assert await scene_store.get_instance(SUITE) is None

        # A result that could not be recorded is not reported as a plain success.
        original = scene_service.finish_record

        async def unwritable(record, status, **kwargs):
            if status == "success":
                raise RuntimeError("records unavailable")
            return await original(record, status, **kwargs)

        monkeypatch.setattr(scene_service, "finish_record", unwritable)
        plain = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert plain.status_code == 500 and plain.json()["detail"]["code"] == "scene_result_unrecorded"
        assert SUITE not in scene_service._RUNNING_OPERATIONS
        assert (await client.delete(f"/hub/plugins/component/{SUITE}")).status_code in (200, 500)

        # Cancelled while its end is written: the scene is freed and the stream still ends.
        async def cancelled(record, status, **kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(scene_service, "finish_record", cancelled)
        streamed = await client.post(f"/hub/plugins/component/{SUITE}/install/stream", json={})
        assert _events(streamed.text)[-1]["event"] == "error"
        assert SUITE not in scene_service._RUNNING_OPERATIONS
        monkeypatch.setattr(scene_service, "finish_record", original)

    # A preview names no part the user may not see; a hidden workspace is found however its id is written.
    policy = _HideFromEveryone({("skill", SKILL)})
    register_hub_access_policy(policy)
    try:
        async with _client() as client:
            preview = await client.post(f"/hub/plugins/component/{SUITE}/update/preview", json={})
            assert preview.status_code == 409 and preview.json()["detail"]["code"] == "scene_component_unavailable"
            assert SKILL not in preview.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm30_switching_on_checks_again(scene_root, secrets):
    """AC24: switching a scene on checks its run conditions again.

    A check made while the scene was off (the one an update runs, say) fails for that
    alone; once the scene is on again it must not stay closed for it. A scene never
    configured is not checked by switching it on.
    """
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})).status_code == 200
        assert (await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})).status_code == 200
        assert (await _suite(client))["configState"] == "unconfigured"

        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": "s3cret"})).status_code == 200
        done = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {
            "asset_source": "扫描结果", "threshold": 0, "verbose": False, "region": "华东",
        }, "validate": True})
        assert done.status_code == 200 and (await _suite(client))["configState"] == "validated", done.text

        assert (await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})).status_code == 200
        while_off = (await client.post(f"/hub/scene-suites/{SUITE}/validate")).json()
        assert while_off["ok"] is False and "停用" in while_off["message"]
        assert (await _suite(client))["configState"] == "failed"

        on = await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})
        assert on.status_code == 200
        suite = await _suite(client)
        assert suite["configState"] == "validated" and suite["configured"] is True
        assert (await client.post(f"/hub/scene-suites/{SUITE}/use")).status_code == 200
        kinds = [item["type"] for item in (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]]
        # The check that switching on runs is part of the switch, not an operation of its own.
        assert kinds[0] == "enable"



async def test_sm31_switch_on_opens_only_after_the_check(scene_root, secrets, monkeypatch):
    """Switching on: the earlier check stops counting first; a check that cannot run leaves it closed."""
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": "s3cret"})).status_code == 200
        done = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {
            "asset_source": "扫描结果", "threshold": 0, "verbose": False, "region": "华东",
        }, "validate": True})
        assert done.status_code == 200 and (await _suite(client))["configState"] == "validated"
        assert (await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": False})).status_code == 200

        seen: list = []
        original = scene_service._run_validation

        async def failing(suite_id, user, **kwargs):
            seen.append((await scene_store.get_instance(suite_id)).configState)
            seen.append(await scene_service.runtime_block(suite_id))
            raise RuntimeError("configuration store unavailable")

        monkeypatch.setattr(scene_service, "_run_validation", failing)
        with pytest.raises(Exception):
            await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})
        # While the check ran nothing was open, and after it failed nothing is.
        assert seen[0] == "pending" and seen[1] is not None
        assert (await scene_service.runtime_block(SUITE)) is not None
        assert (await client.post(f"/hub/scene-suites/{SUITE}/use")).status_code == 409

        monkeypatch.setattr(scene_service, "_run_validation", original)
        assert (await client.post(f"/hub/scene-suites/{SUITE}/enabled", json={"enabled": True})).status_code == 200
        assert (await _suite(client))["configState"] == "validated"
        assert (await client.post(f"/hub/scene-suites/{SUITE}/use")).status_code == 200


async def test_sm31_unknown_owners_close_scene_workspaces(scene_root, monkeypatch):
    """When the catalog cannot say who ships a workspace, scene workspaces stay closed and no suite is named."""
    from flocks.hub.scenes import store as scene_store
    from flocks.hub.scenes.models import SceneInstance
    from flocks.server.routes import webui as webui_routes

    # The real store lists workspaces without their suite: naming it is the lookup that fails here.
    pages = _FakePages([_workspace("demo_ui"), _workspace("private_ui")])
    monkeypatch.setattr(webui_routes, "_store", pages)
    calls: list = []

    def broken(excluded=()):
        calls.append(set(excluded))
        raise RuntimeError("catalog unreadable")

    monkeypatch.setattr(webui_routes, "scene_suite_workspace_owners", broken)
    await scene_store.update_instance(SUITE, lambda current: SceneInstance(suiteId=SUITE, configState="validated"))
    policy = _HideFromEveryone({("component", "private-scene")})
    register_hub_access_policy(policy)
    token = set_current_auth_user(ADMIN)
    try:
        with pytest.raises(Exception) as unknown:
            await webui_routes._require_page_access("demo_ui-home")
        assert unknown.value.status_code == 503 and unknown.value.detail["code"] == "scene_state_unknown"
        workspaces = await webui_routes.list_webui_workspaces(enabled_only=False)
        assert all(item.suiteId is None for item in workspaces)
        assert all(item.locked and item.lockReason == "unavailable" for item in workspaces)
        # One look, made with what this user may not see: never a second one without it.
        assert calls and all("private-scene" in excluded for excluded in calls)
        assert [item.id for item in await webui_routes.list_webui_workspaces(enabled_only=True)] == []
    finally:
        reset_current_auth_user(token)
        unregister_hub_access_policy(policy)


def _bump(root: Path, plugin_type: str, plugin_id: str, version: str, body: str | None = None) -> None:
    """A newer release of one plugin of the test root (manifest and index), with new content if given."""
    folder = root / f"plugins/{plugin_type}s/{plugin_id}"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = version
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    for entry in index["plugins"]:
        if entry["id"] == plugin_id:
            entry["version"] = version
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    if body is not None and plugin_type == "skill":
        (folder / "SKILL.md").write_text(body, encoding="utf-8")
    clear_catalog_caches()


async def test_sm32_a_failed_suite_update_puts_its_updated_children_back(scene_root, secrets, monkeypatch):
    """BUG-005: the suite updates its outdated skill first; when the suite's own files then fail
    to go in, the skill comes back too (files and record), not only the suite."""
    from flocks.hub import installer, local

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": "s3cret"})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {
            "asset_source": "扫描结果", "threshold": 0, "verbose": False, "region": "华东",
        }, "validate": True})
        assert saved.status_code == 200, saved.text
        skill_before = local.get_record("skill", SKILL)
        suite_before = local.get_record("component", SUITE)
        installed_skill = Path(skill_before.installPath) / "SKILL.md"
        old_text = installed_skill.read_text(encoding="utf-8")

        _bump(scene_root, "skill", SKILL, "1.1.0", "---\nname: demo-skill\ndescription: newer\n---\n# newer release\n")
        _bump(scene_root, "component", SUITE, "1.1.0")
        original_copy = installer._copy_package

        def failing_copy(src, dst, **kwargs):
            if Path(dst).name == SUITE:
                raise PermissionError(13, "Permission denied", str(dst))
            return original_copy(src, dst, **kwargs)

        monkeypatch.setattr(installer, "_copy_package", failing_copy)
        failed = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert failed.status_code >= 400, failed.text

        assert local.get_record("component", SUITE) == suite_before
        assert local.get_record("skill", SKILL) == skill_before
        assert installed_skill.read_text(encoding="utf-8") == old_text
        record = (await client.get(f"/hub/scene-suites/{SUITE}/records?type=update")).json()["items"][0]
        assert record["status"] == "failed" and record["toVersion"] == "1.1.0"

        # Retried once the fault is gone: both come up to the new release, and nothing kept lingers.
        monkeypatch.setattr(installer, "_copy_package", original_copy)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/update", json={})).status_code == 200
        assert local.get_record("skill", SKILL).version == "1.1.0"
        assert "newer release" in installed_skill.read_text(encoding="utf-8")
        assert local.get_record("component", SUITE).version == "1.1.0"


async def test_sm33_a_prepared_secret_counts_by_the_secret_store(scene_root, secrets, monkeypatch):
    """#8: the check, the versions page and the update all go by the secret kept for the new
    version, so a record of prepared values that failed to save cannot leave the update
    passing its check and then the secret behind."""
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": "s3cret"})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {
            "asset_source": "扫描结果", "threshold": 0, "verbose": False, "region": "华东",
        }, "validate": True})
        assert saved.status_code == 200, saved.text
        newer = json.loads(json.dumps(DECLARATION))
        newer["fields"].append({"key": "token2", "label": "第二令牌", "type": "secret", "required": True})
        _write_root(scene_root, suite_version="1.1.0", declaration=newer)

        original = scene_store.update_config
        calls = {"n": 0}

        async def record_lost(suite_id, change):
            calls["n"] += 1
            raise RuntimeError("config store unavailable")

        monkeypatch.setattr(scene_store, "update_config", record_lost)
        with pytest.raises(Exception):
            await client.put(f"/hub/scene-suites/{SUITE}/config/prepared/secrets/token2",
                             json={"targetVersion": "1.1.0", "value": "second"})
        monkeypatch.setattr(scene_store, "update_config", original)
        assert calls["n"] == 1 and secrets.get(f"scene_config_prepared:{SUITE}:1.1.0:token2") == "second"

        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert check["ok"] is True, check
        assert check["prepared"]["token2"] == {"$secret": True, "set": True}
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text
        assert secrets.get(f"scene_config:{SUITE}:token2") == "second"
        assert f"scene_config_prepared:{SUITE}:1.1.0:token2" not in secrets
        suite = await _suite(client)
        assert suite["configured"] is True and suite["configState"] == "validated", suite["configState"]
        await scene_service.update_check(SUITE, ADMIN)


async def test_sm34_no_record_stays_running_after_its_operation(scene_root, secrets):
    """#11: a record whose operation no longer runs reads as interrupted, and an operation cancelled
    before it first ran still frees its suite, closes its stream and records its end."""
    import asyncio

    from flocks.hub.scenes import service as scene_service
    from flocks.server.routes import hub as hub_routes

    # A record left running by an earlier process (or a failed write of its end).
    stale = await scene_service.start_record(SUITE, "install", ADMIN, to_version="1.0.0")
    scene_service._RUNNING_RECORDS.discard(stale.id)
    async with _client() as client:
        items = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]
        shown = next(item for item in items if item["id"] == stale.id)
        assert shown["status"] == "cancelled" and "没有正常结束" in shown["reason"]
        # Another operation claiming the suite does not make it running again (#2: by the record's
        # own operation, not by whether its suite is busy) ...
        operation = scene_service.claim_operation(SUITE)
        try:
            items = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]
            assert next(item for item in items if item["id"] == stale.id)["status"] == "cancelled"
        finally:
            scene_service.release_operation(SUITE, operation)
        # ... while a record whose own work runs here reads as running, its suite claimed or not.
        running = await scene_service.start_record(SUITE, "validate", ADMIN)
        try:
            items = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]
            assert next(item for item in items if item["id"] == running.id)["status"] == "running"
        finally:
            await scene_service.finish_record(running, "success")

    # Cancelled before its first step: the suite is free, the stream ends, the end is recorded.
    operation = hub_routes._SceneOperation("component", SUITE, "install")
    token = set_current_auth_user(ADMIN)
    try:
        await operation.open(ADMIN)
    finally:
        reset_current_auth_user(token)
    assert SUITE in scene_service._RUNNING_OPERATIONS
    before = set(hub_routes._BACKGROUND_OPERATIONS)

    async def never(_emit):
        raise AssertionError("the operation must not run")

    response = hub_routes._stream_operation(operation, hub_routes.load_manifest("component", SUITE), never)
    (task,) = set(hub_routes._BACKGROUND_OPERATIONS) - before
    task.cancel()

    async def read_all():
        return [chunk async for chunk in response.body_iterator]

    body = await asyncio.wait_for(read_all(), 5)
    assert len(body) == 1 and '"event":"error"' in body[0]
    assert SUITE not in scene_service._RUNNING_OPERATIONS
    # The end is written by a task of its own: wait for it.
    for _ in range(200):
        if not (set(hub_routes._BACKGROUND_OPERATIONS) - before):
            break
        await asyncio.sleep(0.01)
    stored = [item for item in await scene_service.store.list_records(SUITE) if item.id == operation.record.id][0]
    assert stored.status == "cancelled"



async def test_sm35_pages_and_use_share_one_gate(scene_root, secrets, monkeypatch):
    """#12: the page gate reads the parts the way 立即使用 does (the catalog's state: files really
    there, or provided by the deployment), tells a broken instance record from none, and honours
    the workspace's own switch; 立即使用 refuses whatever the pages would."""
    from flocks.hub import local
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store
    from flocks.storage.storage import Storage

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config/secrets/api_token", json={"value": "s3cret"})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {
            "asset_source": "扫描结果", "threshold": 0, "verbose": False, "region": "华东",
        }, "validate": True})
        assert saved.status_code == 200 and (await _suite(client))["configured"] is True
        assert await scene_service.runtime_block(SUITE) is None

        # The skill's files went missing while its record stayed: not complete, for the pages and for use.
        skill = local.get_record("skill", SKILL)
        hidden = Path(skill.installPath).with_name(".gone-" + SKILL)
        Path(skill.installPath).rename(hidden)
        clear_catalog_caches()
        try:
            block = await scene_service.runtime_block(SUITE)
            assert block is not None and block[1] == "scene_incomplete", block
            assert (await client.post(f"/hub/scene-suites/{SUITE}/use")).status_code == 409
        finally:
            hidden.rename(Path(skill.installPath))
            clear_catalog_caches()
        assert await scene_service.runtime_block(SUITE) is None

        # A stored instance this version cannot read is not "installed before instances existed".
        key = scene_store._key("instance", SUITE)
        good = await Storage.get(key)
        await Storage.set(key, {"suiteId": SUITE, "configState": {"not": "a state"}})
        try:
            block = await scene_service.runtime_block(SUITE)
            assert block is not None and block[0] == 503, block
        finally:
            await Storage.set(key, good)

        # The workspace switched off on its own (this test suite has none: give it one).
        real_entry = scene_service._gate_entry

        async def with_workspace(suite_id):
            entry = await real_entry(suite_id)
            return entry._replace(workspaceId="demo_ui") if entry is not None and suite_id == SUITE else entry

        monkeypatch.setattr(scene_service, "_gate_entry", with_workspace)
        monkeypatch.setattr(scene_service, "_workspace_switched_off", lambda workspace_id: workspace_id == "demo_ui")
        block = await scene_service.runtime_block(SUITE)
        assert block is not None and block[1] == "scene_disabled", block


async def test_sm52_the_page_gate_reads_its_suite_again_only_when_its_files_move(scene_root, secrets, monkeypatch):
    """12.01: every request a scene page sends runs this gate, which listed every suite (each one's
    manifest, every workspace folder, every instance) and scanned every plugin's files again each
    time.  It reads the suite asked about (flocks.hub.catalog.scene_suite), again only when a file
    that suite or its parts are read from moved -- whoever moved it, telling the catalog nothing --
    and not because another plugin's files did."""
    from flocks.contracts.webui.store import WebUIPagesStore
    from flocks.hub import catalog, local
    from flocks.hub.scenes import service as scene_service

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    await _left_waiting()

    def listed(*_args, **_kwargs):
        raise AssertionError("the gate lists every suite or workspace")

    monkeypatch.setattr(scene_service, "_all_suites", listed)
    monkeypatch.setattr(WebUIPagesStore, "list_workspaces", listed)
    scans: list[int] = []
    readings: list[int] = []
    real_scan, real_reading = catalog._catalog_entries_cache_key, catalog._read_scene_view
    monkeypatch.setattr(catalog, "_catalog_entries_cache_key", lambda: scans.append(1) or real_scan())
    monkeypatch.setattr(catalog, "_read_scene_view", lambda: readings.append(1) or real_reading())
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"
    assert len(readings) == 1
    scanned = len(scans)
    for _ in range(5):
        assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"
    assert len(readings) == 1 and len(scans) == scanned  # no scan of every plugin per request
    # Another plugin added beside the suite's own: not looked at.
    other = local.install_dir("skill", "unrelated-skill", "global")
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: unrelated-skill\ndescription: x\n---\n", encoding="utf-8")
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"
    assert len(readings) == 1
    # A part's manifest removed in place (its folder stays), with no one telling the catalog.
    manifest = Path(local.get_record("skill", SKILL).installPath) / "SKILL.md"
    kept = manifest.read_bytes()
    manifest.unlink()
    try:
        assert (await scene_service.runtime_block(SUITE))[1] == "scene_incomplete"
        assert len(readings) == 2
    finally:
        manifest.write_bytes(kept)
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"
    assert len(readings) == 3


async def test_sm53_a_dependency_deleted_from_its_own_page_closes_the_gate_at_once(scene_root, secrets):
    """The skill, workflow, agent and tool pages remove a plugin without telling the catalog: they
    delete its folder and its record.  The gate sees the scene incomplete on the first request
    after, and complete again on the first one after the skill is back."""
    import shutil

    from flocks.hub import local
    from flocks.hub.scenes import service as scene_service
    from flocks.server.routes import skill as skill_routes

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    await _left_waiting()
    skills = FastAPI()
    skills.include_router(skill_routes.router)
    skills.dependency_overrides[require_user] = lambda: ADMIN
    record = local.get_record("skill", SKILL)
    folder = Path(record.installPath)
    kept = folder.with_name(".kept-" + SKILL)
    shutil.copytree(folder, kept)
    clear_catalog_caches()
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"
    async with AsyncClient(transport=ASGITransport(app=skills), base_url="http://test") as client:
        assert (await client.delete(f"/skills/{SKILL}")).status_code == 204
    assert not folder.exists() and local.get_record("skill", SKILL) is None
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_incomplete"
    # Put back as an install does: the folder, then its record.
    kept.rename(folder)
    local.save_installed_record(record)
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"


async def test_sm54_a_tool_part_losing_the_last_payload_below_its_folder_closes_the_gate_at_once(scene_root, secrets):
    """A tool is installed while a payload is anywhere below its folder (local.has_install_payload).
    The last one removed from a subfolder -- the tool's folder and record kept, no one telling the
    catalog -- leaves the scene incomplete on the first request after; one put back there completes
    it on the first request after."""
    from flocks.hub import local
    from flocks.hub.scenes import service as scene_service

    tool = "demo-tool"
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    await _left_waiting()
    # The suite also needs a tool, installed here with its payload in a subfolder.
    manifest_file = scene_root / "plugins/components" / SUITE / "manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest["components"].append({"type": "tool", "id": tool})
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    tool_manifest = _manifest("tool", tool, entrypoints=["nested/query.py"])
    (scene_root / "plugins/tools" / tool).mkdir(parents=True)
    (scene_root / "plugins/tools" / tool / "manifest.json").write_text(json.dumps(tool_manifest, ensure_ascii=False), encoding="utf-8")
    index = json.loads((scene_root / "index.json").read_text(encoding="utf-8"))
    index["plugins"].append({key: tool_manifest[key] for key in ("id", "type", "name", "nameCn", "version", "category", "tags", "useCases", "trust", "edition")}
                            | {"manifestPath": f"plugins/tools/{tool}/manifest.json"})
    (scene_root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    folder = local.install_dir("tool", tool)
    payload = folder / "nested" / "query.py"
    payload.parent.mkdir(parents=True)
    payload.write_text("# demo tool\n", encoding="utf-8")
    local.save_installed_record(local.make_record(plugin_type="tool", plugin_id=tool, version="1.0.0",
                                                  source="bundled:fixture", install_path=folder))
    clear_catalog_caches()
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"
    payload.unlink()  # the tool's folder does not move; its subfolder does
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_incomplete"
    (payload.parent / "restored.py").write_text("# demo tool\n", encoding="utf-8")
    assert (await scene_service.runtime_block(SUITE))[1] == "scene_not_configured"


def _add_scene(root: Path, suite_id: str) -> None:
    """A second installable scene of the test root: a copy of the demo scene under another id."""
    import shutil

    folder = root / "plugins/components" / suite_id
    shutil.copytree(root / "plugins/components" / SUITE, folder)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest.update(id=suite_id, name=suite_id, nameCn=f"{suite_id} 中文",
                    source={"kind": "bundled", "path": f"plugins/components/{suite_id}"})
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    component = json.loads((folder / "component.json").read_text(encoding="utf-8"))
    component["id"] = suite_id
    (folder / "component.json").write_text(json.dumps(component), encoding="utf-8")
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    entry = dict(next(item for item in index["plugins"] if item["id"] == SUITE))
    entry.update(id=suite_id, name=suite_id, nameCn=manifest["nameCn"], manifestPath=f"plugins/components/{suite_id}/manifest.json")
    index["plugins"].append(entry)
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()


class _RexSaves:
    """Rex saving one scene's configuration in one conversation, as the signed-in admin."""

    def __init__(self, conversation: _Conversation, session_id: str = "ses_order"):
        self.conversation = conversation
        self.ctx = _Ctx(session_id)

    async def pending(self, suite_id: str, values: dict) -> bool:
        import flocks.tool.scene as scene_tool

        token = set_current_auth_user(ADMIN)
        try:
            result = await scene_tool.scene_config_tool(self.ctx, action="save", suite_id=suite_id, values=values)
        finally:
            reset_current_auth_user(token)
        assert result.success, result.error
        return bool(result.metadata["scene"].get("pending"))

    @staticmethod
    async def version(suite_id: str = SUITE) -> int:
        from flocks.hub.scenes import service as scene_service

        return (await scene_service.config_view(suite_id, ADMIN)).version


async def _rex(scene_root: Path, monkeypatch, *extra_scenes: str) -> _RexSaves:
    _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
        {"key": "region", "label": "区域", "type": "string"},
    ]})
    for suite_id in extra_scenes:
        _add_scene(scene_root, suite_id)
    async with _client() as client:
        for suite_id in (SUITE, *extra_scenes):
            installed = await client.post(f"/hub/plugins/component/{suite_id}/install", json={})
            assert installed.status_code == 200, (suite_id, installed.text)
    return _RexSaves(_Conversation(monkeypatch))


async def test_sm36_rex_reply_counts_by_the_servers_order(scene_root, secrets, monkeypatch):
    """#5: the reply counts when the server keeps it after the proposal, however the ids sort."""
    rex = await _rex(scene_root, monkeypatch)
    rex.conversation.say("zz", "把区域设成华北")
    assert await rex.pending(SUITE, {"region": "华北"}) is True
    rex.conversation.say("aa", "确认保存")
    assert await rex.pending(SUITE, {"region": "华北"}) is False
    assert await rex.version() == 1


async def test_sm36_one_reply_one_save_in_the_conversation(scene_root, secrets, monkeypatch):
    """#5: two scenes proposed in one conversation, one reply: it confirms one save, not one per scene."""
    import asyncio

    import flocks.tool.scene as scene_tool
    from flocks.hub.scenes import store as scene_store

    other = "demo-scene-two"
    rex = await _rex(scene_root, monkeypatch, other)
    rex.conversation.say("m1", "两个场景的区域都设成华南")
    assert await rex.pending(SUITE, {"region": "华南"}) is True
    assert await rex.pending(other, {"region": "华南"}) is True
    rex.conversation.say("m2", "确认保存")
    original_recall = scene_store.recall_intent

    async def slow_recall(scope, key):
        found = await original_recall(scope, key)
        if scope == scene_tool._CONFIRMATION_SCOPE:
            await asyncio.sleep(0.05)  # the other call looks at the same reply meanwhile
        return found

    monkeypatch.setattr(scene_store, "recall_intent", slow_recall)
    outcomes = await asyncio.gather(rex.pending(SUITE, {"region": "华南"}), rex.pending(other, {"region": "华南"}))
    monkeypatch.setattr(scene_store, "recall_intent", original_recall)
    assert sorted(outcomes) == [False, True]
    assert await rex.version(SUITE) + await rex.version(other) == 1
    # Nobody waits on the conversation any more: its lock is gone.
    assert not getattr(scene_tool, "_SESSION_LOCKS", {})


async def test_sm36_a_proposal_without_its_place_is_never_answered(scene_root, secrets, monkeypatch):
    """#5: proposed while the conversation could not be read, the proposal has no place in it: no reply answers it."""
    rex = await _rex(scene_root, monkeypatch)
    rex.conversation.say("m1", "区域设成华中")
    rex.conversation.unreadable = True
    assert await rex.pending(SUITE, {"region": "华中"}) is True
    rex.conversation.unreadable = False
    rex.conversation.say("m2", "确认保存")
    assert await rex.pending(SUITE, {"region": "华中"}) is True
    assert await rex.version() == 0
    rex.conversation.say("m3", "确认保存")
    assert await rex.pending(SUITE, {"region": "华中"}) is False
    assert await rex.version() == 1


async def test_sm36_an_update_in_between_voids_the_proposal(scene_root, secrets, monkeypatch):
    """#5: the scene updated between the proposal and the reply (same configuration version): the values
    were proposed for the old package and wait for a new confirmation."""
    rex = await _rex(scene_root, monkeypatch)
    rex.conversation.say("m1", "区域改成西北")
    assert await rex.pending(SUITE, {"region": "西北"}) is True
    _bump(scene_root, "component", SUITE, "1.1.0")
    async with _client() as client:
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text
    assert await rex.version() == 0
    rex.conversation.say("m2", "确认保存")
    assert await rex.pending(SUITE, {"region": "西北"}) is True
    assert await rex.version() == 0
    rex.conversation.say("m3", "确认保存")
    assert await rex.pending(SUITE, {"region": "西北"}) is False
    assert await rex.version() == 1


_REGION_OWNER = {"schemaVersion": "scene.config.v1", "fields": [
    {"key": "region", "label": "区域", "type": "string"},
    {"key": "owner", "label": "负责人", "type": "string"},
]}
_REGION_ONLY = {"schemaVersion": "scene.config.v1", "fields": [
    {"key": "region", "label": "区域", "type": "string"},
]}


async def test_sm37_an_install_over_a_copy_of_unknown_version_is_checked(scene_root, secrets):
    """#7: an install over a copy with no install record replaces a version nobody can tell: the saved
    configuration is checked against what it brings, like an update's."""
    from flocks.hub import local

    _write_root(scene_root, declaration=_REGION_OWNER, inline=True)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北", "owner": "安全组"}})
        assert saved.status_code == 200, saved.text
        readme = Path(local.get_record("component", SUITE).installPath) / "README.md"
        # A copy from before install records existed (the copy itself carries no manifest, no version).
        local.remove_installed_record("component", SUITE)
        _write_root(scene_root, suite_version="1.1.0", declaration=_REGION_ONLY, inline=True)
        with (scene_root / "plugins/components" / SUITE / "README.md").open("a", encoding="utf-8") as handle:
            handle.write("\n1.1.0\n")
        refused = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "scene_update_config_incompatible"
        assert "1.1.0" not in readme.read_text(encoding="utf-8")
        assert local.get_record("component", SUITE) is None
        assert (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()["values"] == {"region": "华北", "owner": "安全组"}


async def test_sm37_the_staged_package_is_the_one_checked(scene_root, secrets, monkeypatch):
    """#7: the check before an update read one declaration (an extension's listing, say); the package
    staged for the operation declares another: it is checked again just before its files go in."""
    from flocks.hub import local
    from flocks.hub.scenes import service as scene_service

    _write_root(scene_root, declaration=_REGION_OWNER)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        values = {"region": "华北", "owner": "安全组"}
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": values})).status_code == 200
        _write_root(scene_root, suite_version="1.1.0", declaration=_REGION_ONLY)
        # What the check before the switch is shown: a version that keeps both fields.
        monkeypatch.setattr(scene_service, "_new_declaration", lambda suite_id: (scene_meta.parse_declaration(_REGION_OWNER, "listing"), True))
        assert (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()["ok"] is True
        refused = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "scene_update_config_incompatible"
        assert local.get_record("component", SUITE).version == "1.0.0"
        assert (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()["values"] == values
        record = (await client.get(f"/hub/scene-suites/{SUITE}/records?type=update")).json()["items"][0]
        assert record["status"] == "cancelled" and record["reason"], record


async def test_sm37_a_version_that_moved_after_the_check_is_not_installed(scene_root, secrets, monkeypatch):
    """#7: the catalog moved to yet another version between the check and the staging: nothing is
    installed under the version that was checked; a retry checks and installs the new one."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=_REGION_ONLY)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        _bump(scene_root, "component", SUITE, "1.1.0")
        original_plan = installer.build_plan
        moved = {"done": False}

        def plan_after_a_move(plugin_type, plugin_id, scope="global"):
            if not moved["done"] and (plugin_type, plugin_id) == ("component", SUITE):
                moved["done"] = True
                _bump(scene_root, "component", SUITE, "1.2.0")
            return original_plan(plugin_type, plugin_id, scope)

        monkeypatch.setattr(installer, "build_plan", plan_after_a_move)
        refused = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "scene_package_changed"
        assert local.get_record("component", SUITE).version == "1.0.0"
        retried = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert retried.status_code == 200, retried.text
        assert local.get_record("component", SUITE).version == "1.2.0"


def _add_skill(root: Path, skill_id: str) -> None:
    """Another skill in the test root (as another user's private scene would bring one)."""
    skill = _manifest("skill", skill_id, entrypoints=["SKILL.md"])
    folder = root / skill["source"]["path"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(skill, ensure_ascii=False), encoding="utf-8")
    (folder / "SKILL.md").write_text(f"---\nname: {skill_id}\ndescription: someone else's\n---\n# {skill_id}\n", encoding="utf-8")
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    index["plugins"].append({
        "id": skill_id, "type": "skill", "name": skill_id, "nameCn": skill["nameCn"], "version": skill["version"],
        "category": skill["category"], "tags": skill["tags"], "useCases": skill["useCases"], "trust": "official",
        "edition": "oss", "manifestPath": f"{skill['source']['path']}/manifest.json",
    })
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()


def _stage_with_extra_part(monkeypatch, root: Path, tmp_path: Path, part: tuple[str, str]) -> None:
    """Operations stage a package of the suite that references one more part than the catalog lists
    (what an extension delivers can differ from its listing, or the listing moved meanwhile)."""
    import shutil
    from contextlib import asynccontextmanager

    from flocks.hub import providers
    from flocks.hub.models import HubPluginManifest

    staged_dir = tmp_path / "staged" / SUITE
    shutil.copytree(root / "plugins/components" / SUITE, staged_dir)
    raw = json.loads((staged_dir / "manifest.json").read_text(encoding="utf-8"))
    raw["components"] = [*raw["components"], {"type": part[0], "id": part[1]}]
    (staged_dir / "manifest.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    (staged_dir / "component.json").write_text(json.dumps({
        "schemaVersion": "hub.component.v1", "id": SUITE, "components": raw["components"],
    }), encoding="utf-8")
    staged = HubPluginManifest.model_validate(raw)

    @asynccontextmanager
    async def operation(plugin_type, plugin_id):
        token = providers._STAGE.set({("component", SUITE): (staged_dir, staged)})
        try:
            yield
        finally:
            providers._STAGE.reset(token)

    monkeypatch.setattr(providers, "operation", operation)


async def test_sm38_the_preview_checks_the_parts_it_plans(scene_root, tmp_path, monkeypatch):
    """#2: the preview's plan is of the staged package: a hidden part it references is refused,
    and neither the plan nor the refusal names it."""
    hidden = "someone-elses-skill"
    _write_root(scene_root, declaration=None)
    _add_skill(scene_root, hidden)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    _stage_with_extra_part(monkeypatch, scene_root, tmp_path, ("skill", hidden))
    policy = _HideFromEveryone({("skill", hidden)})
    register_hub_access_policy(policy)
    try:
        async with _client() as client:
            preview = await client.post(f"/hub/plugins/component/{SUITE}/update/preview", json={})
            assert preview.status_code == 409, preview.text
            assert preview.json()["detail"]["code"] == "scene_component_unavailable"
            assert hidden not in preview.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm38_an_operation_checks_the_parts_it_installs(scene_root, tmp_path, monkeypatch):
    """#2: an update installs the staged package: a hidden part it references is refused before any
    file moves, without naming it."""
    from flocks.hub import local

    hidden = "someone-elses-skill"
    _write_root(scene_root, declaration=None)
    _add_skill(scene_root, hidden)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    before = local.get_record("component", SUITE)
    _stage_with_extra_part(monkeypatch, scene_root, tmp_path, ("skill", hidden))
    policy = _HideFromEveryone({("skill", hidden)})
    register_hub_access_policy(policy)
    try:
        async with _client() as client:
            # The streamed update plans the staged package before it starts: refused there, as JSON.
            for path in ("update", "update/stream", "install", "install/stream"):
                response = await client.post(f"/hub/plugins/component/{SUITE}/{path}", json={})
                if response.headers.get("content-type", "").startswith("text/event-stream"):
                    events = _events(response.text)
                    assert events[-1]["event"] == "error", (path, response.text)
                    assert events[-1]["message"] == "场景引用的组件当前不可用，未安装。", (path, events[-1])
                else:
                    assert response.status_code == 409, (path, response.text)
                    assert response.json()["detail"]["code"] == "scene_component_unavailable"
                assert hidden not in response.text, path
            assert local.get_record("skill", hidden) is None
            assert local.get_record("component", SUITE) == before
    finally:
        unregister_hub_access_policy(policy)


async def test_sm37_a_release_that_moves_after_its_checks_is_not_recorded_under_it(scene_root, secrets):
    """#7: the checks passed for the planned version; the release moves before its files are copied:
    the install stops (nothing changes) instead of recording the files under the other version."""
    from flocks.hub import installer, local
    from flocks.hub.update_protection import UpdateConfirmationRequired

    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    _bump(scene_root, "component", SUITE, "1.1.0")
    checked: list[str] = []

    async def check_then_move(manifest, _src):
        checked.append(manifest.version)
        _bump(scene_root, "component", SUITE, "1.2.0")

    with pytest.raises((RuntimeError, UpdateConfirmationRequired)):
        await installer.update_plugin("component", SUITE, before_files=check_then_move)
    assert checked == ["1.1.0"]
    assert local.get_record("component", SUITE).version == "1.0.0"

    # Moved after the last plan too: the copy itself refuses a release other than the planned one.
    plan = installer.build_plan("component", SUITE)
    _bump(scene_root, "component", SUITE, "1.3.0")
    with pytest.raises(RuntimeError, match="Official package changed during update"):
        await installer._install_plugin("component", SUITE, protection_plan=plan)
    assert local.get_record("component", SUITE).version == "1.0.0"



class _PublishedDuringRead:
    """A policy whose hidden set grows while a route is reading: another user's private plugin
    published right then (owned before it is listed, as the edition's local scenes do)."""

    def __init__(self):
        self.hidden: set[tuple[str, str]] = set()

    async def hidden_plugins(self, user):
        return set(self.hidden)


async def test_sm39_routes_read_first_and_ask_who_may_see_after(scene_root, monkeypatch):
    """登记表与目录同快照: what a route answers with is read before it asks what is hidden, so a
    plugin published between the two is hidden by the time the route asks."""
    from flocks.server.routes import hub as hub_routes

    policy = _PublishedDuringRead()
    register_hub_access_policy(policy)
    fresh = "fresh-private"

    def publish() -> None:
        if ("skill", fresh) not in policy.hidden:
            policy.hidden.add(("skill", fresh))
            _add_skill(scene_root, fresh)

    original_list = hub_routes.list_catalog

    def listing_while_publishing(*args, **kwargs):
        publish()
        return original_list(*args, **kwargs)

    monkeypatch.setattr(hub_routes, "list_catalog", listing_while_publishing)
    try:
        async with _client(MEMBER) as client:
            listed = await client.get("/hub/catalog")
            assert listed.status_code == 200 and fresh not in listed.text
            policy.hidden.clear()
            paged = await client.get("/hub/catalog", params={"limit": 50})
            assert paged.status_code == 200 and fresh not in paged.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm39_a_file_read_while_its_plugin_is_published_is_not_handed_out(scene_root, monkeypatch):
    from flocks.server.routes import hub as hub_routes

    policy = _PublishedDuringRead()
    register_hub_access_policy(policy)
    fresh = "fresh-private"
    _add_skill(scene_root, fresh)
    original_read = hub_routes.read_file_content

    def reading_while_publishing(plugin_type, plugin_id, path):
        # Its owner made it private (published a private version) while this read ran.
        policy.hidden.add(("skill", fresh))
        return original_read(plugin_type, plugin_id, path)

    monkeypatch.setattr(hub_routes, "read_file_content", reading_while_publishing)
    try:
        async with _client(MEMBER) as client:
            content = await client.get(f"/hub/plugins/skill/{fresh}/files/content", params={"path": "SKILL.md"})
            assert content.status_code == 404 and "someone else" not in content.text, content.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm39_a_plan_is_checked_after_it_is_made(scene_root, tmp_path, monkeypatch):
    from flocks.server.routes import hub as hub_routes

    hidden = "someone-elses-skill"
    _write_root(scene_root, declaration=None)
    _add_skill(scene_root, hidden)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    _stage_with_extra_part(monkeypatch, scene_root, tmp_path, ("skill", hidden))
    policy = _PublishedDuringRead()
    register_hub_access_policy(policy)
    original_preview = hub_routes.preview_plan

    async def planning_while_publishing(*args, **kwargs):
        plan = await original_preview(*args, **kwargs)
        # The part it would install became another user's private one while the plan was made.
        policy.hidden.add(("skill", hidden))
        return plan

    monkeypatch.setattr(hub_routes, "preview_plan", planning_while_publishing)
    try:
        async with _client() as client:
            preview = await client.post(f"/hub/plugins/component/{SUITE}/update/preview", json={})
            assert preview.status_code == 409 and preview.json()["detail"]["code"] == "scene_component_unavailable"
            assert hidden not in preview.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm32_a_later_child_failing_leaves_the_restored_child_in_place(scene_root, secrets, monkeypatch):
    """BUG-005 (round 4): the suite updates skill A, then its new required skill B fails to go in:
    A comes back once -- its old files stay in place (a second, outer rollback does not take them
    out again) and its record is the old one."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    skill_before = local.get_record("skill", SKILL)
    installed_skill = Path(skill_before.installPath) / "SKILL.md"
    old_text = installed_skill.read_text(encoding="utf-8")

    second = "demo-skill-two"
    _add_skill(scene_root, second)
    _bump(scene_root, "skill", SKILL, "1.1.0", "---\nname: demo-skill\ndescription: newer\n---\n# newer release\n")
    _bump(scene_root, "component", SUITE, "1.1.0")
    suite_dir = scene_root / "plugins/components" / SUITE
    components = [{"type": "skill", "id": SKILL}, {"type": "skill", "id": second}]
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["components"] = components
    (suite_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (suite_dir / "component.json").write_text(json.dumps({
        "schemaVersion": "hub.component.v1", "id": SUITE, "components": components,
    }), encoding="utf-8")
    clear_catalog_caches()
    original_copy = installer._copy_package

    def failing_copy(src, dst, **kwargs):
        if Path(dst).name == second:
            raise PermissionError(13, "Permission denied", str(dst))
        return original_copy(src, dst, **kwargs)

    monkeypatch.setattr(installer, "_copy_package", failing_copy)
    async with _client() as client:
        failed = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
    assert failed.status_code >= 400, failed.text
    assert installed_skill.is_file(), "the restored skill was taken out again"
    assert installed_skill.read_text(encoding="utf-8") == old_text
    assert local.get_record("skill", SKILL) == skill_before
    assert local.get_record("skill", second) is None
    assert local.get_record("component", SUITE).version == "1.0.0"


async def test_sm36_a_call_that_waited_decides_on_the_latest_reply(scene_root, secrets, monkeypatch):
    """#5 (round 4): a save that read 「确认保存」 and then waited for the conversation's lock does not
    save when the user said something else meanwhile: it decides on what is there once it holds the lock."""
    import asyncio

    import flocks.tool.scene as scene_tool

    rex = await _rex(scene_root, monkeypatch)
    rex.conversation.say("m1", "区域设成华北")
    assert await rex.pending(SUITE, {"region": "华北"}) is True
    rex.conversation.say("m2", "确认保存")
    async with scene_tool.session_lock(rex.ctx.session_id):
        waiting = asyncio.create_task(rex.pending(SUITE, {"region": "华北"}))
        await asyncio.sleep(0.05)
        rex.conversation.say("m3", "等一下，先别保存")
    assert await asyncio.wait_for(waiting, 5) is True
    assert await rex.version() == 0


async def test_sm37_the_staged_version_decides_whether_versions_change(scene_root, secrets, monkeypatch):
    """#7 (round 4): the catalog could not say the latest version when the install opened; the
    package staged is another version than the installed one: its declaration is checked."""
    from flocks.hub import local
    from flocks.server.routes import hub as hub_routes

    _write_root(scene_root, declaration=_REGION_OWNER)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        values = {"region": "华北", "owner": "安全组"}
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": values})).status_code == 200
    _write_root(scene_root, suite_version="1.1.0", declaration=_REGION_ONLY)

    def unreadable(*_args, **_kwargs):
        raise OSError("catalog unreadable right now")

    monkeypatch.setattr(hub_routes, "load_manifest", unreadable)
    async with _client() as client:
        refused = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "scene_update_config_incompatible"
    assert local.get_record("component", SUITE).version == "1.0.0"


async def test_sm37_replacing_a_copy_of_unknown_version_is_committed_as_an_update(scene_root, secrets):
    """#7/#8 (round 4): an install over a copy with no record was checked like an update; it is
    committed like one too -- the values prepared for the new version join the configuration."""
    from flocks.hub import local

    _write_root(scene_root, declaration=_REGION_ONLY)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}})).status_code == 200
        local.remove_installed_record("component", SUITE)
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "owner", "label": "负责人", "type": "string", "required": True},
        ]})
        prepared = await client.put(f"/hub/scene-suites/{SUITE}/config/prepared", json={"targetVersion": "1.1.0", "values": {"owner": "安全组"}})
        assert prepared.status_code == 200, prepared.text
        installed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert installed.status_code == 200, installed.text
        config = (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()
        assert config["values"] == {"region": "华北", "owner": "安全组"}, config


async def test_sm37_the_declaration_kept_is_the_staged_packages(scene_root, secrets, tmp_path, monkeypatch):
    """#7 (round 4): what the instance keeps as the installed version's declaration is what the
    staged package declared (the one checked), not what the catalog says once the staging is gone."""
    import shutil
    from contextlib import asynccontextmanager

    from flocks.hub import providers
    from flocks.hub.models import HubPluginManifest
    from flocks.hub.scenes import store as scene_store

    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    _bump(scene_root, "component", SUITE, "1.1.0")
    staged_dir = tmp_path / "staged" / SUITE
    shutil.copytree(scene_root / "plugins/components" / SUITE, staged_dir)
    raw = json.loads((staged_dir / "manifest.json").read_text(encoding="utf-8"))
    raw["scene"] = {**raw.get("scene", {}), "config": _REGION_ONLY}
    (staged_dir / "manifest.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    staged = HubPluginManifest.model_validate(raw)

    @asynccontextmanager
    async def operation(plugin_type, plugin_id):
        token = providers._STAGE.set({("component", SUITE): (staged_dir, staged)})
        try:
            yield
        finally:
            providers._STAGE.reset(token)

    monkeypatch.setattr(providers, "operation", operation)
    async with _client() as client:
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text
    instance = await scene_store.get_instance(SUITE)
    assert instance.installedVersion == "1.1.0"
    assert instance.installedDeclared is True
    assert [field["key"] for field in instance.installedDeclaration["fields"]] == ["region"]


async def test_sm35_a_session_reference_answers_by_the_same_gate(scene_root, secrets):
    """#12 (round 4): referencing a scene from a session reads its instance strictly too: one stored
    but unreadable is not taken for an old install's (refused 503)."""
    from flocks.hub.scenes import store as scene_store
    from flocks.storage.storage import Storage

    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await Storage.set(scene_store._key("instance", SUITE), {"suiteId": SUITE, "enabled": "not-a-boolean", "configState": 7})
        refused = await client.post(f"/hub/scene-suites/{SUITE}/sessions/ses_anything")
        assert refused.status_code == 503, refused.text
        assert refused.json()["detail"]["code"] == "scene_state_unknown"


async def test_sm35_the_workspace_asked_for_is_the_one_checked(scene_root, monkeypatch):
    """#12 (round 4): a page of a suite's second workspace is refused when that workspace is switched
    off, not only when the suite's first one is."""
    from flocks.hub.scenes import service as scene_service
    from flocks.server.routes import webui as webui_routes

    async def installed_suite(suite_id):
        from types import SimpleNamespace

        return SimpleNamespace(installed=True, state="installed", workspaceId="first_ui") if suite_id == SUITE else None

    monkeypatch.setattr(scene_service, "_gate_entry", installed_suite)
    monkeypatch.setattr(scene_service, "_workspace_switched_off", lambda workspace_id: workspace_id == "second_ui")
    closed = await webui_routes._closed_scene_workspaces({"first_ui", "second_ui"}, {"first_ui": SUITE, "second_ui": SUITE})
    assert set(closed) == {"second_ui"} and closed["second_ui"][1] == "scene_disabled", closed


async def test_sm35_a_scene_workspace_whose_owner_cannot_be_read_stays_closed(scene_root, monkeypatch):
    """#12 (round 4): one suite's manifest cannot be read, so which workspaces it ships is unknown: a
    scene workspace no readable suite owns is closed (503), not served without the scene gate."""
    from types import SimpleNamespace

    from flocks.hub import catalog
    from flocks.server.routes import webui as webui_routes

    class _Store:
        def list_workspaces(self, enabled_only: bool = False):
            return [SimpleNamespace(id="orphan_ui", placement="sceneWorkspace"), SimpleNamespace(id="bench_ui", placement="aiWorkbench")]

    monkeypatch.setattr(webui_routes, "_store", _Store())
    monkeypatch.setattr(catalog, "unreadable_suites", lambda: {"broken-suite"})
    closed = await webui_routes._closed_scene_workspaces({"orphan_ui", "bench_ui"}, {})
    assert set(closed) == {"orphan_ui"} and closed["orphan_ui"][0] == 503, closed
    # Every suite readable: an unowned scene workspace is a leftover, as before.
    monkeypatch.setattr(catalog, "unreadable_suites", lambda: set())
    assert await webui_routes._closed_scene_workspaces({"orphan_ui"}, {}) == {}


async def test_sm38_a_plan_sent_back_or_failed_names_no_hidden_part(scene_root, monkeypatch):
    """#2 (round 4): the plan the installer sends back for confirmation (made just then) and the
    message of a plan that failed name no part hidden from the user."""
    from flocks.hub.update_protection import UpdateConfirmationRequired
    from flocks.server.routes import hub as hub_routes

    hidden = "someone-elses-skill"
    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    policy = _HideFromEveryone({("skill", hidden)})
    register_hub_access_policy(policy)

    async def confirm_first(*_args, **_kwargs):
        raise UpdateConfirmationRequired({"type": "component", "id": SUITE, "token": "t", "requiresConfirmation": True,
                                          "items": [{"type": "skill", "id": hidden, "name": hidden}]})

    async def failing_plan(*_args, **_kwargs):
        raise RuntimeError(f"skill {hidden} is delivered as a sealed package, and this installation has no package for it")

    try:
        monkeypatch.setattr(hub_routes, "update_plugin", confirm_first)
        async with _client() as client:
            sent_back = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
            assert sent_back.status_code == 409 and hidden not in sent_back.text, sent_back.text
            assert sent_back.json()["detail"]["code"] == "scene_component_unavailable"
            monkeypatch.setattr(hub_routes, "preview_plan", failing_plan)
            failed = await client.post(f"/hub/plugins/component/{SUITE}/update/preview", json={})
            assert failed.status_code == 422 and hidden not in failed.text, failed.text
    finally:
        unregister_hub_access_policy(policy)


def test_sm35_an_installed_suite_whose_manifest_is_unreadable_still_owns_its_workspace(scene_root, monkeypatch, tmp_path):
    """#12 (round 4): when a suite's manifest cannot be read now, the copy installed here still tells
    which workspaces it ships (component.json); only when neither can be read is its owner unknown."""
    from types import SimpleNamespace

    from flocks.hub import catalog

    installed = tmp_path / "installed-suite"
    installed.mkdir()
    (installed / "component.json").write_text(json.dumps({"id": "sealed-suite", "components": [{"type": "webui", "id": "sealed_ui"}]}), encoding="utf-8")
    entries = [SimpleNamespace(type="component", id="sealed-suite", installPath=str(installed), state="installed", guidedInstall=None),
               SimpleNamespace(type="component", id="announced-suite", installPath=None, state="available", guidedInstall=None)]
    monkeypatch.setattr(catalog, "_catalog_entries_snapshot", lambda: entries)

    def unreadable(_kind, _plugin_id):
        raise RuntimeError("the sealed source cannot be listed right now")

    monkeypatch.setattr(catalog, "load_manifest", unreadable)
    assert catalog.scene_suite_workspace_owners() == {"sealed_ui": "sealed-suite"}
    assert catalog.unreadable_suites() == set()
    (installed / "component.json").unlink()
    assert catalog.unreadable_suites() == {"sealed-suite"}


async def test_sm32_a_child_whose_original_was_not_kept_keeps_the_record_of_its_files(scene_root, tmp_path):
    """BUG-005 (round 5): a child updated by the suite whose original files were not kept stays as it
    is -- and so does its record (the record of the new files, not the old one over them)."""
    from flocks.hub import installer, local

    target = tmp_path / "skills" / "kept-skill"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("new release\n", encoding="utf-8")
    newer = local.make_record(plugin_type="skill", plugin_id="kept-skill", version="1.1.0",
                              source="bundled:plugins/skills/kept-skill", install_path=target)
    older = newer.model_copy(update={"version": "1.0.0"})
    local.save_installed_record(newer)
    plan = {"items": [{"type": "skill", "id": "kept-skill", "_roots": {"package": str(target)},
                       "_retainedRoots": {"package": tmp_path / "retained" / "missing"},
                       "_current": {"package/SKILL.md": "sha256:old"}}]}
    updated = [("skill", "kept-skill", older)]
    with pytest.raises(RuntimeError, match="not kept"):
        await installer._restore_updated_refs(updated, plan, recovery_root=tmp_path / "recovery")
    assert (target / "SKILL.md").read_text(encoding="utf-8") == "new release\n"
    assert local.get_record("skill", "kept-skill").version == "1.1.0"
    assert updated == []


async def test_sm38_an_error_is_shown_only_once_it_is_known_to_name_nothing_hidden(scene_root, monkeypatch):
    """#2 (round 5): when who may see what cannot be read, a suite operation's error says nothing of itself."""
    from flocks.server.routes import hub as hub_routes

    async def unreadable():
        raise RuntimeError("access policy unavailable")

    monkeypatch.setattr(hub_routes, "_hidden_for_current_user", unreadable)
    shown = await hub_routes._redacted("component", SUITE, "skill someone-elses-skill failed to unseal")
    assert shown == hub_routes._FAILED_UNSHOWN and "someone-elses-skill" not in shown


async def test_sm37_a_copy_of_unknown_version_is_compared_by_its_own_declaration_file(scene_root, secrets):
    """#7 (round 5): no record tells the installed version; the copy's own config.schema.json is its
    declaration, not the catalog's newer manifest declaring inline."""
    from flocks.hub import local
    from flocks.hub.scenes import store as scene_store

    _write_root(scene_root, declaration=_REGION_OWNER)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}})).status_code == 200
        local.remove_installed_record("component", SUITE)
        await scene_store.delete_instance(SUITE)
        _write_root(scene_root, suite_version="1.1.0", declaration=_REGION_ONLY, inline=True)
        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert check["ok"] is False and "owner" in check["incompatible"], check


async def test_sm37_a_reinstall_with_another_declaration_is_checked_again(scene_root, secrets):
    """#7 (rounds 5-6): the same version reinstalled brings a declaration with a new required field:
    it is checked like an update before any file moves (refused while the field is missing), and a
    declaration that cannot be read does not replace a copy in use."""
    from flocks.hub import local

    _write_root(scene_root, declaration=_REGION_ONLY)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}, "validate": True})
        assert saved.status_code == 200 and (await _suite(client))["configState"] == "validated"
        installed_at = local.get_record("component", SUITE).installedAt
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "owner", "label": "负责人", "type": "string", "required": True},
        ]})
        refused = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_update_config_required", refused.text
        assert local.get_record("component", SUITE).installedAt == installed_at  # no file moved
        assert (await _suite(client))["configState"] == "validated"
        (scene_root / "plugins" / "components" / SUITE / "config.schema.json").write_text("{not json", encoding="utf-8")
        clear_catalog_caches()
        broken = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert broken.status_code == 409 and broken.json()["detail"]["code"] == "scene_declaration_invalid", broken.text
        assert local.get_record("component", SUITE).installedAt == installed_at


async def test_sm37_a_reinstall_over_an_instance_that_kept_no_declaration_is_checked_too(scene_root, secrets):
    """#7 (round 7): an instance made before declarations were kept with it (or for a copy found
    installed) has nothing recorded to compare with: the copy in place speaks for it, by its own
    files, before they are replaced."""
    from flocks.hub import local
    from flocks.hub.scenes import store as scene_store

    def forget(instance):
        return instance.model_copy(update={"installedDeclared": None, "installedDeclaration": None})

    more = {"schemaVersion": "scene.config.v1", "fields": [
        {"key": "region", "label": "区域", "type": "string"},
        {"key": "owner", "label": "负责人", "type": "string", "required": True},
    ]}
    _write_root(scene_root, declaration=_REGION_ONLY)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}, "validate": True})
        assert saved.status_code == 200 and (await _suite(client))["configState"] == "validated"
        await scene_store.update_instance(SUITE, forget)
        installed_at = local.get_record("component", SUITE).installedAt

        # The same declaration again: a repair, the checked state stays, and the declaration is kept from now on.
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        instance = await scene_store.get_instance(SUITE)
        assert instance.configState == "validated" and instance.installedDeclared is True
        await scene_store.update_instance(SUITE, forget)
        installed_at = local.get_record("component", SUITE).installedAt

        # Another one, with a required field nobody filled in: refused before any file moves.
        _write_root(scene_root, declaration=more)
        refused = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_update_config_required", refused.text
        assert local.get_record("component", SUITE).installedAt == installed_at
        assert (await _suite(client))["configState"] == "validated"

        # The copy in place can no longer say what it declares: taken to differ, so the staged
        # declaration is checked (it adds nothing required here) and the configuration with it.
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "note", "label": "备注", "type": "string"},
        ]})
        installed = Path(local.get_record("component", SUITE).installPath)
        (installed / "config.schema.json").write_text("{not json", encoding="utf-8")
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        instance = await scene_store.get_instance(SUITE)
        assert instance.installedDeclared is True
        assert {field["key"] for field in instance.installedDeclaration["fields"]} == {"region", "note"}
        assert instance.configState == "validated"


async def test_sm37_a_reinstall_whose_old_declaration_nothing_tells_is_checked_and_checked_again(scene_root, secrets):
    """#7 (rounds 11-12): the copy in place keeps the package's files and not its manifest, so what
    an instance without a kept declaration was checked against is told by nothing certain.  Such a
    reinstall is taken for a change: the staged declaration is checked against the saved
    configuration first -- with what the catalog's way of declaring finds in the copy, as before:
    a field retyped from one declaration file to the next is refused -- and the configuration is
    checked again once the files are in.  The same package over again is never refused for what a
    file it does not use says."""
    from flocks.hub import local
    from flocks.hub.scenes import store as scene_store

    def forget(instance):
        return instance.model_copy(update={"installedDeclared": None, "installedDeclaration": None})

    zone_text = {"schemaVersion": "scene.config.v1", "fields": [{"key": "zone", "label": "区域", "type": "string"}]}
    zone_enum = {"schemaVersion": "scene.config.v1", "fields": [
        {"key": "zone", "label": "区域", "type": "enum",
         "options": [{"value": "east", "label": "东"}, {"value": "west", "label": "西"}]},
    ]}
    suite_dir = scene_root / "plugins" / "components" / SUITE
    _write_root(scene_root, declaration=zone_text)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"zone": "east"}, "validate": True})
        assert saved.status_code == 200 and (await _suite(client))["configState"] == "validated"
        await scene_store.update_instance(SUITE, forget)
        installed_at = local.get_record("component", SUITE).installedAt
        # One declaration file to the next, the field retyped: refused, no file moved.
        _write_root(scene_root, declaration=zone_enum)
        refused = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_update_config_incompatible", refused.text
        assert local.get_record("component", SUITE).installedAt == installed_at
        assert (await _suite(client))["configState"] == "validated"

        # The package declares in its manifest and also carries a declaration file it does not use:
        # installed over itself, that file is not what "was installed".
        _write_root(scene_root, declaration=zone_text, inline=True)
        (suite_dir / "config.schema.json").write_text(json.dumps(zone_enum, ensure_ascii=False), encoding="utf-8")
        clear_catalog_caches()
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        await scene_store.update_instance(SUITE, forget)
        again = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert again.status_code == 200, again.text
        instance = await scene_store.get_instance(SUITE)
        assert instance.installedDeclared is True and instance.installedDeclaration["fields"][0]["type"] == "string"
        assert instance.configState == "validated"

        # Written in the manifest both times, the old one is nowhere any more: the saved values are
        # checked against the new one, and the configuration again once it is in.
        await scene_store.update_instance(SUITE, forget)
        _write_root(scene_root, declaration=zone_enum, inline=True)
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        instance = await scene_store.get_instance(SUITE)
        assert instance.installedDeclared is True and instance.installedDeclaration["fields"][0]["type"] == "enum"
        assert instance.configState == "validated"


def test_definitions_refuse_a_skills_folder_they_cannot_read(tmp_path, monkeypatch):
    """Strict listing: a folder of skills that cannot be read stops it (a partial list would let a
    name through unchecked); the loader itself goes on without it."""
    import os
    from unittest.mock import patch

    from flocks.skill.skill import Skill

    root = tmp_path / "instance-root"
    blocked = root / "plugins" / "skills" / "blocked"
    blocked.mkdir(parents=True)
    (blocked / "SKILL.md").write_text("---\nname: blocked\ndescription: test\n---\n# b\n", encoding="utf-8")
    monkeypatch.setenv("FLOCKS_ROOT", str(root))
    os.chmod(blocked, 0)
    try:
        with (
            patch("os.path.expanduser", return_value=str(tmp_path / "home")),
            patch("flocks.skill.skill.Instance.get_directory", return_value=str(tmp_path)),
            patch("flocks.skill.skill.Instance.get_worktree", return_value=str(tmp_path)),
        ):
            Skill.clear_cache()
            assert "blocked" not in {skill.name for skill in Skill._all_sync()}
            with pytest.raises(OSError):
                Skill.definitions()
    finally:
        os.chmod(blocked, 0o755)
        Skill.clear_cache()


def test_sm35_an_installed_workspace_keeps_its_suite_when_a_newer_version_ships_another(scene_root, monkeypatch, tmp_path):
    """#12 (round 5): v1 installed ships workspace A; the catalog's v2 ships B instead: A, still
    installed and running, keeps its suite (and so its scene gate)."""
    from types import SimpleNamespace

    from flocks.hub import catalog

    installed = tmp_path / "installed-suite"
    installed.mkdir()
    (installed / "component.json").write_text(json.dumps({"id": "moving-suite", "components": [{"type": "webui", "id": "old_ui"}]}), encoding="utf-8")
    monkeypatch.setattr(catalog, "_catalog_entries_snapshot", lambda: [SimpleNamespace(type="component", id="moving-suite", installPath=str(installed), state="installed", guidedInstall=None)])
    monkeypatch.setattr(catalog, "load_manifest", lambda _kind, _plugin_id: SimpleNamespace(components=[SimpleNamespace(type="webui", id="new_ui")]))
    assert catalog.scene_suite_workspace_owners() == {"old_ui": "moving-suite", "new_ui": "moving-suite"}


# ── 1/2/3 (11-22): one generation of ownership, operation ids, the gate as of one moment ──


class _WithdrawnDuringRead:
    """A policy that tells its generation: another user's private plugin is withdrawn while a route
    reads -- it leaves the listing first, its ownership is revoked after (as the edition's local
    scenes do), and the generation moves with the revocation."""

    def __init__(self, hidden: set[tuple[str, str]]):
        self.hidden = set(hidden)
        self.version = 0

    async def hidden_plugins(self, user):
        return set(self.hidden)

    async def generation(self):
        return self.version

    def withdraw(self, root: Path, kind: str, plugin_id: str) -> None:
        if (kind, plugin_id) in self.hidden:
            _remove_plugin(root, plugin_id)
            self.hidden.discard((kind, plugin_id))
            self.version += 1


def _remove_plugin(root: Path, plugin_id: str) -> None:
    import shutil

    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    entry = next(item for item in index["plugins"] if item["id"] == plugin_id)
    shutil.rmtree(root / Path(entry["manifestPath"]).parent)
    index["plugins"] = [item for item in index["plugins"] if item["id"] != plugin_id]
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()


async def test_sm40_a_plugin_withdrawn_while_the_catalog_is_read_is_not_handed_out(scene_root, monkeypatch):
    """#1 同一代: listed when the catalog was read, no longer owned when the route asked who may see
    it -- the catalog is read again, and the withdrawn plugin is not answered."""
    from flocks.server.routes import hub as hub_routes

    gone = "withdrawn-private"
    _add_skill(scene_root, gone)
    policy = _WithdrawnDuringRead({("skill", gone)})
    register_hub_access_policy(policy)
    original_list = hub_routes.list_catalog
    reads: list[int] = []

    def listing_while_withdrawing(*args, **kwargs):
        entries = original_list(*args, **kwargs)
        reads.append(len(entries))
        policy.withdraw(scene_root, "skill", gone)
        return entries

    monkeypatch.setattr(hub_routes, "list_catalog", listing_while_withdrawing)
    try:
        async with _client(MEMBER) as client:
            listed = await client.get("/hub/catalog")
            assert listed.status_code == 200 and gone not in listed.text, listed.text
            assert len(reads) == 2
            _add_skill(scene_root, gone)
            policy.hidden.add(("skill", gone))
            reads.clear()
            paged = await client.get("/hub/catalog", params={"limit": 50})
            assert paged.status_code == 200 and gone not in paged.text
            assert len(reads) == 2
            _add_skill(scene_root, gone)
            policy.hidden.add(("skill", gone))
            counts = await client.get("/hub/categories")
            assert counts.status_code == 200
    finally:
        unregister_hub_access_policy(policy)


async def test_sm40_a_file_read_while_its_plugin_is_withdrawn_is_not_handed_out(scene_root, monkeypatch):
    from flocks.server.routes import hub as hub_routes

    gone = "withdrawn-private"
    _add_skill(scene_root, gone)
    policy = _WithdrawnDuringRead({("skill", gone)})
    register_hub_access_policy(policy)
    original_read = hub_routes.read_file_content

    def reading_while_withdrawing(plugin_type, plugin_id, path):
        content = original_read(plugin_type, plugin_id, path)
        policy.withdraw(scene_root, "skill", gone)
        return content

    monkeypatch.setattr(hub_routes, "read_file_content", reading_while_withdrawing)
    try:
        async with _client(MEMBER) as client:
            content = await client.get(f"/hub/plugins/skill/{gone}/files/content", params={"path": "SKILL.md"})
            assert content.status_code == 404 and "someone else" not in content.text, content.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm40_a_catalog_whose_ownership_keeps_moving_answers_503(scene_root):
    class _Moving(_WithdrawnDuringRead):
        async def generation(self):
            self.version += 1
            return self.version

    policy = _Moving(set())
    register_hub_access_policy(policy)
    try:
        async with _client(MEMBER) as client:
            moving = await client.get("/hub/catalog")
            assert moving.status_code == 503 and moving.json()["detail"]["code"] == "hub_visibility_changing"
            assert (await client.get("/hub/scene-suites")).status_code == 503
    finally:
        unregister_hub_access_policy(policy)


async def test_sm40_pages_listed_while_their_workspace_is_withdrawn_are_read_again(scene_root, monkeypatch):
    from flocks.server.routes import webui as webui_routes

    pages = _FakePages([_workspace("private_ui", "private-scene"), _workspace("open_ui")])
    monkeypatch.setattr(webui_routes, "_store", pages)
    policy = _WithdrawnDuringRead({("webui", "private_ui")})
    original_list = pages.list_pages

    def listing_while_withdrawing(enabled_only: bool = False):
        listed = original_list(enabled_only)
        if ("webui", "private_ui") in policy.hidden:
            pages.workspaces = [item for item in pages.workspaces if item.id != "private_ui"]
            policy.hidden.discard(("webui", "private_ui"))
            policy.version += 1
        return listed

    monkeypatch.setattr(pages, "list_pages", listing_while_withdrawing)
    register_hub_access_policy(policy)
    token = set_current_auth_user(MEMBER)
    try:
        listed = await webui_routes.list_webui_pages(enabled_only=False)
        assert [page.id for page in listed] == ["open_ui-home"]
    finally:
        reset_current_auth_user(token)
        unregister_hub_access_policy(policy)


async def test_sm40_a_page_that_is_not_there_when_asked_is_not_served_later(scene_root, monkeypatch):
    """A page installed after the gate looked would be served without its workspace looked at: one
    that is not there when asked is refused at once (an import may still bring a new one)."""
    from flocks.server.routes import webui as webui_routes

    pages = _FakePages([_workspace("open_ui")])
    monkeypatch.setattr(webui_routes, "_store", pages)
    with pytest.raises(Exception) as missing:
        await webui_routes._require_page_access("late_ui-home")
    assert missing.value.status_code == 404
    await webui_routes._require_page_access("late_ui-home", existing=False)
    await webui_routes._require_page_access("open_ui-home")


async def test_sm41_a_late_cleanup_leaves_the_next_install_its_instance(scene_root):
    """#2 操作 ID: an install cancelled before it ran frees its suite first and cleans up later; the
    install that claimed the suite meanwhile keeps the instance it wrote, and its claim."""
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store

    first = scene_service.claim_operation(SUITE)
    await scene_service.begin_first_install(SUITE, first)
    scene_service.release_operation(SUITE, first)
    second = scene_service.claim_operation(SUITE)
    await scene_service.begin_first_install(SUITE, second)
    await scene_service.abandon_first_install(SUITE, first)
    instance = await scene_store.get_instance(SUITE)
    assert instance is not None and instance.pendingInstall == second
    scene_service.release_operation(SUITE, first)
    assert scene_service._RUNNING_OPERATIONS.get(SUITE) == second
    await scene_service.abandon_first_install(SUITE, second)
    assert await scene_store.get_instance(SUITE) is None
    scene_service.release_operation(SUITE, second)
    assert SUITE not in scene_service._RUNNING_OPERATIONS


async def test_sm41_a_configuration_change_that_fails_is_recorded_failed(scene_root, secrets, monkeypatch):
    """#2: work with a record of its own (no suite claimed) that fails ends its record failed, not
    left running (which, by its id, would read as running for as long as the server runs)."""
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store

    _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [{"key": "region", "label": "区域", "type": "string"}]})
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200

        async def broken(*_args, **_kwargs):
            raise RuntimeError("storage down")

        monkeypatch.setattr(scene_store, "update_config", broken)
        with pytest.raises(RuntimeError):
            await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "cn"}})
        records = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]
        configure = next(item for item in records if item["type"] == "configure")
        assert configure["status"] == "failed" and "storage down" in configure["reason"]
        assert not scene_service._RUNNING_RECORDS


async def test_sm42_the_gate_reads_its_state_as_of_one_moment(scene_root, monkeypatch):
    """#3: a check that failed while the gate was reading (after it read the instance) is not
    answered with the earlier state: the gate reads again and refuses."""
    from types import SimpleNamespace

    from flocks.hub.scenes import clock
    from flocks.hub.scenes import service as scene_service
    from flocks.hub.scenes import store as scene_store
    from flocks.hub.scenes.models import SceneInstance

    await scene_store.update_instance(SUITE, lambda _current: SceneInstance(suiteId=SUITE, configState="validated"))
    reads: list[int] = []

    async def suite(suite_id):
        reads.append(1)
        if len(reads) == 1:
            await scene_store.update_instance(SUITE, lambda current: current.model_copy(update={"configState": "failed"}))
        return SimpleNamespace(installed=True, state="installed", workspaceId=None)

    monkeypatch.setattr(scene_service, "_gate_entry", suite)
    block = await scene_service.runtime_block(SUITE)
    assert block is not None and block[1] == "scene_not_configured", block
    assert len(reads) == 2
    # A change still under way is waited for a little, then answered 503 rather than guessed.
    with clock.changing(SUITE):
        assert (await scene_service.runtime_block(SUITE))[1] == "scene_state_changing"


async def test_sm42_a_session_is_referenced_only_while_the_gate_still_allows_it(scene_root, secrets, monkeypatch):
    """#3: what the gate allowed must still hold when the reference is written: switched off while
    the session was looked up, the scene is not referenced."""
    from types import SimpleNamespace

    from flocks.hub.scenes import store as scene_store
    from flocks.session.session import Session

    _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": []})
    written: list[dict] = []

    async def looked_up(session_id):
        await scene_store.update_instance(SUITE, lambda current: current.model_copy(update={"enabled": False}))
        return SimpleNamespace(id=session_id, owner_user_id=ADMIN.id, project_id="p", metadata={})

    async def update(project_id, session_id, **fields):
        written.append(fields)

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.post(f"/hub/scene-suites/{SUITE}/validate")).json()["ok"] is True
        monkeypatch.setattr(Session, "get_by_id", looked_up)
        monkeypatch.setattr(Session, "update", update)
        refused = await client.post(f"/hub/scene-suites/{SUITE}/sessions/ses_switched_off")
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_disabled", refused.text
        assert written == []


async def test_sm42_a_page_gate_reads_owner_and_state_as_of_one_moment(scene_root, monkeypatch):
    """#3: the page gate's owner lookup and its suite's state belong to one moment: content that
    changed between them (the catalog told of new content) is read again."""
    from flocks.hub.scenes import clock
    from flocks.server.routes import webui as webui_routes

    pages = _FakePages([_workspace("demo_ui", SUITE)])
    monkeypatch.setattr(webui_routes, "_store", pages)

    async def owners():
        return {"demo_ui": SUITE}

    answers = [{}, {"demo_ui": (409, "scene_disabled", "off")}]

    async def closed(_workspace_ids, _owners):
        answer = answers.pop(0)
        if answers:
            clock.changed()  # the catalog changed while this was read
        return answer

    monkeypatch.setattr(webui_routes, "_visible_owners", owners)
    monkeypatch.setattr(webui_routes, "_closed_scene_workspaces", closed)
    with pytest.raises(Exception) as refused:
        await webui_routes._require_page_access("demo_ui-home")
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "scene_disabled"


# ── round 6 (11-22) ──


async def test_sm43_scene_files_read_while_the_scene_is_made_private_are_read_again(scene_root, monkeypatch):
    """#2: the scene's own file tree and file content are read with who may see the scene as of one
    state of ownership: made private by its owner while being read, the scene answers 404."""
    from flocks.hub.scenes import service as scene_service

    policy = _WithdrawnDuringRead(set())
    original_tree, original_content = scene_service.file_tree, scene_service.file_content

    def made_private() -> None:
        if ("component", SUITE) not in policy.hidden:
            policy.hidden.add(("component", SUITE))
            policy.version += 1

    def tree_while_published(suite_id, installed):
        result = original_tree(suite_id, installed)
        made_private()
        return result

    def content_while_published(suite_id, installed, rel_path):
        result = original_content(suite_id, installed, rel_path)
        made_private()
        return result

    monkeypatch.setattr(scene_service, "file_tree", tree_while_published)
    monkeypatch.setattr(scene_service, "file_content", content_while_published)
    register_hub_access_policy(policy)
    try:
        async with _client(MEMBER) as client:
            tree = await client.get(f"/hub/scene-suites/{SUITE}/files")
            assert tree.status_code == 404, tree.text
            policy.hidden.clear()
            content = await client.get(f"/hub/scene-suites/{SUITE}/files/content", params={"path": "README.md"})
            assert content.status_code == 404, content.text
    finally:
        unregister_hub_access_policy(policy)


async def test_sm43_the_rex_context_names_no_hidden_part(scene_root, secrets):
    """#2: 立即使用's Rex context lists the scene's parts like the detail does, without those hidden
    from the user (another user's private scene may hold that id)."""
    _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": []})
    policy = _HideFromEveryone({("skill", SKILL)})
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.post(f"/hub/scene-suites/{SUITE}/validate")).json()["ok"] is True
        shown = await client.post(f"/hub/scene-suites/{SUITE}/use")
        assert shown.status_code == 200 and SKILL in shown.json()["context"], shown.text
        register_hub_access_policy(policy)
        try:
            hidden = await client.post(f"/hub/scene-suites/{SUITE}/use")
            assert hidden.status_code == 200 and SKILL not in hidden.json()["context"], hidden.text
        finally:
            unregister_hub_access_policy(policy)


async def test_sm44_new_configuration_values_never_meet_the_old_check(scene_root, secrets, monkeypatch):
    """#12: while new configuration values are written the scene counts as changing, and by the time
    they are written its earlier check no longer counts."""
    from flocks.hub.scenes import clock
    from flocks.hub.scenes import store as scene_store

    _write_root(scene_root, declaration=_REGION_ONLY)
    seen: list[tuple[bool, str]] = []
    original = scene_store.update_config

    async def observed(suite_id, change):
        instance = await scene_store.get_instance(suite_id)
        seen.append((clock.mark(suite_id).busy, instance.configState if instance else "none"))
        return await original(suite_id, change)

    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}, "validate": True})).status_code == 200
        monkeypatch.setattr(scene_store, "update_config", observed)
        assert (await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华东"}})).status_code == 200
    assert seen and all(busy and state == "pending" for busy, state in seen), seen


async def test_sm44_a_cancelled_switch_write_stays_under_way_until_its_thread_ends(scene_root):
    """#12: cancelling the wait for a workspace switch does not end the change while its thread may
    still write: the clock says it is under way until the write has ended."""
    import asyncio
    import threading

    from flocks.hub.scenes import clock
    from flocks.hub.scenes import service as scene_service

    release = threading.Event()
    written: list[bool] = []

    def slow_write():
        release.wait(5)
        written.append(True)

    task = asyncio.create_task(scene_service._clocked_write(slow_write))
    await asyncio.sleep(0.05)
    assert clock.mark().busy
    task.cancel()
    await asyncio.sleep(0.05)
    assert clock.mark().busy and not written
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert written and not clock.mark().busy


def test_sm44_a_page_is_placed_by_one_lookup(scene_root, monkeypatch):
    """#12: the page gate finds the page and its workspace in one lookup; without it, a page gone
    between two lookups is not taken for a standalone page (no scene gate) but refused."""
    from flocks.server.routes import webui as webui_routes

    class _OneLookup:
        def page_place(self, page_id):
            return True, "demo_ui"

    monkeypatch.setattr(webui_routes, "_store", _OneLookup())
    assert webui_routes._page_place("demo_ui-home") == (True, "demo_ui")

    class _Moving:
        """The page's folder changes between lookups: gone first, then a scene page again."""

        def __init__(self):
            self.answers = [None, "demo_ui"]

        def workspace_id_for_page(self, page_id):
            return self.answers.pop(0)

        def page_exists(self, page_id):
            return True

    monkeypatch.setattr(webui_routes, "_store", _Moving())
    assert webui_routes._page_place("demo_ui-home") == (False, None)


def test_sm44_an_installed_suite_without_its_manifest_or_copy_keeps_its_workspaces_closed(scene_root, monkeypatch, tmp_path):
    """#12: a suite installed here whose manifest and component.json both cannot be read is owner
    unknown by its install record (the scan drops its install path); one installed and gone from the
    catalog altogether too."""
    from types import SimpleNamespace

    from flocks.hub import catalog, local

    entries = [SimpleNamespace(type="component", id="sealed-suite", installPath=None, state="available", guidedInstall=None)]
    monkeypatch.setattr(catalog, "_catalog_entries_snapshot", lambda: entries)

    def unreadable(_kind, _plugin_id):
        raise RuntimeError("the sealed source cannot be listed right now")

    monkeypatch.setattr(catalog, "load_manifest", unreadable)
    assert "sealed-suite" not in catalog.unreadable_suites()
    local.save_installed_record(local.make_record(
        plugin_type="component", plugin_id="sealed-suite", version="1.0.0",
        source="bundled:plugins/components/sealed-suite", install_path=tmp_path / "gone",
    ))
    assert "sealed-suite" in catalog.unreadable_suites()
    local.save_installed_record(local.make_record(
        plugin_type="component", plugin_id="unlisted-suite", version="1.0.0",
        source="bundled:plugins/components/unlisted-suite", install_path=tmp_path / "gone2",
    ))
    assert "unlisted-suite" in catalog.unreadable_suites()


async def test_sm44_what_is_left_of_a_suite_that_is_gone_stays_closed_and_nothing_else(scene_root, secrets, monkeypatch, tmp_path):
    """#12 (rounds 7, 11): listing the catalog drops the install record of a suite whose copy is gone
    -- before the page gate asks whose a workspace is.  The WebUI package that suite installed still
    says so in its own record: it stays closed until the suite is installed again.  A workspace no
    suite installed is on its own, as before, however many suites are gone."""
    import shutil
    from types import SimpleNamespace

    from flocks.hub import catalog, local
    from flocks.server.routes import webui as webui_routes

    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        local.save_installed_record(local.make_record(
            plugin_type="webui", plugin_id="left_ui", version="1.0.0", source="bundled:plugins/webuis/left_ui",
            install_path=tmp_path / "left_ui", installed_by=f"component:{SUITE}",
        ))
        assert catalog.leftover_suite_workspaces() == set()
        manifest_file = scene_root / "plugins" / "components" / SUITE / "manifest.json"
        good = manifest_file.read_text(encoding="utf-8")
        shutil.rmtree(local.get_record("component", SUITE).installPath)
        manifest_file.write_text("{not json", encoding="utf-8")
        clear_catalog_caches()

        class _Store:
            def list_workspaces(self, enabled_only: bool = False):
                return [SimpleNamespace(id="left_ui", placement="sceneWorkspace"), SimpleNamespace(id="project_ui", placement="sceneWorkspace")]

        monkeypatch.setattr(webui_routes, "_store", _Store())
        catalog.list_catalog()  # what any reader of the catalog does before the gate
        assert local.get_record("component", SUITE) is None and catalog.unreadable_suites() == set()
        assert catalog.leftover_suite_workspaces() == {"left_ui"}
        closed = await webui_routes._closed_scene_workspaces({"left_ui", "project_ui"}, {})
        assert set(closed) == {"left_ui"} and closed["left_ui"][0] == 503, closed
        catalog.list_catalog()
        assert set(await webui_routes._closed_scene_workspaces({"left_ui", "project_ui"}, {})) == {"left_ui"}

        # Readable and installed again: the suite can be asked, nothing of it is "left".
        manifest_file.write_text(good, encoding="utf-8")
        clear_catalog_caches()
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        assert catalog.leftover_suite_workspaces() == set()


def test_sm45_install_records_are_written_whole_or_not_at_all(scene_root, monkeypatch):
    """BUG-005 (round 11): a write of the install records that stops half way (a full disk) leaves
    every record as it was -- not a file nobody can read, which reads as nothing being installed."""
    from flocks.hub import local

    def record(plugin_id: str):
        return local.make_record(plugin_type="skill", plugin_id=plugin_id, version="1.0.0",
                                 source=f"bundled:plugins/skills/{plugin_id}", install_path=scene_root / plugin_id)

    local.save_installed_record(record("kept-one"))
    local.save_installed_record(record("kept-two"))
    whole = Path.write_text

    def half(self, data, *args, **kwargs):
        if self.name == "installed.json" or self.name.startswith(".installed.json."):
            whole(self, data[: len(data) // 2], *args, **kwargs)
            raise OSError("no space left on device")
        return whole(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", half)
    with pytest.raises(OSError):
        local.save_installed_record(record("new-one"))
    with pytest.raises(OSError):
        local.remove_installed_record("skill", "kept-one")
    monkeypatch.setattr(Path, "write_text", whole)
    assert set(local.load_installed_records()) == {"skill:kept-one", "skill:kept-two"}
    assert [path.name for path in local._record_path().parent.iterdir() if path.name.endswith(".tmp")] == []


def test_sm45_two_writers_of_the_install_records_lose_nothing(scene_root, monkeypatch):
    """BUG-005 (round 12): each writer reads all the records, changes one and writes them all back
    (a device template saved in a worker thread, a hub install under its own lock): one at a time."""
    import threading
    import time

    from flocks.hub import local

    def record(plugin_id: str):
        return local.make_record(plugin_type="skill", plugin_id=plugin_id, version="1.0.0",
                                 source=f"bundled:plugins/skills/{plugin_id}", install_path=scene_root / plugin_id)

    local.save_installed_record(record("there-before"))
    read = local.load_installed_records
    first = threading.Event()

    def slow_first_read():
        records = read()
        if not first.is_set():
            first.set()
            time.sleep(0.3)  # the other writer reads meanwhile, were it let in
        return records

    monkeypatch.setattr(local, "load_installed_records", slow_first_read)
    one = threading.Thread(target=local.save_installed_record, args=(record("writer-one"),))
    one.start()
    assert first.wait(5)
    local.save_installed_record(record("writer-two"))
    one.join(10)
    monkeypatch.setattr(local, "load_installed_records", read)
    assert set(local.load_installed_records()) == {"skill:there-before", "skill:writer-one", "skill:writer-two"}


def test_sm45_a_record_is_written_even_where_the_whole_cannot_be_moved_in(scene_root, monkeypatch):
    """BUG-005 (round 13): the lock across processes and the move over the file are what makes the
    records safe, not a new way for an install or an uninstall to fail half way: a lock that cannot
    be had, or (Windows) a reader holding the file open, and the record is written as it always was."""
    import os
    import sys

    import filelock

    from flocks.hub import local

    def record(plugin_id: str):
        return local.make_record(plugin_type="skill", plugin_id=plugin_id, version="1.0.0",
                                 source=f"bundled:plugins/skills/{plugin_id}", install_path=scene_root / plugin_id)

    local.save_installed_record(record("there-before"))

    def held(self, *args, **kwargs):
        raise filelock.Timeout(self.lock_file)

    monkeypatch.setattr(filelock.FileLock, "acquire", held)
    local.save_installed_record(record("without-the-lock"))
    monkeypatch.undo()

    def reader_holds(_src, _dst):
        raise PermissionError(13, "the file is open in another process")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "replace", reader_holds)
    local.save_installed_record(record("in-place"))
    local.remove_installed_record("skill", "there-before")
    monkeypatch.undo()
    assert set(local.load_installed_records()) == {"skill:without-the-lock", "skill:in-place"}
    assert [path.name for path in local._record_path().parent.iterdir() if path.name.endswith(".tmp")] == []


def test_sm45_the_install_records_keep_their_mode(scene_root):
    """Written beside and moved over, the records keep the mode they had."""
    import os
    import stat
    import sys

    from flocks.hub import local

    if sys.platform == "win32":
        pytest.skip("POSIX modes")
    local.save_installed_record(local.make_record(plugin_type="skill", plugin_id="one", version="1.0.0",
                                                  source="bundled:plugins/skills/one", install_path=scene_root / "one"))
    os.chmod(local._record_path(), 0o600)
    local.save_installed_record(local.make_record(plugin_type="skill", plugin_id="two", version="1.0.0",
                                                  source="bundled:plugins/skills/two", install_path=scene_root / "two"))
    assert stat.S_IMODE(local._record_path().stat().st_mode) == 0o600


def _webui_pair(tmp_path: Path, *, keep_access: bool) -> tuple[dict, Path, Path]:
    package, access = tmp_path / "webui" / "pkg", tmp_path / "access" / "pkg"
    for folder, text in ((package, "new page"), (access, "new contract")):
        folder.mkdir(parents=True)
        (folder / "content.txt").write_text(text, encoding="utf-8")
    kept_package, kept_access = tmp_path / "kept" / "package", tmp_path / "kept" / "access"
    kept_package.mkdir(parents=True)
    (kept_package / "content.txt").write_text("old page", encoding="utf-8")
    if keep_access:
        kept_access.mkdir(parents=True)
        (kept_access / "content.txt").write_text("old contract", encoding="utf-8")
    plan = {"items": [{"type": "webui", "id": "pkg", "_roots": {"package": str(package), "access": str(access)},
                       "_retainedRoots": {"package": kept_package, "access": kept_access},
                       "_current": {"package/content.txt": "sha256:old", "access/content.txt": "sha256:old"}}]}
    return plan, package, access


async def test_sm45_a_webui_part_goes_back_whole_or_not_at_all(scene_root, tmp_path, monkeypatch):
    """BUG-005 (round 6): a WebUI part's page package and access contract go back together: the
    contract's original not kept, neither moves; the contract failing to go back, the package already
    back takes the new version again."""
    from flocks.hub import installer, local

    newer = local.make_record(plugin_type="webui", plugin_id="pkg", version="1.1.0", source="bundled:plugins/webuis/pkg",
                              install_path=tmp_path / "webui" / "pkg")
    plan, package, access = _webui_pair(tmp_path / "a", keep_access=False)
    local.save_installed_record(newer)
    with pytest.raises(RuntimeError, match="not kept"):
        await installer._restore_updated_refs([("webui", "pkg", newer.model_copy(update={"version": "1.0.0"}))], plan,
                                              recovery_root=tmp_path / "a" / "recovery")
    assert (package / "content.txt").read_text(encoding="utf-8") == "new page"
    assert (access / "content.txt").read_text(encoding="utf-8") == "new contract"
    assert local.get_record("webui", "pkg").version == "1.1.0"

    plan, package, access = _webui_pair(tmp_path / "b", keep_access=True)
    original = installer._rollback_replacement

    def contract_stuck(dst, backup, *, recovery_root=None):
        if dst == access:
            raise RuntimeError("contract folder busy")
        return original(dst, backup, recovery_root=recovery_root)

    monkeypatch.setattr(installer, "_rollback_replacement", contract_stuck)
    with pytest.raises(RuntimeError, match="contract folder busy"):
        await installer._restore_updated_refs([("webui", "pkg", newer.model_copy(update={"version": "1.0.0"}))], plan,
                                              recovery_root=tmp_path / "b" / "recovery")
    assert (package / "content.txt").read_text(encoding="utf-8") == "new page"
    assert (access / "content.txt").read_text(encoding="utf-8") == "new contract"
    assert local.get_record("webui", "pkg").version == "1.1.0"


async def test_sm45_a_root_stopped_half_way_back_gets_its_new_content_again(scene_root, tmp_path, monkeypatch):
    """BUG-005 (round 7): the contract's new content was already set aside when its original could
    not be moved back -- that root is put right too, not only the ones that went back before it; and
    a record that cannot be written takes the files along."""
    from flocks.hub import installer, local

    newer = local.make_record(plugin_type="webui", plugin_id="pkg", version="1.1.0", source="bundled:plugins/webuis/pkg",
                              install_path=tmp_path / "webui" / "pkg")
    older = newer.model_copy(update={"version": "1.0.0"})
    plan, package, access = _webui_pair(tmp_path / "a", keep_access=True)
    kept_access = plan["items"][0]["_retainedRoots"]["access"]
    local.save_installed_record(newer)
    original_replace = installer._replace_with_retry

    def original_stuck(src, dst):
        if Path(src) == kept_access:
            raise OSError("the original contract cannot be moved back")
        return original_replace(src, dst)

    monkeypatch.setattr(installer, "_replace_with_retry", original_stuck)
    with pytest.raises(RuntimeError, match="Rollback restore failed"):
        await installer._restore_updated_refs([("webui", "pkg", older)], plan, recovery_root=tmp_path / "a" / "recovery")
    assert (package / "content.txt").read_text(encoding="utf-8") == "new page"
    assert (access / "content.txt").read_text(encoding="utf-8") == "new contract"
    assert (kept_access / "content.txt").read_text(encoding="utf-8") == "old contract"  # still kept for a later try
    assert local.get_record("webui", "pkg").version == "1.1.0"
    monkeypatch.setattr(installer, "_replace_with_retry", original_replace)

    plan, package, access = _webui_pair(tmp_path / "b", keep_access=True)

    def unwritable(_record):
        raise OSError("the install records cannot be written")

    monkeypatch.setattr(local, "save_installed_record", unwritable)
    with pytest.raises(RuntimeError, match="cannot be written"):
        await installer._restore_updated_refs([("webui", "pkg", older)], plan, recovery_root=tmp_path / "b" / "recovery")
    assert (package / "content.txt").read_text(encoding="utf-8") == "new page"
    assert (access / "content.txt").read_text(encoding="utf-8") == "new contract"
    assert local.get_record("webui", "pkg").version == "1.1.0"


def test_definitions_refuse_a_linked_skills_folder_they_cannot_read(tmp_path, monkeypatch):
    """Strict listing (round 6): a linked folder of skills that cannot be read stops it too -- the
    recursive glob goes into links, so the walk that checks readability does as well."""
    import os
    from unittest.mock import patch

    from flocks.skill.skill import Skill

    root = tmp_path / "instance-root"
    skills = root / "plugins" / "skills"
    skills.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere" / "linked"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_text("---\nname: linked\ndescription: test\n---\n# l\n", encoding="utf-8")
    os.symlink(elsewhere, skills / "linked")
    monkeypatch.setenv("FLOCKS_ROOT", str(root))
    os.chmod(elsewhere, 0)
    try:
        with (
            patch("os.path.expanduser", return_value=str(tmp_path / "home")),
            patch("flocks.skill.skill.Instance.get_directory", return_value=str(tmp_path)),
            patch("flocks.skill.skill.Instance.get_worktree", return_value=str(tmp_path)),
        ):
            Skill.clear_cache()
            with pytest.raises(OSError):
                Skill.definitions()
    finally:
        os.chmod(elsewhere, 0o755)
        Skill.clear_cache()


async def test_sm45_a_restore_that_fails_still_takes_out_the_new_children(scene_root, secrets, monkeypatch):
    """BUG-005 (commit check): when putting back an updated child fails, the failure is logged and the
    children the suite installed new are still taken out again (the handler itself must not fail)."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
    second, third = "demo-skill-two", "demo-skill-three"
    _add_skill(scene_root, second)
    _add_skill(scene_root, third)
    _bump(scene_root, "skill", SKILL, "1.1.0", "---\nname: demo-skill\ndescription: newer\n---\n# newer release\n")
    _bump(scene_root, "component", SUITE, "1.1.0")
    suite_dir = scene_root / "plugins/components" / SUITE
    components = [{"type": "skill", "id": SKILL}, {"type": "skill", "id": second}, {"type": "skill", "id": third}]
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["components"] = components
    (suite_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (suite_dir / "component.json").write_text(json.dumps({
        "schemaVersion": "hub.component.v1", "id": SUITE, "components": components,
    }), encoding="utf-8")
    clear_catalog_caches()
    original_copy = installer._copy_package

    def failing_copy(src, dst, **kwargs):
        if Path(dst).name == third:
            raise PermissionError(13, "Permission denied", str(dst))
        return original_copy(src, dst, **kwargs)

    async def restore_fails(*_args, **_kwargs):
        raise RuntimeError("Dependency restore incomplete; skill/demo-skill: the original package was not kept")

    monkeypatch.setattr(installer, "_copy_package", failing_copy)
    monkeypatch.setattr(installer, "_restore_updated_refs", restore_fails)
    async with _client() as client:
        failed = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
    assert failed.status_code >= 400 and "NameError" not in failed.text, failed.text
    assert local.get_record("skill", second) is None, "the child installed new was left in place"
    assert local.get_record("skill", third) is None


WORKSPACE = "demo_ui"
PAGE = "demo-home"
_WORKSPACE_FILE = {"id": WORKSPACE, "version": "1.0.0", "title": "演示", "placement": "sceneWorkspace",
                   "sections": [{"id": "main", "label": "演示", "pageIds": [PAGE]}]}
_PAGE_FILE = {"id": PAGE, "title": "首页", "route": f"/contracts/webui/{PAGE}"}


def _add_workspace(
    root: Path, workspace: dict | None = _WORKSPACE_FILE, page: dict = _PAGE_FILE, *,
    plugin_id: str = WORKSPACE, pages: dict[str, dict | str] | None = None, beside: tuple[str, ...] = (), optional: bool = False,
) -> None:
    """The test suite with a WebUI part: its workspace.json (None: none) and the manifest of its page
    (*pages*: of each page folder instead).  *beside*: the WebUI parts the suite already has, before this one."""
    webui = _manifest("webui", plugin_id, entrypoints=[])
    folder = root / webui["source"]["path"]
    for name, content in (pages if pages is not None else {PAGE: page}).items():
        (folder / name / "src").mkdir(parents=True, exist_ok=True)
        (folder / name / "manifest.json").write_text(
            content if isinstance(content, str) else json.dumps(content, ensure_ascii=False), encoding="utf-8")
        (folder / name / "src" / "index.tsx").write_text("export default () => null;\n", encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps(webui, ensure_ascii=False), encoding="utf-8")
    if workspace is not None:
        (folder / "workspace.json").write_text(json.dumps(workspace, ensure_ascii=False), encoding="utf-8")
    elif (folder / "workspace.json").exists():
        (folder / "workspace.json").unlink()
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    if not any(entry["id"] == plugin_id for entry in index["plugins"]):
        index["plugins"].append({
            "id": plugin_id, "type": "webui", "name": plugin_id, "nameCn": webui["nameCn"], "version": webui["version"],
            "category": webui["category"], "tags": webui["tags"], "useCases": webui["useCases"], "trust": "official",
            "edition": "oss", "manifestPath": f"{webui['source']['path']}/manifest.json",
        })
        (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    suite_dir = root / "plugins/components" / SUITE
    components = [{"type": "skill", "id": SKILL}, *({"type": "webui", "id": other} for other in beside),
                  {"type": "webui", "id": plugin_id, **({"optional": True} if optional else {})}]
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["components"] = components
    (suite_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (suite_dir / "component.json").write_text(json.dumps({
        "schemaVersion": "hub.component.v1", "id": SUITE, "components": components,
    }), encoding="utf-8")
    clear_catalog_caches()


_NO_TITLE = {key: value for key, value in _WORKSPACE_FILE.items() if key != "title"}


_SECOND_PAGE = {"id": "demo-second", "title": "第二页", "route": "/contracts/webui/demo-second"}
_NO_PAGE_TITLE = {key: value for key, value in _PAGE_FILE.items() if key != "title"}


@pytest.mark.parametrize(("workspace", "pages", "reason"), [
    (None, {PAGE: _PAGE_FILE}, "has no workspace.json"),
    (_NO_TITLE, {PAGE: _PAGE_FILE}, "title"),
    ({**_WORKSPACE_FILE, "sections": [{"id": "main", "pageIds": [PAGE]}]}, {PAGE: _PAGE_FILE}, "label"),
    ({**_WORKSPACE_FILE, "id": "other_ui"}, {PAGE: _PAGE_FILE}, "another id"),
    (_WORKSPACE_FILE, {PAGE: {"id": PAGE, "title": "首页"}}, "route"),
    # A page is found by the id in its manifest: its folder may be named otherwise (the SOC suite's are).
    (_WORKSPACE_FILE, {"demo_home": _NO_PAGE_TITLE, "demo-second": _SECOND_PAGE}, f"{PAGE} has an invalid manifest.json: title"),
    # Named only as the default page.
    ({**_WORKSPACE_FILE, "defaultPageId": PAGE, "sections": [{"id": "main", "label": "演示", "pageIds": ["demo-second"]}]},
     {PAGE: _NO_PAGE_TITLE, "demo-second": _SECOND_PAGE}, f"{PAGE} has an invalid manifest.json: title"),
    # Its manifest holds an id no page can have, so it is not found.
    (_WORKSPACE_FILE, {PAGE: {**_PAGE_FILE, "id": "demo_home"}, "demo-second": _SECOND_PAGE}, "id is 'demo_home'"),
    # Not at the top of the package, and not even JSON.
    (_WORKSPACE_FILE, {"group/demo_home": "{broken", "demo-second": _SECOND_PAGE}, f"{PAGE} has an invalid manifest.json"),
    # Looked up by its id, the folder of that name is found, not the page.
    (_WORKSPACE_FILE, {"first": _PAGE_FILE, PAGE: _SECOND_PAGE}, f"{PAGE} has an invalid manifest.json: another folder"),
    # What the sections name is nowhere: opened, the workspace is empty.
    ({**_WORKSPACE_FILE, "sections": [{"id": "main", "label": "演示", "pageIds": ["nowhere"]}]}, {PAGE: _PAGE_FILE}, "without a page to open"),
], ids=["no-workspace", "no-title", "no-label", "another-id", "page-without-route", "folder-named-otherwise", "default-page-only",
        "page-of-another-id", "nested-not-json", "folder-taken", "nothing-to-open"])
async def test_sm46_a_suite_whose_workspace_cannot_be_listed_is_not_installed(
    scene_root, secrets, monkeypatch, workspace, pages, reason,
):
    """BUG-006 (PRD 5.5, AC49): its WebUI resource invalid, the install is refused before anything
    moves: no files, no records, no instance, no copy kept aside, the record says failed."""
    from flocks.hub import installer, local
    from flocks.hub.scenes import store as scene_store

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root, workspace, pages=pages)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        failed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        suite = await _suite(client)
        records = (await client.get(f"/hub/scene-suites/{SUITE}/records")).json()["items"]
    assert failed.status_code == 422 and reason in failed.text, failed.text
    assert "backup preserved" not in failed.text, failed.text
    assert suite["state"] == "available" and suite["workspaceRoute"] is None and suite["navPlacement"] is None
    for kind, plugin_id in (("component", SUITE), ("webui", WORKSPACE), ("skill", SKILL)):
        assert local.get_record(kind, plugin_id) is None, f"{kind}/{plugin_id} kept its record"
        assert local.infer_local_install(kind, plugin_id) is None, f"{kind}/{plugin_id} kept its files"
    assert await scene_store.get_instance(SUITE) is None
    assert [(item["type"], item["status"]) for item in records] == [("install", "failed")]


async def test_sm46_the_streamed_install_ends_with_the_error(scene_root, secrets, monkeypatch):
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root, None)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        stream = await client.post(f"/hub/plugins/component/{SUITE}/install/stream", json={})
    events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    assert events[-1]["event"] == "error" and "has no workspace.json" in events[-1]["message"]
    assert [event["event"] for event in events] == ["start", "error"]
    failed = [(item["type"], item["id"]) for item in events[0]["items"] if item["status"] == "failed"]
    assert failed == [("webui", WORKSPACE)], "the reason is next to its part"
    assert not any(event["event"] == "complete" for event in events)
    assert local.get_record("component", SUITE) is None


async def test_sm46_an_update_with_a_broken_workspace_keeps_the_installed_version(scene_root, secrets, monkeypatch):
    """The entry in use stays as it is when the new version's cannot be listed."""
    from flocks.contracts.webui.store import WebUIPagesStore
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        installed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert installed.status_code == 200, installed.text
        assert (await _suite(client))["workspaceRoute"] == f"/contracts/webui/workspaces/{WORKSPACE}"
        for broken, reason in ((_NO_TITLE, "title"), ({**_WORKSPACE_FILE, "id": "other_ui"}, "another id")):
            _add_workspace(scene_root, {**broken, "version": "1.1.0"})
            _bump(scene_root, "webui", WORKSPACE, "1.1.0")
            _bump(scene_root, "component", SUITE, "1.1.0")
            failed = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
            assert failed.status_code == 422 and reason in failed.text, failed.text
            suite = await _suite(client)
            assert suite["installedVersion"] == "1.0.0" and suite["state"] == "updateAvailable"
            assert suite["workspaceRoute"] == f"/contracts/webui/workspaces/{WORKSPACE}"
            assert local.get_record("webui", WORKSPACE).version == "1.0.0"
            assert [item.version for item in WebUIPagesStore().list_workspaces() if item.id == WORKSPACE] == ["1.0.0"]


def _break_workspace(copy: Path) -> None:
    (copy / "workspace.json").write_text(json.dumps(_NO_TITLE, ensure_ascii=False), encoding="utf-8")


def _break_page(copy: Path) -> None:
    (copy / PAGE / "manifest.json").write_text(json.dumps(_NO_PAGE_TITLE, ensure_ascii=False), encoding="utf-8")


def _drop_source(copy: Path) -> None:
    (copy / PAGE / "src" / "index.tsx").unlink()
    (copy / PAGE / "dist" / "page.js").unlink(missing_ok=True)


@pytest.mark.parametrize(("spoil", "reason"), [
    (_break_workspace, "title"), (_break_page, "title"), (_drop_source, "ships no source, and its bundle is missing"),
], ids=["workspace", "page", "no-source-no-bundle"])
@pytest.mark.parametrize("scope", ["global", "project"])
async def test_sm46_a_kept_copy_that_does_not_open_fails_the_install_too(scene_root, secrets, monkeypatch, tmp_path, scope, spoil, reason):
    """A workspace already there is kept as it is: broken, the suite is not installed around it (wherever
    it is installed), and nothing the suite would bring is put in place."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    await installer.install_plugin("webui", WORKSPACE, scope=scope)
    spoil(local.infer_local_install("webui", WORKSPACE))
    async with _client() as client:
        failed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={"scope": scope})
    assert failed.status_code == 422 and reason in failed.text, failed.text
    assert local.get_record("component", SUITE) is None
    assert local.get_record("webui", WORKSPACE).installedBy != f"component:{SUITE}", "the kept copy is not the suite's"
    assert local.get_record("skill", SKILL) is None and local.infer_local_install("skill", SKILL) is None
    assert "backup preserved" not in failed.text, failed.text


async def test_sm46_the_workspace_listed_is_the_one_installed(scene_root, secrets, monkeypatch, tmp_path):
    """Another copy of the same id is what this server shows: the install did not give the suite its way in."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    elsewhere = tmp_path / "pages" / WORKSPACE
    (elsewhere / PAGE / "src").mkdir(parents=True)
    (elsewhere / "workspace.json").write_text(json.dumps(_WORKSPACE_FILE, ensure_ascii=False), encoding="utf-8")
    (elsewhere / PAGE / "manifest.json").write_text(json.dumps(_PAGE_FILE, ensure_ascii=False), encoding="utf-8")
    (elsewhere / PAGE / "src" / "index.tsx").write_text("export default () => null;\n", encoding="utf-8")
    monkeypatch.setenv("FLOCKS_CONTRACTS_WEBUI_ROOT", str(tmp_path / "pages"))
    async with _client() as client:
        failed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
    assert failed.status_code == 422 and "not the one listed" in failed.text, failed.text
    assert local.get_record("component", SUITE) is None and (elsewhere / "workspace.json").is_file()


async def test_sm46_another_webui_part_that_cannot_be_read_is_refused(scene_root, secrets, monkeypatch):
    """Not only the workspace the suite opens: no WebUI part is put in place that cannot be listed."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root)
    second = {"id": "second_ui", "version": "1.0.0", "placement": "sceneWorkspace",
              "sections": [{"id": "main", "label": "二", "pageIds": ["second-home"]}]}
    _add_workspace(scene_root, second, plugin_id="second_ui", beside=(WORKSPACE,),
                   pages={"second-home": {"id": "second-home", "title": "二", "route": "/contracts/webui/second-home"}})
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        failed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
    assert failed.status_code == 422 and "second_ui has an invalid workspace.json: title" in failed.text, failed.text
    for kind, plugin_id in (("component", SUITE), ("webui", WORKSPACE), ("webui", "second_ui"), ("skill", SKILL)):
        assert local.get_record(kind, plugin_id) is None and local.infer_local_install(kind, plugin_id) is None


async def test_sm46_an_optional_workspace_that_cannot_be_read_is_skipped_and_the_scene_stays_closed(scene_root, secrets, monkeypatch):
    """An optional part that fails is skipped (spec 3.4); the scene is no scene without a WebUI for it."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root, _NO_TITLE, optional=True)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        installed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        checked = (await client.post(f"/hub/scene-suites/{SUITE}/validate")).json()
        suite = await _suite(client)
    assert installed.status_code == 200, installed.text
    assert local.get_record("webui", WORKSPACE) is None and local.infer_local_install("webui", WORKSPACE) is None
    assert suite["hasWebui"] and suite["workspaceRoute"] is None
    assert not checked["ok"] and suite["configState"] != "validated"


async def test_sm46_folders_named_otherwise_and_unnamed_pages_install(scene_root, secrets, monkeypatch):
    """What opens is not refused: page folders named otherwise, a dead reference beside a page that opens,
    a broken page nothing names."""
    from flocks.hub import installer

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root, {**_WORKSPACE_FILE, "sections": [{"id": "main", "label": "演示", "pageIds": [PAGE, "gone-page", "old-home"]}]},
                   pages={"demo_home": _PAGE_FILE, "unnamed": {"id": "unnamed"},
                          # Its id changed, its folder did not: the old id is a dead reference, the page is fine.
                          "old-home": _SECOND_PAGE})
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    async with _client() as client:
        installed = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert installed.status_code == 200, installed.text
        assert (await _suite(client))["workspaceRoute"] == f"/contracts/webui/workspaces/{WORKSPACE}"


async def test_sm46_a_refused_update_leaves_no_backup(scene_root, secrets, monkeypatch):
    """A protected suite's update backs its files up once confirmed: not for one that is refused anyway."""
    from flocks.hub import installer, update_protection
    from flocks.hub.update_protection import Config

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    monkeypatch.setattr(update_protection, "_soc_keys", lambda: {("component", SUITE), ("webui", WORKSPACE)})
    backups = Config.get_data_path() / "hub" / "backups"
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        before = sorted(path.name for path in backups.iterdir()) if backups.is_dir() else []
        _add_workspace(scene_root, {**_NO_TITLE, "version": "1.1.0"})
        _bump(scene_root, "webui", WORKSPACE, "1.1.0")
        _bump(scene_root, "component", SUITE, "1.1.0")
        plan = (await client.post(f"/hub/plugins/component/{SUITE}/update/preview", json={})).json()
        assert plan["requiresConfirmation"], plan
        failed = await client.post(f"/hub/plugins/component/{SUITE}/update",
                                   json={"confirmChanges": True, "confirmationToken": plan["token"]})
    assert failed.status_code == 422 and "title" in failed.text, failed.text
    assert (sorted(path.name for path in backups.iterdir()) if backups.is_dir() else []) == before


async def test_sm46_a_project_install_is_not_looked_for_in_the_servers_own_project(scene_root, secrets, monkeypatch, tmp_path):
    """A project-scope install lands in that project: the server that runs there lists its pages, not this one."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    _add_workspace(scene_root)
    monkeypatch.setattr(installer, "_build_webui_pages", lambda *args: None)
    monkeypatch.setattr(local, "_project_plugins_root", lambda: tmp_path / "elsewhere" / ".flocks" / "plugins")
    await installer.install_plugin("component", SUITE, scope="project")
    assert local.get_record("component", SUITE).scope == "project"
    assert (tmp_path / "elsewhere/.flocks/plugins/contracts/webui" / WORKSPACE / "workspace.json").is_file()


async def test_sm46_uninstalling_leaves_a_copy_of_an_optional_part_it_skipped(scene_root, secrets, monkeypatch):
    """BUG-007: what the suite skipped it did not install -- a copy someone put there later is theirs."""
    from flocks.hub import local

    _write_root(scene_root, declaration=None)
    suite_dir = scene_root / "plugins/components" / SUITE
    components = [{"type": "skill", "id": SKILL}, {"type": "skill", "id": "later-skill", "optional": True}]
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["components"] = components
    (suite_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        theirs = local.install_root("skill") / "later-skill"
        theirs.mkdir(parents=True)
        (theirs / "SKILL.md").write_text("---\nname: later-skill\ndescription: put there by hand\n---\n", encoding="utf-8")
        removed = await client.delete(f"/hub/plugins/component/{SUITE}")
    assert removed.status_code == 200, removed.text
    assert local.get_record("component", SUITE) is None and local.infer_local_install("skill", SKILL) is None
    assert (theirs / "SKILL.md").is_file(), "a copy the suite never installed was deleted"


async def test_sm46_uninstalling_leaves_an_optional_part_installed_on_its_own(scene_root, secrets, monkeypatch):
    """BUG-007: installed later from the same source, it is not the suite's -- adoptExisting or not; one the
    suite took over when it was installed is."""
    from flocks.hub import installer, local

    _write_root(scene_root, declaration=None)
    later, taken = "later-skill", "taken-skill"
    _add_skill(scene_root, later)
    _add_skill(scene_root, taken)
    suite_dir = scene_root / "plugins/components" / SUITE
    components = [{"type": "skill", "id": SKILL}, *({"type": "skill", "id": part, "optional": True, "adoptExisting": True} for part in (later, taken))]
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["components"] = components
    (suite_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()
    await installer.install_plugin("skill", taken)
    original = installer._install_plugin

    async def unavailable(plugin_type, plugin_id, **kwargs):
        if plugin_id == later:
            raise FileNotFoundError("not available now")
        return await original(plugin_type, plugin_id, **kwargs)

    monkeypatch.setattr(installer, "_install_plugin", unavailable)
    async with _client() as client:
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        monkeypatch.setattr(installer, "_install_plugin", original)
        assert local.get_record("skill", taken).installedBy == f"component:{SUITE}"
        await installer.install_plugin("skill", later)
        assert local.get_record("skill", later).installedBy is None
        removed = await client.delete(f"/hub/plugins/component/{SUITE}")
    assert removed.status_code == 200, removed.text
    assert local.get_record("skill", later) is not None and local.infer_local_install("skill", later) is not None
    assert local.get_record("skill", taken) is None


class _Deleting:
    """An extension that added SUITE: lists it deletable and deletes it (optionally hiding it from others)."""

    def __init__(self, *, holds: bool = True, refusal=None, private: bool = False):
        self.calls: list[tuple[str, str]] = []
        self.holds = holds
        self.refusal = refusal
        self.private = private

    async def decorate_scene_suites(self, suites):
        return [suite.model_copy(update={"origin": "custom", "deletable": True}) if suite.id == SUITE else suite for suite in suites]

    async def hidden_plugins(self, user):
        # Private to the administrator: hidden from everyone else (the change event asks as nobody).
        return {("component", SUITE)} if self.private and getattr(user, "id", None) != ADMIN.id else set()

    async def delete_scene(self, suite_id, user):
        self.calls.append((suite_id, getattr(user, "id", None)))
        if self.refusal is not None:
            raise self.refusal
        deleted = self.holds and suite_id == SUITE
        if deleted:
            # Deleted, a private scene is hidden from nobody any more (as the enterprise policy does).
            self.private = False
        return deleted


def _registered(policy):
    class _Scope:
        def __enter__(self):
            register_hub_access_policy(policy)
            return policy

        def __exit__(self, *exc):
            unregister_hub_access_policy(policy)

    return _Scope()


async def test_sm49_a_custom_scene_is_deleted_once_it_is_uninstalled(scene_root, secrets, monkeypatch):
    from flocks.hub.scenes import store as scene_store

    events: list[dict] = []

    async def record(event_type, payload):
        if event_type == "hub.scene_suites.changed":
            events.append(payload)

    monkeypatch.setattr("flocks.server.routes.event.publish_event", record)
    with _registered(_Deleting()) as policy:
        async with _client() as admin, _client(MEMBER) as member:
            listed = await _suite(admin)
            assert listed["deletable"] is True and listed["origin"] == "custom"
            assert (await admin.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
            installed = await admin.delete(f"/hub/scene-suites/{SUITE}")
            assert installed.status_code == 409 and installed.json()["detail"]["code"] == "scene_still_installed"
            refused = await member.delete(f"/hub/scene-suites/{SUITE}")
            assert refused.status_code == 403 and refused.json()["detail"]["code"] == "scene_forbidden"
            assert policy.calls == []
            assert (await admin.delete(f"/hub/plugins/component/{SUITE}")).status_code == 200
            # An instance a stopped install left behind goes with the scene.
            await scene_store.update_instance(SUITE, lambda current: current)
            events.clear()
            deleted = await admin.delete(f"/hub/scene-suites/{SUITE}")
            assert deleted.status_code == 200, deleted.text
            assert deleted.json() == {"deleted": True}
    assert policy.calls == [(SUITE, ADMIN.id)]
    assert await scene_store.get_instance(SUITE) is None
    assert events == [{"action": "delete", "suiteId": SUITE}]


async def test_sm49_nothing_is_deletable_without_a_policy_that_lists_it(scene_root):
    async with _client() as admin:
        assert (await _suite(admin))["deletable"] is False
        refused = await admin.delete(f"/hub/scene-suites/{SUITE}")
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_not_deletable"
        assert (await admin.delete("/hub/scene-suites/no-such-scene")).status_code == 404
    # Listed deletable by a policy that turns out not to hold it: not deleted either.
    with _registered(_Deleting(holds=False)) as policy:
        async with _client() as admin:
            refused = await admin.delete(f"/hub/scene-suites/{SUITE}")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "scene_not_deletable"
    assert policy.calls == [(SUITE, ADMIN.id)]


async def test_sm49_a_refusal_is_answered_as_the_policy_said(scene_root):
    from flocks.hub.access import SceneDeletionRefused

    refusal = SceneDeletionRefused(409, "这个场景带来的能力还被其他自定义场景引用，不能删除。", "scene_parts_referenced")
    with _registered(_Deleting(refusal=refusal)):
        async with _client() as admin:
            refused = await admin.delete(f"/hub/scene-suites/{SUITE}")
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "scene_parts_referenced", "message": refusal.message}


async def test_sm49_a_delete_waits_for_the_operation_running_on_the_scene(scene_root):
    from flocks.hub.scenes import service as scene_service

    with _registered(_Deleting()) as policy:
        async with _client() as admin:
            operation = scene_service.claim_operation(SUITE)
            try:
                busy = await admin.delete(f"/hub/scene-suites/{SUITE}")
                assert busy.status_code == 409 and busy.json()["detail"]["code"] == "scene_busy"
            finally:
                scene_service.release_operation(SUITE, operation)
            assert policy.calls == []
            assert (await admin.delete(f"/hub/scene-suites/{SUITE}")).status_code == 200
            # The delete let go of the scene: an install may claim it now.
            scene_service.release_operation(SUITE, scene_service.claim_operation(SUITE))


async def test_sm49_a_deleted_private_scene_is_not_named(scene_root, monkeypatch):
    events: list[dict] = []

    async def record(event_type, payload):
        if event_type == "hub.scene_suites.changed":
            events.append(payload)

    monkeypatch.setattr("flocks.server.routes.event.publish_event", record)
    with _registered(_Deleting(private=True)):
        async with _client() as admin:
            assert (await admin.delete(f"/hub/scene-suites/{SUITE}")).status_code == 200
    assert events == [{"action": "delete"}]


async def test_sm49_a_scene_hidden_from_the_user_is_not_there_to_delete(scene_root):
    class _HiddenFromAdmin(_Deleting):
        async def hidden_plugins(self, user):
            return {("component", SUITE)}

    with _registered(_HiddenFromAdmin()) as policy:
        async with _client() as admin:
            refused = await admin.delete(f"/hub/scene-suites/{SUITE}")
    assert refused.status_code == 404 and refused.json()["detail"]["code"] == "scene_not_accessible"
    assert policy.calls == []


async def test_sm47_pins_per_user_default_to_former_tabs(scene_root, monkeypatch):
    from flocks.hub.scenes import service as scene_service

    def entry(suite_id: str, **over) -> "scene_service.SceneSuiteEntry":
        values = {"id": suite_id, "name": suite_id, "installed": True, "hasWebui": True,
                  "workspaceId": f"{suite_id}_ui", "navPlacement": "soc", "enabled": True, **over}
        return scene_service.SceneSuiteEntry(**values)

    entries = [
        entry("legacy-a", navPlacement="top"),
        entry("legacy-b", navPlacement="top"),
        # Had a tab, but has no pages of its own to show in one.
        entry("legacy-plain", navPlacement="top", hasWebui=False, workspaceId=None),
        entry("legacy-c", navPlacement="top"),
        # A fourth former tab: the default keeps three.
        entry("legacy-d", navPlacement="top"),
        entry("new-a"),
        entry("new-b"),
        entry("locked", locked=True),
        entry("absent", installed=False, navPlacement=None),
        entry("soon", installed=False, navPlacement=None, availability="comingSoon"),
    ]

    async def listing(_user):
        return [item.model_copy() for item in entries]

    monkeypatch.setattr(scene_service, "list_suites", listing)

    async def pins(client: AsyncClient) -> list[str]:
        response = await client.get("/hub/scene-pins")
        assert response.status_code == 200, response.text
        return response.json()["ids"]

    async with _client() as admin, _client(MEMBER) as member:
        listed = (await admin.get("/hub/scene-suites")).json()
        assert {item["id"]: item["pinOrder"] for item in listed if item["pinOrder"] is not None} == {
            "legacy-a": 0, "legacy-b": 1, "legacy-c": 2,
        }
        assert await pins(admin) == ["legacy-a", "legacy-b", "legacy-c"]

        # Once the user chooses there is no limit: a fourth and a fifth pin are tabs too.
        assert (await admin.put("/hub/scene-pins/new-a")).json() == {"ids": ["legacy-a", "legacy-b", "legacy-c", "new-a"]}
        assert (await admin.put("/hub/scene-pins/legacy-d")).json() == {"ids": ["legacy-a", "legacy-b", "legacy-c", "new-a", "legacy-d"]}
        for suite_id in ("legacy-a", "legacy-c", "legacy-d"):
            assert (await admin.delete(f"/hub/scene-pins/{suite_id}")).status_code == 200
        assert (await admin.put("/hub/scene-pins/new-b")).json() == {"ids": ["legacy-b", "new-a", "new-b"]}
        # Pinning a pinned scene again changes nothing.
        assert (await admin.put("/hub/scene-pins/new-a")).json() == {"ids": ["legacy-b", "new-a", "new-b"]}
        for refused in ("legacy-plain", "locked", "absent", "soon"):
            response = await admin.put(f"/hub/scene-pins/{refused}")
            assert response.status_code == 409 and response.json()["detail"]["code"] == "scene_not_pinnable", refused
        assert (await admin.put("/hub/scene-pins/missing")).status_code == 404
        listed = (await admin.get("/hub/scene-suites")).json()
        assert [item["id"] for item in sorted(
            (item for item in listed if item["pinOrder"] is not None), key=lambda item: item["pinOrder"],
        )] == ["legacy-b", "new-a", "new-b"]

        # Another user keeps the former tabs until choosing.
        assert await pins(member) == ["legacy-a", "legacy-b", "legacy-c"]

        # Taking every pin off leaves no tab: the former ones do not come back.
        for suite_id in ("legacy-b", "new-a", "new-b"):
            assert (await admin.delete(f"/hub/scene-pins/{suite_id}")).status_code == 200
        assert await pins(admin) == []

        # A pinned scene that is uninstalled leaves its place to the others.
        assert (await admin.put("/hub/scene-pins/new-a")).status_code == 200
        assert (await admin.put("/hub/scene-pins/new-b")).status_code == 200
        entries[[item.id for item in entries].index("new-a")] = entry("new-a", installed=False, navPlacement=None)
        assert await pins(admin) == ["new-b"]
        assert (await admin.put("/hub/scene-pins/legacy-a")).json() == {"ids": ["new-b", "legacy-a"]}


def _add_part_to_suite(root: Path, skill_id: str) -> None:
    """The suite's release in the test root lists one more (required) skill."""
    _add_skill(root, skill_id)
    folder = root / "plugins/components" / SUITE
    for name in ("manifest.json", "component.json"):
        raw = json.loads((folder / name).read_text(encoding="utf-8"))
        raw["components"] = [*raw["components"], {"type": "skill", "id": skill_id}]
        (folder / name).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    clear_catalog_caches()


async def test_sm55_a_newer_version_adding_parts_updates_from_the_version_page(scene_root, secrets):
    from flocks.hub import local

    async with _client() as client:
        _write_root(scene_root, declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
        ]})
        # The installed copy's history ends at v1.0; the newer version's lists v1.1 as well.
        (scene_root / "plugins/components" / SUITE / "CHANGELOG.md").write_text(
            CHANGELOG[CHANGELOG.index("## v1.0"):], encoding="utf-8",
        )
        assert (await client.post(f"/hub/plugins/component/{SUITE}/install", json={})).status_code == 200
        saved = await client.put(f"/hub/scene-suites/{SUITE}/config", json={"values": {"region": "华北"}, "validate": True})
        assert saved.status_code == 200, saved.text
        _write_root(scene_root, suite_version="1.1.0", declaration={"schemaVersion": "scene.config.v1", "fields": [
            {"key": "region", "label": "区域", "type": "string"},
            {"key": "owner", "label": "负责人", "type": "string", "required": True},
        ]})
        _add_part_to_suite(scene_root, "extra-skill")

        # Incomplete next to the newer version (the page offers its update there, see model.isUpdatable).
        suite = await _suite(client)
        assert (suite["state"], suite["installedVersion"], suite["version"]) == ("partial", "1.0.0", "1.1.0")
        # Its detail lists the newer version's changes, offered.
        versions = (await client.get(f"/hub/scene-suites/{SUITE}")).json()["versions"]
        assert (versions[0]["version"], versions[0]["status"]) == ("1.1", "available")
        # 补全安装 puts the newer version in place too: it waits for what that version adds, on the version page.
        repair = await client.post(f"/hub/plugins/component/{SUITE}/install", json={})
        assert repair.status_code == 409 and repair.json()["detail"]["code"] == "scene_update_config_required"
        assert "版本页" in repair.json()["detail"]["message"]

        check = (await client.get(f"/hub/scene-suites/{SUITE}/update-check")).json()
        assert [field["key"] for field in check["missing"]] == ["owner"]
        prepared = await client.put(f"/hub/scene-suites/{SUITE}/config/prepared", json={"targetVersion": "1.1.0", "values": {"owner": "安全组"}})
        assert prepared.status_code == 200 and prepared.json()["ok"] is True
        updated = await client.post(f"/hub/plugins/component/{SUITE}/update", json={})
        assert updated.status_code == 200, updated.text

        suite = await _suite(client)
        assert suite["state"] == "installed" and suite["installedVersion"] == "1.1.0" and suite["configured"] is True
        assert (await client.get(f"/hub/scene-suites/{SUITE}/config")).json()["values"] == {"region": "华北", "owner": "安全组"}
        for skill_id in (SKILL, "extra-skill"):
            record = local.get_record("skill", skill_id)
            assert record is not None and record.installedBy == f"component:{SUITE}"
            assert Path(record.installPath).is_dir()
