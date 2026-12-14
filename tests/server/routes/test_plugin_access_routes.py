"""The pages' routes under the plugin rules (several accounts, the rules on).

Case list (编号 | 场景):
  R1 the skill list and detail leave out a colleague's personal skill; its
     owner sees it, admins once it is shared
  R2 a member creates a skill: it is theirs; a colleague it is shared with may
     use but not change or delete it; the owner deletes it and its rule goes
  R3 a member creates an agent: theirs, without the permission rules they
     sent; built-in agents stay admin-only
  R4 workflow routes ask the level the route needs (view, use, edit, manage)
  R5 the hub catalog carries each row's access, lists personal plugins
     (includeLocal) and narrows by level and ownership; a page counts the rows
     at each level under every filter but the level one (the 权限 row); the
     search finds a personal plugin by its owner's name (作者)
  R6 sharing through /api/plugin-access: a member's share with everyone waits
     in the approvals list until an admin approves it
  R7 with the rules off (one-user install) nothing changes and the status
     says so
  R8 a plugin a member may not see is left out of the access summaries and
     of the tool list, page and detail
  R9 an admin does not see a colleague's skill shared with nobody (skill list
     and detail, change and delete, sharing dialog, hub catalog, the
     hand-over list names none of it); while its share to everyone waits the
     admin reads it read-only and approves it, then manages it
  R10 an admin's hub: the 权限 row files official plugins under 可使用 and
     their own personal plugins under 可编辑; the 授权对象 row counts each
     subject (roles included) and the plugins opened to nobody; picking the
     member role narrows to the plugins it is named on, at its level; a batch
     in 覆盖 mode goes through the route
  R13 every change made through /api/plugin-access leaves a plugin_access.*
     audit event naming who did it and what it touched (settings, user groups,
     grants and batches, use / share / transfer requests and their decisions,
     cancels, hand-overs) and what holds after it, not what the request sent
     (a batch's 可编辑 lowered to 可使用, an owner's change keeping an admin's
     deny, a pending share's proposal, a group's fields that did change); a
     refused change leaves none; a failing audit sink does not undo the change
  R14 the hub lists what was made locally before the rules came on (no owner,
     no rule): a skill and an agent made on the pages, a workflow, a tool and
     a device on disk (.yaml, .yml; not a tool's .handler.py), an imported
     skill, the project's legacy and draft-only workflows (not a template-only
     one) -- once each, everyone's to use, with no hub install or remove; a hub
     plugin made locally is not listed twice
  R15 what an admin makes on the pages besides skills, agents and workflows --
     a custom device template, a YAML tool, a WebUI page, created or imported --
     follows the install policy as a hub install does: with 严格白名单 it is
     open to no member; with 默认协同 the tool and pages are everyone's and the
     device is open to no member; a tool added to a provider already there and
     a page imported over one keep their rule
  R16 a tool's rule follows its plugin's definitions on disk: a provider
     emptied by deleting its tools starts closed again under 严格白名单; a
     standalone tool sharing a provider's id keeps that provider's rule; a tool
     granted to a member, deleted and made again does not keep the grant; a tool
     named like a tools/ category (mcp) is a plugin of its own
  R17 an import does not overwrite a page of a scene workspace, nor a
     workspace folder of the same name: 409, the workspace stays as it was
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

ACCOUNTS = {"admin": "admin", "alice": "member", "bob": "member", "carol": "member"}


def _user(name: str) -> SimpleNamespace:
    return SimpleNamespace(id=f"u-{name}", username=name, role=ACCOUNTS[name], status="active")


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Requests carry the API token; this decides which account it stands for."""
    from flocks.auth.context import AuthUser
    from flocks.auth.service import AuthService
    from flocks.plugin_access import hook, resolve, users
    from flocks.plugin_access.store import AccessStore
    from flocks.server import auth as auth_module

    monkeypatch.setenv("FLOCKS_PLUGIN_ACCESS", "on")
    current = {"name": "admin"}

    def token_user() -> AuthUser:
        user = _user(current["name"])
        return AuthUser(id=user.id, username=user.username, role=user.role, status="active")

    async def list_users(cls=None):
        return [_user(name) for name in ACCOUNTS]

    async def get_user_by_id(user_id: str):
        return next((_user(n) for n in ACCOUNTS if f"u-{n}" == user_id), None)

    monkeypatch.setattr(auth_module, "_build_api_token_user", token_user)
    monkeypatch.setattr(AuthService, "list_users", list_users)
    monkeypatch.setattr(AuthService, "get_user_by_id", get_user_by_id)
    from flocks.skill.skill import Skill

    Skill.clear_cache()
    AccessStore._reset_for_testing()
    users.forget()
    resolve.invalidate()
    hook._reset_for_testing()

    def sign_in(name: str) -> None:
        current["name"] = name

    yield sign_in
    Skill.clear_cache()
    AccessStore._reset_for_testing()
    users.forget()
    resolve.invalidate()


async def _create_skill(client, name: str) -> None:
    resp = await client.post("/api/skills", json={"name": name, "description": f"{name} skill", "content": "Body."})
    assert resp.status_code == 201, resp.text


async def test_r1_r2_skills(client, signed_in):
    signed_in("alice")
    await _create_skill(client, "alice-notes")
    view = (await client.get("/api/plugin-access/plugins/skill/alice-notes")).json()
    assert (view["ownership"], view["ownerName"], view["isOwner"]) == ("personal", "alice", True)

    signed_in("bob")
    names = {item["name"] for item in (await client.get("/api/skills")).json()}
    assert "alice-notes" not in names
    assert (await client.get("/api/skills/alice-notes")).status_code == 404
    assert (await client.delete("/api/skills/alice-notes")).status_code == 404

    signed_in("admin")
    assert "alice-notes" not in {item["name"] for item in (await client.get("/api/skills")).json()}

    signed_in("alice")
    shared = await client.put("/api/plugin-access/plugins/skill/alice-notes", json={
        "grants": [{"subject": {"kind": "user", "id": "u-bob"}, "level": "use"}],
    })
    assert shared.json()["status"] == "applied", shared.text

    signed_in("admin")
    assert "alice-notes" in {item["name"] for item in (await client.get("/api/skills")).json()}

    signed_in("bob")
    assert (await client.get("/api/skills/alice-notes")).status_code == 200
    changed = await client.put("/api/skills/alice-notes", json={"name": "alice-notes", "description": "x", "content": "y"})
    assert changed.status_code == 403 and "没有开放编辑给你" in changed.json()["message"]
    assert (await client.delete("/api/skills/alice-notes")).status_code == 403
    assert (await client.patch("/api/skills/alice-notes/toggle")).status_code == 403

    signed_in("alice")
    assert (await client.put("/api/skills/alice-notes", json={"name": "alice-notes", "description": "x", "content": "y"})).status_code == 200
    assert (await client.delete("/api/skills/alice-notes")).status_code == 204
    from flocks.plugin_access.store import AccessStore

    assert "skill:alice-notes" not in (await AccessStore.state(fresh=True)).rules


async def test_r3_agents(client, signed_in):
    signed_in("bob")
    resp = await client.post("/api/agent", json={
        "name": "bob-helper", "prompt": "help", "mode": "subagent",
        "permission": [{"permission": "*", "action": "allow", "pattern": "*"}],
    })
    assert resp.status_code == 200, resp.text
    assert all(rule.get("action") != "allow" or rule.get("permission") != "*" for rule in resp.json()["permission"])
    view = (await client.get("/api/plugin-access/plugins/agent/bob-helper")).json()
    assert view["ownership"] == "personal" and view["isOwner"]

    signed_in("carol")
    assert (await client.get("/api/agent/bob-helper")).status_code == 404
    assert "bob-helper" not in {a["name"] for a in (await client.get("/api/agent")).json()}
    assert (await client.put("/api/agent/rex", json={"prompt": "pwned"})).status_code == 403

    signed_in("bob")
    assert (await client.put("/api/agent/bob-helper", json={"description": "mine"})).status_code == 200
    assert (await client.delete("/api/agent/bob-helper")).status_code == 200


async def test_r4_workflow_route_levels(signed_in, monkeypatch):
    from flocks.plugin_access import guards, service
    from flocks.plugin_access.models import Grant, GrantSubject
    from flocks.plugin_access.users import principal_of
    from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user

    alice = principal_of(_user("alice"))
    await service.claim(alice, "workflow", "wf1")
    await service.set_grants(alice, "workflow", "wf1", [Grant(subject=GrantSubject(kind="user", id="u-bob"), level="use")])

    def request(method: str, path: str):
        return SimpleNamespace(
            path_params={"workflow_id": "wf1"}, method=method,
            scope={"route": SimpleNamespace(path="/api" + path)},
        )

    token = set_current_auth_user(AuthUser(id="u-bob", username="bob", role="member", status="active"))
    try:
        await guards.workflow_guard(request("GET", "/workflow/{workflow_id}"))
        await guards.workflow_guard(request("POST", "/workflow/{workflow_id}/run"))
        with pytest.raises(HTTPException) as edit:
            await guards.workflow_guard(request("PUT", "/workflow/{workflow_id}"))
        assert edit.value.status_code == 403
        with pytest.raises(HTTPException) as delete:
            await guards.workflow_guard(request("DELETE", "/workflow/{workflow_id}"))
        assert delete.value.status_code == 403
    finally:
        reset_current_auth_user(token)
    token = set_current_auth_user(AuthUser(id="u-carol", username="carol", role="member", status="active"))
    try:
        with pytest.raises(HTTPException) as hidden:
            await guards.workflow_guard(request("POST", "/workflow/{workflow_id}/run"))
        assert hidden.value.status_code == 404
    finally:
        reset_current_auth_user(token)


async def test_r5_hub_catalog(client, signed_in):
    signed_in("alice")
    await _create_skill(client, "alice-notes")
    rows = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "ownership": "personal"})).json()
    mine = [row for row in rows if row["id"] == "alice-notes"]
    assert mine and mine[0]["source"] == "local" and mine[0]["access"]["isOwner"] is True
    assert all(row["access"]["ownership"] == "personal" for row in rows)
    edit_rows = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "access": "edit"})).json()
    assert {row["id"] for row in edit_rows} == {"alice-notes"}

    page = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200})).json()
    counts = page["facets"]["access"]
    assert sum(counts.values()) == page["total"] and counts["edit"] == 1
    edit_page = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200, "access": "edit"})).json()
    assert edit_page["total"] == 1 and edit_page["facets"]["access"] == counts
    personal = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200, "ownership": "personal"})).json()
    assert personal["facets"]["access"] == {"edit": 1}

    # 作者: a colleague's own plugin is found by its owner's name, listed or paged.
    await _create_skill(client, "triage-notes")
    found = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "q": "ALICE"})).json()
    assert {row["id"]: row["author"] for row in found if row["source"] == "local"} == {
        "alice-notes": "alice", "triage-notes": "alice",
    }
    paged = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200, "q": "alice"})).json()
    assert "triage-notes" in {row["id"] for row in paged["items"]}

    signed_in("bob")
    rows = (await client.get("/api/hub/catalog", params={"includeLocal": "true"})).json()
    assert "alice-notes" not in {row["id"] for row in rows}
    assert all(row["access"] is not None for row in rows)
    assert "triage-notes" not in {row["id"] for row in (await client.get(
        "/api/hub/catalog", params={"includeLocal": "true", "q": "alice"},
    )).json()}


async def test_r6_share_with_everyone_waits_for_admin(client, signed_in):
    signed_in("alice")
    await _create_skill(client, "alice-notes")
    pending = (await client.put("/api/plugin-access/plugins/skill/alice-notes", json={
        "grants": [{"subject": {"kind": "all"}, "level": "use"}], "note": "for the team",
    })).json()
    assert pending["status"] == "pending"

    signed_in("bob")
    assert (await client.get("/api/skills/alice-notes")).status_code == 404
    assert (await client.get("/api/plugin-access/requests")).json() == []

    signed_in("admin")
    status = (await client.get("/api/plugin-access/status")).json()
    assert status["enabled"] and status["isAdmin"] and status["pending"] == 1
    requests = (await client.get("/api/plugin-access/requests", params={"status": "pending"})).json()
    assert requests[0]["kind"] == "share" and requests[0]["canDecide"]
    approved = await client.post(f"/api/plugin-access/requests/{requests[0]['id']}/approve", json={"note": ""})
    assert approved.json()["status"] == "approved"

    signed_in("bob")
    assert (await client.get("/api/skills/alice-notes")).status_code == 200
    bad = await client.put("/api/plugin-access/plugins/nonsense/x", json={"grants": []})
    assert bad.status_code == 400


async def test_r7_rules_off(client, signed_in, monkeypatch):
    monkeypatch.setenv("FLOCKS_PLUGIN_ACCESS", "off")
    signed_in("admin")
    status = (await client.get("/api/plugin-access/status")).json()
    assert status["enabled"] is False
    await _create_skill(client, "plain")
    rows = (await client.get("/api/hub/catalog", params={"includeLocal": "true"})).json()
    assert all(row.get("access") is None for row in rows)
    assert all(row["source"] != "local" for row in rows)


async def test_r8_hidden_plugins_stay_out_of_summaries_and_tools(client, signed_in, monkeypatch):
    signed_in("alice")
    await _create_skill(client, "alice-secret")
    own = (await client.post("/api/plugin-access/summaries", json={"type": "skill", "ids": ["alice-secret"]})).json()
    assert own["items"]["alice-secret"]["isOwner"]
    signed_in("bob")
    resp = await client.post("/api/plugin-access/summaries", json={"type": "skill", "ids": ["alice-secret"]})
    assert resp.status_code == 200 and resp.json()["items"] == {}

    signed_in("admin")
    name = (await client.get("/api/tools")).json()[0]["name"]
    from flocks.plugin_access import resolve

    monkeypatch.setattr(resolve, "tool_plugins", lambda: {name: resolve.PluginRef("tool", "edr")})
    closed = await client.put("/api/plugin-access/plugins/tool/edr", json={"grants": []})
    assert closed.status_code == 200, closed.text

    signed_in("bob")
    assert name not in {tool["name"] for tool in (await client.get("/api/tools")).json()}
    page = (await client.get("/api/tools/page", params={"q": name, "limit": 200})).json()
    assert name not in {item["name"] for item in page["items"]}
    assert (await client.get(f"/api/tools/{name}")).status_code == 404
    signed_in("admin")
    assert (await client.get(f"/api/tools/{name}")).status_code == 200
    page = (await client.get("/api/tools/page", params={"q": name, "limit": 200})).json()
    assert name in {item["name"] for item in page["items"]}


async def test_r9_admins_do_not_see_a_colleagues_unshared_skill(client, signed_in):
    signed_in("alice")
    await _create_skill(client, "alice-notes")
    change = {"name": "alice-notes", "description": "x", "content": "y"}

    signed_in("admin")
    assert "alice-notes" not in {item["name"] for item in (await client.get("/api/skills")).json()}
    assert (await client.get("/api/skills/alice-notes")).status_code == 404
    assert (await client.put("/api/skills/alice-notes", json=change)).status_code == 404
    assert (await client.delete("/api/skills/alice-notes")).status_code == 404
    assert (await client.get("/api/plugin-access/plugins/skill/alice-notes")).status_code == 404
    rows = (await client.get("/api/hub/catalog", params={"includeLocal": "true"})).json()
    assert "alice-notes" not in {row["id"] for row in rows}
    assert (await client.get("/api/plugin-access/users/u-alice/owned")).json() == {"plugins": [], "hiddenCount": 1}

    signed_in("alice")
    pending = (await client.put("/api/plugin-access/plugins/skill/alice-notes", json={
        "grants": [{"subject": {"kind": "all"}, "level": "use"}],
    })).json()
    assert pending["status"] == "pending"

    signed_in("admin")
    view = (await client.get("/api/plugin-access/plugins/skill/alice-notes")).json()
    assert (view["level"], view["canManage"]) == ("view", False)
    assert (await client.get("/api/skills/alice-notes")).status_code == 200  # read before deciding
    assert (await client.put("/api/skills/alice-notes", json=change)).status_code == 403
    requests = (await client.get("/api/plugin-access/requests", params={"status": "pending"})).json()
    approved = await client.post(f"/api/plugin-access/requests/{requests[0]['id']}/approve", json={"note": ""})
    assert approved.json()["status"] == "approved"
    view = (await client.get("/api/plugin-access/plugins/skill/alice-notes")).json()
    assert (view["level"], view["canManage"]) == ("edit", True)
    owned = (await client.get("/api/plugin-access/users/u-alice/owned")).json()
    assert [item["id"] for item in owned["plugins"]] == ["alice-notes"] and owned["hiddenCount"] == 0


async def test_r10_admins_act_on_a_colleagues_skill_only_once_it_is_shared(client, signed_in):
    from flocks.hub import access as hub_access
    from flocks.plugin_access.hub_policy import PluginAccessHubPolicy

    signed_in("alice")
    await _create_skill(client, "alice-notes")

    signed_in("admin")
    assert (await client.post("/api/skills/alice-notes/install-deps", json={})).status_code == 404

    signed_in("alice")
    pending = (await client.put("/api/plugin-access/plugins/skill/alice-notes", json={
        "grants": [{"subject": {"kind": "all"}, "level": "use"}],
    })).json()
    assert pending["status"] == "pending"

    # Waiting for approval: the admin may look, not remove it from the Hub nor run its install specs.
    signed_in("admin")
    policy = PluginAccessHubPolicy()
    hub_access.register_policy(policy)  # as the app does when it starts
    try:
        removed = await client.delete("/api/hub/plugins/skill/alice-notes")
    finally:
        hub_access.unregister_policy(policy)
    assert removed.status_code == 403, removed.text
    assert "审批通过前只能查看" in removed.text
    assert (await client.post("/api/skills/alice-notes/install-deps", json={})).status_code == 403

    signed_in("alice")
    assert (await client.get("/api/skills/alice-notes")).status_code == 200


async def test_r11_workflow_services_of_a_colleagues_unshared_workflow(client, signed_in):
    from flocks.plugin_access import service
    from flocks.plugin_access.users import principal_of
    from flocks.server.routes import workflow as workflow_routes

    alice = principal_of(_user("alice"))
    await service.claim(alice, "workflow", "wf-alice")
    await workflow_routes.WorkflowStore.kv_put(
        workflow_routes._api_service_key("wf-alice"),
        {"workflowId": "wf-alice", "apiKey": "k-secret", "status": "stopped", "publishedAt": 1},
    )

    signed_in("admin")
    listed = (await client.get("/api/workflow-services")).json()
    assert "wf-alice" not in {item["workflowId"] for item in listed}
    assert (await client.get("/api/workflow/wf-alice/service")).status_code == 404

    signed_in("alice")
    assert (await client.put("/api/plugin-access/plugins/workflow/wf-alice", json={
        "grants": [{"subject": {"kind": "all"}, "level": "use"}],
    })).json()["status"] == "pending"

    # Waiting for approval: the admin sees the service, not the key that calls it.
    signed_in("admin")
    one = (await client.get("/api/workflow/wf-alice/service")).json()
    listed = {item["workflowId"]: item for item in (await client.get("/api/workflow-services")).json()}
    assert "apiKey" not in one and one["apiKeyConfigured"] is True
    assert "apiKey" not in listed["wf-alice"]


async def test_r10_admin_hub_roles_and_counts(client, signed_in):
    signed_in("admin")
    await _create_skill(client, "admin-notes")
    page = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200})).json()
    assert page["facets"]["access"].get("edit") == 1  # their own skill; official plugins are 可使用
    assert page["facets"]["ownership"] == {"personal": 1, "official": page["total"] - 1}
    # Each row's counts leave out its own filter, not the others.
    personal = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200, "ownership": "personal"})).json()
    assert personal["total"] == 1 and personal["facets"]["ownership"] == page["facets"]["ownership"]
    editable = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200, "access": "edit"})).json()
    assert editable["facets"]["ownership"] == {"personal": 1}
    assert set(page["facets"]["access"]) <= {"view", "use", "edit"}
    official = next(row for row in page["items"] if row["access"]["ownership"] == "official")
    assert official["access"]["shownLevel"] == "use"
    plugin_id = official["access"].get("runtimeId", official["id"])

    put = await client.put(f"/api/plugin-access/plugins/{official['type']}/{plugin_id}", json={
        "grants": [{"subject": {"kind": "role", "id": "member"}, "level": "view"}],
    })
    assert put.json()["status"] == "applied"
    page = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200})).json()
    subjects = page["facets"]["subjects"]
    assert subjects["role:member"] == 1
    # Their own skill is shared with nobody yet; every other plugin is everyone's (no rule).
    assert subjects["none"] == 1 and subjects["all"] == page["total"] - 2
    narrowed = (await client.get("/api/hub/catalog", params={"limit": 200, "subject": "role:member"})).json()
    assert [row["id"] for row in narrowed["items"]] == [official["id"]]
    assert narrowed["items"][0]["access"]["subjectLevel"] == "view"

    batch = await client.post("/api/plugin-access/batch", json={
        "plugins": [{"type": official["type"], "id": plugin_id}],
        "subject": {"kind": "role", "id": "member"}, "level": "deny", "mode": "replace",
    })
    assert batch.json()["changed"] == 1
    page = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200})).json()
    assert page["facets"]["subjects"]["none"] == 2  # only a deny left: opened to nobody, as the skill
    bad = await client.post("/api/plugin-access/batch", json={
        "plugins": [{"type": official["type"], "id": plugin_id}], "subject": {"kind": "all"}, "level": "use", "mode": "overwrite",
    })
    assert bad.status_code == 422


def test_r12_install_may_open_to_every_member():
    from pydantic import ValidationError

    from flocks.server.routes.hub import HubInstallRequest

    assert HubInstallRequest(access="role_member").access == "role_member"
    with pytest.raises(ValidationError):
        HubInstallRequest(access="role_admin")


async def test_r9_summaries_for_a_tool_named_by_a_node_read_its_plugin(client, signed_in, monkeypatch):
    """The workflow drawer asks about the tools its nodes call; a run checks the plugin that provides them."""
    from flocks.plugin_access import resolve

    monkeypatch.setattr(resolve, "tool_plugins", lambda: {"virustotal_ip_query": resolve.PluginRef("tool", "virustotal")})
    signed_in("admin")
    shared = await client.put(
        "/api/plugin-access/plugins/tool/virustotal",
        json={"grants": [{"subject": {"kind": "user", "id": "u-bob"}, "level": "view"}]},
    )
    assert shared.status_code == 200, shared.text

    signed_in("bob")
    resp = await client.post("/api/plugin-access/summaries", json={"type": "tool", "ids": ["virustotal_ip_query"]})
    assert resp.status_code == 200
    assert resp.json()["items"]["virustotal_ip_query"]["level"] == "view"


@pytest.fixture
def audit_sink():
    """Swap the registered audit sink (what Pro registers) for the test's; the default comes back after."""
    from flocks import audit

    before = audit.get_sink()

    def use(emit) -> None:
        audit.register_sink(type("TestSink", (), {"emit": classmethod(lambda cls, event_type, payload: emit(event_type, payload))}))

    yield use
    audit.register_sink(before)


@pytest.fixture
def audit_events(audit_sink):
    """The audit events the routes emit, as (event_type, payload)."""
    events: list[tuple[str, dict]] = []

    async def emit(event_type: str, payload: dict) -> None:
        events.append((event_type, payload))

    audit_sink(emit)
    return events


def _of(events, action: str) -> list[dict]:
    return [payload for event_type, payload in events if event_type == f"plugin_access.{action}"]


async def test_r13_changes_leave_audit_events(client, signed_in, audit_events):
    signed_in("admin")
    group = (await client.post("/api/plugin-access/groups", json={"name": "soc", "members": ["u-bob"]})).json()
    created = _of(audit_events, "group_create")
    assert len(created) == 1 and created[0]["resource"] == {"type": "user_group", "id": group["id"]}
    assert (created[0]["actor_id"], created[0]["actor_name"], created[0]["members"]) == ("u-admin", "admin", ["u-bob"])

    await client.put(f"/api/plugin-access/groups/{group['id']}", json={"members": ["u-carol"], "disabled": True})
    updated = _of(audit_events, "group_update")[0]
    assert (updated["members_added"], updated["members_removed"]) == (["u-carol"], ["u-bob"])
    assert updated["changes"] == {"disabled": {"from": False, "to": True}}
    # The page sends the name and the members back unchanged: only the description changed.
    await client.put(f"/api/plugin-access/groups/{group['id']}", json={
        "name": "soc", "description": "SOC 值班", "members": ["u-carol"],
    })
    described = _of(audit_events, "group_update")[1]
    assert described["changes"] == {"description": {"from": "", "to": "SOC 值班"}}
    assert "members_added" not in described and "members_removed" not in described

    settings = await client.put("/api/plugin-access/settings", json={"new_plugin_default": "none", "members_can_discover": True})
    assert settings.status_code == 200, settings.text
    assert _of(audit_events, "settings_update")[0]["settings"]["new_plugin_default"] == "none"

    # Grants: an owner's change applies, keeping the deny an admin set; a share with everyone waits.
    signed_in("alice")
    await _create_skill(client, "alice-notes")
    await client.put("/api/plugin-access/plugins/skill/alice-notes", json={
        "grants": [{"subject": {"kind": "user", "id": "u-bob"}, "level": "view"}],
    })
    signed_in("admin")
    blocked = (await client.post("/api/plugin-access/groups", json={"name": "blocked"})).json()
    bob_view = {"subject": {"kind": "user", "id": "u-bob"}, "level": "view"}
    blocked_deny = {"subject": {"kind": "group", "id": blocked["id"]}, "level": "deny"}
    await client.put("/api/plugin-access/plugins/skill/alice-notes", json={"grants": [bob_view, blocked_deny]})
    signed_in("alice")
    kept = await client.put("/api/plugin-access/plugins/skill/alice-notes", json={"grants": [bob_view]})
    assert kept.json()["status"] == "applied", kept.text
    shared = await client.put("/api/plugin-access/plugins/skill/alice-notes", json={
        "grants": [{"subject": {"kind": "all"}, "level": "view"}], "note": "team",
    })
    grants = _of(audit_events, "grants_update")
    assert [(g["outcome"], g["resource"]["id"], g["actor_id"]) for g in grants] == [
        ("applied", "skill:alice-notes", "u-alice"), ("applied", "skill:alice-notes", "u-admin"),
        ("applied", "skill:alice-notes", "u-alice"), ("pending", "skill:alice-notes", "u-alice"),
    ]
    assert (grants[2]["requested_grants"], grants[2]["grants"]) == ([bob_view], [bob_view, blocked_deny])
    assert grants[3]["request_id"] == shared.json()["request"]["id"]
    assert "grants" not in grants[3]  # nothing changed yet: the proposal is what waits
    assert grants[3]["proposed_grants"] == [{"subject": {"kind": "all", "id": ""}, "level": "view"}, blocked_deny]

    signed_in("admin")
    share_id = shared.json()["request"]["id"]
    await client.post(f"/api/plugin-access/requests/{share_id}/approve", json={"note": "ok"})
    approved = _of(audit_events, "request_approve")[0]
    assert (approved["request_id"], approved["request_kind"], approved["request_status"]) == (share_id, "share", "approved")
    assert (approved["requester_id"], approved["plugin"], approved["actor_id"]) == ("u-alice", "skill:alice-notes", "u-admin")

    # A use request, approved; another rejected; a third cancelled by its requester.
    signed_in("bob")
    asked = (await client.post("/api/plugin-access/plugins/skill/alice-notes/request-use", json={"note": "pls"})).json()
    assert _of(audit_events, "request_use")[0]["request_id"] == asked["id"]
    signed_in("admin")
    await client.post(f"/api/plugin-access/requests/{asked['id']}/approve", json={})
    assert [e["request_status"] for e in _of(audit_events, "request_approve")] == ["approved", "approved"]

    signed_in("carol")
    asked = (await client.post("/api/plugin-access/plugins/skill/alice-notes/request-use", json={})).json()
    signed_in("admin")
    await client.post(f"/api/plugin-access/requests/{asked['id']}/reject", json={"note": "no"})
    rejected = _of(audit_events, "request_reject")[0]
    assert (rejected["request_status"], rejected["decision_note"], rejected["requester_id"]) == ("rejected", "no", "u-carol")
    signed_in("carol")
    asked = (await client.post("/api/plugin-access/plugins/skill/alice-notes/request-use", json={})).json()
    await client.post(f"/api/plugin-access/requests/{asked['id']}/cancel")
    assert _of(audit_events, "request_cancel")[0]["request_status"] == "cancelled"

    # Ownership: a transfer offered, a batch grant, a hand-over.
    signed_in("alice")
    offer = (await client.post("/api/plugin-access/plugins/skill/alice-notes/transfer", json={"to": "u-bob"})).json()
    transfer = _of(audit_events, "request_transfer")[0]
    assert (transfer["request_id"], transfer["target_user_id"]) == (offer["id"], "u-bob")

    signed_in("admin")
    batch = await client.post("/api/plugin-access/batch", json={
        "plugins": [{"type": "skill", "id": "alice-notes"}], "subject": {"kind": "user", "id": "u-carol"}, "level": "use",
    })
    assert batch.status_code == 200, batch.text
    assert set(batch.json()) == {"changed", "skipped"}  # the response stays as it was
    batched = _of(audit_events, "grants_batch")[0]
    assert batched["applied"] == [{"plugin": "skill:alice-notes", "level": "use"}]
    assert batched["grant_subject"] == {"kind": "user", "id": "u-carol"}
    assert "subject" not in batched  # the trail reads that key as who acted
    # 可编辑 on an official plugin is lowered to 可使用: the trail says 可使用.
    await client.post("/api/plugin-access/batch", json={
        "plugins": [{"type": "workflow", "id": "wf-official"}], "subject": {"kind": "user", "id": "u-bob"}, "level": "edit",
    })
    lowered = _of(audit_events, "grants_batch")[1]
    assert (lowered["requested_level"], lowered["applied"]) == ("edit", [{"plugin": "workflow:wf-official", "level": "use"}])

    moved = (await client.post("/api/plugin-access/users/u-alice/handoff", json={"to": "u-carol"})).json()
    handoff = _of(audit_events, "handoff")[0]
    assert handoff["resource"] == {"type": "user", "id": "u-alice"}
    assert (handoff["to_user_id"], handoff["moved"]) == ("u-carol", moved["moved"])

    await client.delete(f"/api/plugin-access/groups/{group['id']}")
    deleted = _of(audit_events, "group_delete")[0]
    assert (deleted["group_name"], deleted["resource"]["id"]) == ("soc", group["id"])
    assert all(payload["ip"] for _, payload in audit_events)


async def test_r13_a_big_batch_stays_whole_and_skipped_plugins_tell_no_grants(client, signed_in, audit_events):
    """Flocks Pro's audit bridge cuts one detail value past 4096 characters: a long list is split."""
    signed_in("alice")
    await _create_skill(client, "alice-private")  # shared with nobody: the admin may not manage it
    signed_in("admin")
    ids = [f"triage-skill-{index:03d}" for index in range(100)]
    batch = await client.post("/api/plugin-access/batch", json={
        "plugins": [{"type": "skill", "id": plugin_id} for plugin_id in ids + ["alice-private"]],
        "subject": {"kind": "user", "id": "u-carol"}, "level": "use",
    })
    assert batch.status_code == 200 and batch.json()["changed"] == 100, batch.text
    event = _of(audit_events, "grants_batch")[0]
    parts = sorted((key for key in event if key == "applied" or key.startswith("applied_")), key=lambda k: (len(k), k))
    assert len(parts) > 1
    assert all(len(json.dumps(event[key], ensure_ascii=False)) <= 4096 for key in event)
    applied = [item for key in parts for item in event[key]]
    assert applied == [{"plugin": f"skill:{plugin_id}", "level": "use"} for plugin_id in ids]
    assert [item["id"] for item in event["skipped"]] == ["alice-private"]


async def test_r13_an_unreadable_store_after_the_change_keeps_it(client, signed_in, audit_events, monkeypatch):
    """The audit reads the rules again after a change: if that fails, the change still stands."""
    from flocks.plugin_access.store import AccessStore

    signed_in("admin")
    mutate, state = AccessStore.mutate.__func__, AccessStore.state.__func__
    changed = {"done": False}

    async def mutate_then_break(cls, change):
        result = await mutate(cls, change)
        changed["done"] = True
        return result

    async def state_after(cls, *, fresh: bool = False):
        if changed["done"] and fresh:
            raise RuntimeError("storage gone")
        return await state(cls, fresh=fresh)

    monkeypatch.setattr(AccessStore, "mutate", classmethod(mutate_then_break))
    monkeypatch.setattr(AccessStore, "state", classmethod(state_after))
    single = await client.put("/api/plugin-access/plugins/skill/solo", json={
        "grants": [{"subject": {"kind": "user", "id": "u-bob"}, "level": "use"}],
    })
    assert single.status_code == 200 and single.json()["status"] == "applied", single.text
    changed["done"] = False
    batch = await client.post("/api/plugin-access/batch", json={
        "plugins": [{"type": "skill", "id": "solo-2"}], "subject": {"kind": "user", "id": "u-bob"}, "level": "use",
    })
    assert batch.status_code == 200 and batch.json()["changed"] == 1, batch.text
    single_event, = _of(audit_events, "grants_update")
    batch_event, = _of(audit_events, "grants_batch")
    assert "grants" not in single_event and single_event["requested_grants"]
    assert "applied" not in batch_event and batch_event["changed"] == 1


async def test_r13_refusals_leave_none_and_a_failing_sink_keeps_the_change(client, signed_in, audit_sink):
    events: list[str] = []

    async def failing(event_type: str, payload: dict) -> None:
        events.append(event_type)
        raise RuntimeError("audit store down")

    audit_sink(failing)
    signed_in("bob")
    refused = await client.post("/api/plugin-access/groups", json={"name": "mine"})
    assert refused.status_code == 403 and events == []

    signed_in("admin")
    created = await client.post("/api/plugin-access/groups", json={"name": "soc"})
    assert created.status_code == 200, created.text
    assert events == ["plugin_access.group_create"]
    assert any(group["name"] == "soc" for group in (await client.get("/api/plugin-access/groups")).json())


async def test_r14_hub_lists_plugins_made_before_the_rules(client, signed_in, monkeypatch, tmp_path):
    from flocks.plugin_access import resolve

    project = tmp_path / "project"
    (project / ".flocks").mkdir(parents=True)
    monkeypatch.chdir(project)  # the workflow page also reads the project's workflow directories
    # One account, the rules off: what the admin made then has no owner.
    monkeypatch.setenv("FLOCKS_PLUGIN_ACCESS", "off")
    signed_in("admin")
    await _create_skill(client, "old-notes")
    made = await client.post("/api/agent", json={"name": "old-helper", "prompt": "help", "mode": "subagent"})
    assert made.status_code == 200, made.text
    source = tmp_path / "imported" / "old-imported"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: old-imported\ndescription: imported skill\n---\nBody.\n", encoding="utf-8")
    imported = await client.post("/api/skills/install", json={"source": str(source)})
    assert imported.status_code == 200 and imported.json()["skill_name"] == "old-imported", imported.text
    plugins = resolve.user_plugins_root()
    workflow = plugins / "workflows" / "old-flow"
    workflow.mkdir(parents=True)
    (workflow / "workflow.json").write_text('{"id": "old-flow", "name": "Old flow", "nodes": [], "edges": []}', encoding="utf-8")
    (plugins / "tools" / "api" / "old_api").mkdir(parents=True)
    (plugins / "tools" / "api" / "old_api" / "old_api.yaml").write_text("name: old_api_lookup\n", encoding="utf-8")
    (plugins / "tools" / "device" / "old_dev_v1").mkdir(parents=True)
    (plugins / "tools" / "device" / "old_dev_v1" / "old_dev.yaml").write_text("name: old_dev_query\n", encoding="utf-8")
    (plugins / "tools" / "mcp").mkdir(parents=True)
    (plugins / "tools" / "mcp" / "old_mcp.yaml").write_text("name: old_mcp\n", encoding="utf-8")
    (plugins / "tools" / "mcp" / "README.md").write_text("not a plugin\n", encoding="utf-8")
    (plugins / "tools" / "api" / "old-tool.yml").write_text("name: old_tool_lookup\n", encoding="utf-8")
    (plugins / "tools" / "api" / "old-tool.handler.py").write_text("def handle(**kw):\n    return kw\n", encoding="utf-8")
    # The project's directories, as the workflow page reads them: a legacy one, and a draft only.
    legacy = project / ".flocks" / "workflow" / "legacy-proj"
    legacy.mkdir(parents=True)
    (legacy / "workflow.json").write_text('{"id": "legacy-proj", "name": "Legacy", "nodes": [], "edges": []}', encoding="utf-8")
    draft = project / ".flocks" / "plugins" / "workflows" / "draft-proj"
    draft.mkdir(parents=True)
    (draft / "workflow.edit.md").write_text("# Draft\n", encoding="utf-8")
    # A workflow in the legacy global directory, a leftover config.json under its id in the new one:
    # the page reads the legacy definition, so does the hub.
    from flocks.config.config import get_flocks_root

    kept = get_flocks_root() / "workflow" / "legacy-glob"
    kept.mkdir(parents=True)
    (kept / "workflow.json").write_text('{"id": "legacy-glob", "name": "Kept", "nodes": [], "edges": []}', encoding="utf-8")
    (plugins / "workflows" / "legacy-glob").mkdir(parents=True)
    (plugins / "workflows" / "legacy-glob" / "config.json").write_text("{}", encoding="utf-8")
    hidden = plugins / "workflows" / "template-only"
    hidden.mkdir(parents=True)
    (hidden / "workflow.json").write_text(
        '{"id": "template-only", "name": "T", "nodes": [], "edges": [], "metadata": {"templateOnly": true}}', encoding="utf-8",
    )
    # A hub plugin made locally (copied in by hand) is the hub's row, not a second one.
    hub_row = next(
        row for row in (await client.get("/api/hub/catalog")).json()
        if row["type"] == "workflow" and row["state"] == "available"
    )
    copied = plugins / "workflows" / hub_row["id"]
    copied.mkdir(parents=True)
    (copied / "workflow.json").write_text('{"id": "x", "name": "x", "nodes": [], "edges": []}', encoding="utf-8")
    resolve.invalidate()

    # Several accounts now: the rules come on.
    monkeypatch.setenv("FLOCKS_PLUGIN_ACCESS", "on")
    expected = {
        ("skill", "old-notes"), ("skill", "old-imported"), ("agent", "old-helper"), ("workflow", "old-flow"),
        ("tool", "old_api"), ("device", "old_dev_v1"), ("tool", "old_mcp"), ("tool", "old-tool"),
        ("workflow", "legacy-proj"), ("workflow", "draft-proj"), ("workflow", "legacy-glob"),
    }
    listed_on_page = {item["id"] for item in (await client.get("/api/workflow")).json()}
    assert {"old-flow", "legacy-proj", "draft-proj", "legacy-glob"} <= listed_on_page and "template-only" not in listed_on_page
    for name in ("admin", "bob"):
        signed_in(name)
        rows = (await client.get("/api/hub/catalog", params={"includeLocal": "true"})).json()
        keys = [(row["type"], row["id"]) for row in rows]
        assert len(keys) == len(set(keys)), "a plugin is listed twice"
        local = {(row["type"], row["id"]): row for row in rows if row["source"] == "local"}
        assert set(local) == expected, (name, sorted(local))
        for row in local.values():
            # No owner: everyone may use it, as every plugin without a rule; no one's name as author.
            assert row["author"] is None and row["state"] == "installed"
            assert row["access"]["ownership"] == "official" and row["access"]["isOwner"] is False
            assert row["access"]["level"] == ("edit" if name == "admin" else "use")
        for term in ("old", "proj", "glob"):
            page = (await client.get("/api/hub/catalog", params={"includeLocal": "true", "limit": 200, "q": term})).json()
            assert {key for key in expected if term in key[1]} <= {(row["type"], row["id"]) for row in page["items"]}

    # A personal plugin made now is still its owner's, and only theirs to see.
    signed_in("alice")
    await _create_skill(client, "alice-notes")
    mine = {row["id"]: row for row in (await client.get("/api/hub/catalog", params={"includeLocal": "true"})).json()}
    assert mine["alice-notes"]["author"] == "alice" and mine["alice-notes"]["access"]["isOwner"] is True
    assert "old-notes" in mine
    signed_in("bob")
    assert "alice-notes" not in {row["id"] for row in (await client.get("/api/hub/catalog", params={"includeLocal": "true"})).json()}


def _page_archive(page_id: str) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(f"{page_id}/manifest.json", json.dumps({
            "id": page_id, "title": page_id, "route": f"/contracts/webui/{page_id}", "icon": "LayoutDashboard",
            "order": 10, "enabled": True, "placement": "home.after", "entry": "src/index.tsx", "updatedAt": 1,
        }))
        zf.writestr(f"{page_id}/src/index.tsx", "export default function Page(){return <div>ok</div>;}")
    return buffer.getvalue()


async def test_r15_admin_made_devices_tools_and_pages_follow_the_install_policy(client, signed_in, monkeypatch, tmp_path):
    from flocks.contracts.webui.builder import WebUIPageBuilder
    from flocks.contracts.webui.store import WebUIPagesStore
    from flocks.plugin_access import resolve
    from flocks.plugin_access.store import AccessStore
    from flocks.server.routes import device as device_routes
    from flocks.server.routes import webui as webui_routes
    from flocks.tool import tool_loader
    from flocks.tool.device.models import DeviceTemplate
    from flocks.tool.registry import ToolRegistry

    # Tools are written under the user's plugins directory, where the rules find them.
    monkeypatch.setattr(tool_loader, "_TOOLS_SUBDIR", resolve.user_plugins_root() / "tools")
    monkeypatch.setenv("FLOCKS_CONTRACTS_WEBUI_ROOT", str(tmp_path / "pages"))
    store = WebUIPagesStore()
    webui_routes.reset_route_dependencies(store=store, builder=WebUIPageBuilder(store))
    # The template's files and the tool reload are the device page's business (tests/tool).
    monkeypatch.setattr(device_routes, "create_custom_device_template", lambda body: DeviceTemplate(
        plugin_id=body.plugin_id, storage_key=body.plugin_id, service_id=body.service_id, name=body.name,
        installed=True, state="installed", source="global",
    ))

    async def make(suffix: str) -> None:
        device = await client.post("/api/devices/templates/custom", json={
            "plugin_id": f"dev_{suffix}", "name": f"Device {suffix}", "service_id": f"dev_{suffix}",
        })
        assert device.status_code == 201, device.text
        tool = await client.post("/api/tools", json={
            "name": f"lookup_{suffix}", "handler": {"type": "http", "method": "GET", "url": "https://example.invalid"},
        })
        assert tool.status_code == 201, tool.text
        page = await client.post("/api/contracts/webui/pages", json={"id": f"page-{suffix}", "title": suffix})
        assert page.status_code == 201, page.text
        imported = await client.post(
            "/api/contracts/webui/pages/import",
            files={"file": (f"imported-{suffix}.zip", _page_archive(f"imported-{suffix}"), "application/zip")},
        )
        assert imported.status_code == 200, imported.text

    async def rules() -> dict:
        return {key: [g.subject.key() for g in rule.grants] for key, rule in (await AccessStore.state(fresh=True)).rules.items()}

    from flocks.hub import access as hub_access
    from flocks.plugin_access.hub_policy import PluginAccessHubPolicy

    async def bob_sees() -> tuple[set[str], set[str]]:
        signed_in("bob")
        tools = {item["name"] for item in (await client.get("/api/tools")).json()}
        pages = set()
        for page_id in ("page-strict", "imported-strict", "page-open", "imported-open"):
            if (await client.get(f"/api/contracts/webui/pages/{page_id}")).status_code == 200:
                pages.add(page_id)
        signed_in("admin")
        return tools, pages

    policy = PluginAccessHubPolicy()
    hub_access.register_policy(policy)  # as the app does when it starts: pages ask it who may open them
    try:
        signed_in("admin")
        strict = await client.put("/api/plugin-access/settings", json={"new_plugin_default": "none", "members_can_discover": False})
        assert strict.status_code == 200, strict.text
        await make("strict")
        made = await rules()
        for key in ("device:dev_strict", "tool:lookup_strict", "webui:page-strict", "webui:imported-strict"):
            assert made.get(key) == [], (key, made)  # a rule, opened to nobody: admins only

        opened = await client.put("/api/plugin-access/settings", json={"new_plugin_default": "all", "members_can_discover": False})
        assert opened.status_code == 200, opened.text
        await make("open")
        made = await rules()
        assert made.get("device:dev_open") == []  # a device starts closed whatever the default
        for key in ("tool:lookup_open", "webui:page-open", "webui:imported-open"):
            assert key not in made, (key, made)  # no rule: everyone's, as a hub plugin installed open

        tools, pages = await bob_sees()
        assert "lookup_open" in tools and "lookup_strict" not in tools
        assert pages == {"page-open", "imported-open"}

        # Joining a plugin already there, or importing over one, leaves its rule as it was.
        await client.put("/api/plugin-access/settings", json={"new_plugin_default": "none", "members_can_discover": False})
        provider_tool = await client.post("/api/tools", json={
            "name": "lookup_more", "provider": "shared_api",
            "handler": {"type": "http", "method": "GET", "url": "https://example.invalid"},
        })
        assert provider_tool.status_code == 201, provider_tool.text
        assert (await rules()).get("tool:shared_api") == []  # the provider's first tool starts it
        await client.put("/api/plugin-access/plugins/tool/shared_api", json={
            "grants": [{"subject": {"kind": "user", "id": "u-bob"}, "level": "use"}],
        })
        second = await client.post("/api/tools", json={
            "name": "lookup_again", "provider": "shared_api",
            "handler": {"type": "http", "method": "GET", "url": "https://example.invalid"},
        })
        assert second.status_code == 201, second.text
        reimported = await client.post(
            "/api/contracts/webui/pages/import?overwrite=true",
            files={"file": ("imported-open.zip", _page_archive("imported-open"), "application/zip")},
        )
        assert reimported.status_code == 200, reimported.text
        made = await rules()
        assert made.get("tool:shared_api") == ["user:u-bob"]
        assert "webui:imported-open" not in made
    finally:
        hub_access.unregister_policy(policy)
        for name in [n for n in list(ToolRegistry._tools) if n.startswith("lookup_")]:
            ToolRegistry._tools.pop(name, None)


async def test_r16_tool_rules_follow_the_definitions_on_disk(client, signed_in, monkeypatch):
    from flocks.plugin_access import resolve
    from flocks.plugin_access.store import AccessStore
    from flocks.tool import tool_loader
    from flocks.tool.registry import ToolRegistry

    monkeypatch.setattr(tool_loader, "_TOOLS_SUBDIR", resolve.user_plugins_root() / "tools")
    handler = {"type": "http", "method": "GET", "url": "https://example.invalid"}

    async def default(value: str) -> None:
        resp = await client.put("/api/plugin-access/settings", json={"new_plugin_default": value, "members_can_discover": False})
        assert resp.status_code == 200, resp.text

    async def make(name: str, provider: str | None = None) -> None:
        body = {"name": name, "handler": handler, **({"provider": provider} if provider else {})}
        resp = await client.post("/api/tools", json=body)
        assert resp.status_code == 201, resp.text

    async def rule(plugin_id: str):
        found = (await AccessStore.state(fresh=True)).rules.get(f"tool:{plugin_id}")
        return None if found is None else [g.subject.key() for g in found.grants]

    signed_in("admin")
    try:
        # A provider whose only tool was deleted leaves its directory behind: its next first tool is new.
        await default("all")
        await make("emptied_one", "emptied_api")
        assert (await client.delete("/api/tools/emptied_one")).status_code == 200
        await default("none")
        await make("emptied_two", "emptied_api")
        assert await rule("emptied_api") == []

        # A standalone tool named like a provider that is there shares its id: the provider stays open.
        await default("all")
        await make("open_member_tool", "shared_open")
        await default("none")
        await make("shared_open")
        assert await rule("shared_open") is None

        # Granted, deleted, made again: the new tool is not the old one's to the member.
        await make("granted_tool")
        shared = await client.put("/api/plugin-access/plugins/tool/granted_tool", json={
            "grants": [{"subject": {"kind": "user", "id": "u-bob"}, "level": "use"}],
        })
        assert shared.status_code == 200, shared.text
        assert await rule("granted_tool") == ["user:u-bob"]
        assert (await client.delete("/api/tools/granted_tool")).status_code == 200
        assert await rule("granted_tool") is None
        await make("granted_tool")
        assert await rule("granted_tool") == []

        # A tools/ category directory (mcp, api, ...) holds other plugins, not one under its name.
        mcp = resolve.user_plugins_root() / "tools" / "mcp"
        mcp.mkdir(parents=True, exist_ok=True)
        (mcp / "some_server.yaml").write_text("name: some_server\n", encoding="utf-8")
        await make("mcp")
        assert await rule("mcp") == []
    finally:
        for name in ("emptied_one", "emptied_two", "open_member_tool", "shared_open", "granted_tool", "mcp"):
            ToolRegistry._tools.pop(name, None)


async def test_r17_import_does_not_overwrite_a_workspace_page(client, signed_in, monkeypatch, tmp_path):
    from flocks.contracts.webui.builder import WebUIPageBuilder
    from flocks.contracts.webui.store import WebUIPagesStore
    from flocks.server.routes import webui as webui_routes

    root, project = tmp_path / "pages", tmp_path / "project-pages"
    store = WebUIPagesStore(root=root, project_root=project, legacy_root=None)
    webui_routes.reset_route_dependencies(store=store, builder=WebUIPageBuilder(store))

    def manifest(page_id: str) -> str:
        return json.dumps({
            "id": page_id, "title": page_id, "route": f"/contracts/webui/{page_id}", "icon": "LayoutDashboard",
            "order": 10, "enabled": True, "placement": "home.after", "entry": "src/index.tsx", "updatedAt": 1,
        })

    workspace = root / "opsdesk"
    (workspace / "alerts" / "src").mkdir(parents=True)
    (workspace / "workspace.json").write_text(json.dumps({
        "id": "opsdesk", "title": "Ops", "icon": "ShieldCheck", "order": 10, "enabled": True, "placement": "sceneWorkspace",
        "defaultPageId": "ops-alerts", "sections": [{"id": "main", "label": "Main", "pageIds": ["ops-alerts"], "defaultPageId": "ops-alerts"}],
    }), encoding="utf-8")
    (workspace / "alerts" / "manifest.json").write_text(manifest("ops-alerts"), encoding="utf-8")
    (workspace / "alerts" / "src" / "index.tsx").write_text("export default function Page(){return <div>alerts</div>;}", encoding="utf-8")
    (project / "proj-page" / "src").mkdir(parents=True)
    (project / "proj-page" / "manifest.json").write_text(manifest("proj-page"), encoding="utf-8")
    (project / "proj-page" / "src" / "index.tsx").write_text("export default 1;\n", encoding="utf-8")

    def files(base):
        return sorted(str(path.relative_to(base)) for path in base.rglob("*"))

    before, project_before = files(root), files(project)
    signed_in("admin")
    # A workspace's page, and a workspace folder of the page's name: not replaced by a standalone copy.
    for page_id in ("ops-alerts", "opsdesk"):
        resp = await client.post(
            "/api/contracts/webui/pages/import?overwrite=true",
            files={"file": (f"{page_id}.zip", _page_archive(page_id), "application/zip")},
        )
        assert resp.status_code == 409, (page_id, resp.text)
    assert files(root) == before
    # A standalone page of the project is restored over as before: a copy in the user's root.
    restored = await client.post(
        "/api/contracts/webui/pages/import?overwrite=true",
        files={"file": ("proj-page.zip", _page_archive("proj-page"), "application/zip")},
    )
    assert restored.status_code == 200, restored.text
    assert (root / "proj-page" / "manifest.json").is_file()
    assert files(project) == project_before
