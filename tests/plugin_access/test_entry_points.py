"""Where plugins are used without a tool call, and the cases the first review found.

Case list (编号 | 场景):
  E1 a session's agent is checked on every turn: view-only or revoked stops
     the turn, admins pass; the runner ends the turn with the reason and
     never calls the model
  E2 choosing an agent to chat with needs use (hidden: 404, view-only: 403)
  E3 an agent's configured skills load only as far as the session's user may
     use them, official agents included (S3 covers their declared tools);
     a name with spaces around it is checked as the skill the prompt loads
  E4 a sub-workflow node needs use unless its parent is official (S3); the
     engine stops the run before loading the child
  E5 a tool call over HTTP borrows no agent's tools; the runner's own session
     of an official agent does (S3)
  E6 a workflow draft (only workflow.md) is its creator's
  E7 copying a script into a colleague's text-only skill is refused: the
     path the copy lands on is checked, not the target typed; the same for a
     skill loaded from .claude/skills (copy and move of a tree)
  E8 file tools never change a plugin's name, whoever asks: a new name in
     SKILL.md (edit, write, apply_patch, a copy over it) or a plugin's
     directory moved among the plugins; text edits and moving a plugin out
     of the plugins still go through
  E9 a group's plugin list leaves out what the member may not see
  E10 a use request asked against rules that changed since is invalid; a
     group deny makes the approval invalid; a normal approval gives use
  E11 a batch deny on a plugin without a rule keeps everyone else's use
  E12 a script added in a subdirectory is seen once the code check's cache
     is older than its TTL, or after invalidate()
  E13 the hub policy: a scene's use and a page need use; the page list
     leaves out pages the user may not open; a scene's workspace closes to a
     user who may only see the scene, or who is denied it (every suite that
     ships the workspace is asked: a shared one opens from a suite they may use)
  E14 installing a suite opens or closes only what it installs: parts that
     were there before, and parts the deployment provides, keep who may use them
  E15 what a suite installed follows later changes of the suite (谁能用, an
     approved use request, a batch; installed open to everyone and narrowed
     later): a part set on its own, or there before, keeps its setting
  E16 only what the suite installed follows it: a part that was there before,
     or was set on its own since, keeps its grants even when they are the
     ones the suite had (谁能用, an approved use request, a batch)
  E17 uninstalling a suite takes the rules of the parts it removed: installed
     again with another choice, they start from that choice
  E18 an admin runs and changes nothing of a colleague's plugin shared with
     nobody, wherever it is named: a session's agent (every turn), choosing
     it to chat, Rex's calls (a workflow, an agent, removing a skill, a
     workflow's configuration), a sub-workflow, a scene, a page and the page
     list, Rex's file tools; one shared with someone else runs as before;
     admins still install skills through Rex
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from flocks.hooks.pipeline import HookContext
from flocks.plugin_access import hook, resolve, runtime, service
from flocks.plugin_access.models import Grant, GrantSubject
from flocks.plugin_access.store import AccessStore

from .conftest import edit_args, tool_args, write_skill


def _grant(kind: str, level: str, subject_id: str = "") -> Grant:
    return Grant(subject=GrantSubject(kind=kind, id=subject_id), level=level)


def _execution(user, tool, args, *, call="c1", session="s1", agent="rex", working_dir=None) -> dict:
    return {
        "tool": {"name": tool, "validated_input": args, "working_dir": working_dir},
        "session": {"id": session},
        "execution": {"tool_call_id": call},
        "actor": {"subject": {"id": f"u-{user}", "type": "user"}, "agent": {"id": agent}},
    }


async def _before(user, tool, args, **kwargs):
    if tool in hook.FILE_TOOLS:
        tool_args(tool, args)
    ctx = HookContext(stage="tool.execute.before", input={"tool_execution": _execution(user, tool, args, **kwargs)})
    await hook.PluginAccessGuard().tool_before(ctx)
    decision = ctx.output.get("decision")
    return decision["reason"] if decision else None


async def _after(user, tool, args, **kwargs) -> None:
    ctx = HookContext(stage="tool.execute.after", input={
        "tool_execution": _execution(user, tool, args, **kwargs), "outcome": {"status": "success"},
    })
    await hook.PluginAccessGuard().tool_after(ctx)


def _sessions(monkeypatch, mapping: dict) -> None:
    """Session id -> the account it runs for."""
    async def actor_for_session(session_id):
        return mapping.get(session_id)

    monkeypatch.setattr(runtime, "actor_for_session", actor_for_session)


def _write_workflow(root: Path, workflow_id: str, *, draft_only: bool = False, code: bool = True) -> Path:
    folder = root / "plugins" / "workflows" / workflow_id
    folder.mkdir(parents=True, exist_ok=True)
    if draft_only:
        (folder / "workflow.md").write_text(f"# {workflow_id}\n", encoding="utf-8")
    else:
        node = (
            {"id": "n", "type": "python", "code": "outputs['done'] = inputs.get('value', 'x')"}
            if code else {"id": "n", "type": "llm", "prompt": "hi"}
        )
        (folder / "workflow.json").write_text(
            json.dumps({"name": workflow_id, "start": "n", "nodes": [node], "edges": []}), encoding="utf-8",
        )
    resolve.invalidate()
    return folder


# ---------------------------------------------------------------------------
# E1 E2 E3 agents
# ---------------------------------------------------------------------------


async def test_e1_session_agent_checked_every_turn(access_env, account, monkeypatch):
    admin, bob = account("admin"), account("bob")
    _sessions(monkeypatch, {"s-bob": bob, "s-admin": admin})
    await service.set_grants(admin, "agent", "helper", [_grant("all", "view")])

    refusal = await runtime.agent_refusal("helper", "s-bob")
    assert refusal and "没有开放给你使用" in refusal and "插件广场" in refusal
    assert await runtime.agent_refusal("helper", "s-admin") is None

    await service.set_grants(admin, "agent", "helper", [_grant("all", "view"), _grant("user", "use", "u-bob")])
    assert await runtime.agent_refusal("helper", "s-bob") is None
    # Revoked: the next turn stops.
    await service.set_grants(admin, "agent", "helper", [_grant("user", "deny", "u-bob"), _grant("all", "use")])
    assert "不存在或没有开放给你" in await runtime.agent_refusal("helper", "s-bob")


async def test_e1_runner_stops_the_turn(access_env, account, monkeypatch):
    from unittest.mock import AsyncMock

    from flocks.session.runner import SessionRunner
    from flocks.session.session import SessionInfo

    admin, bob = account("admin"), account("bob")
    _sessions(monkeypatch, {"ses_pa": bob})
    await service.set_grants(admin, "agent", "helper", [_grant("all", "view")])
    session = SessionInfo.model_construct(
        id="ses_pa", projectID="project", directory="/tmp/project", agent="helper",
        provider="p", model="m", model_pinned=True, model_auto=False,
    )
    runner = SessionRunner(session=session, provider_id="p", model_id="m")
    helper = SimpleNamespace(name="helper", steps=None, mode="primary", prompt="", tools=[], skills=[])
    monkeypatch.setattr("flocks.session.runner.Agent.get", AsyncMock(return_value=helper))
    error_message = AsyncMock()
    call_llm = AsyncMock()
    monkeypatch.setattr(runner, "_create_error_assistant_message", error_message)
    monkeypatch.setattr(runner, "_call_llm", call_llm)
    last_user = SimpleNamespace(id="msg_user", agent="helper", role="user")

    result = await runner._process_step([last_user], last_user)
    assert result.action == "stop" and "没有开放给你使用" in result.error
    assert error_message.await_args.kwargs["error_dict"]["name"] == "PluginAccessDenied"
    call_llm.assert_not_awaited()


async def test_e2_choosing_an_agent_to_chat_needs_use(access_env, account, set_user, monkeypatch):
    from flocks.agent.registry import Agent
    from flocks.server.routes.session import _require_agent_usable_for_chat

    async def get(name):
        return SimpleNamespace(name=name, tags=[], hidden=False, mode="primary", delegatable=True)

    monkeypatch.setattr(Agent, "get", get)
    admin = account("admin")
    await service.set_grants(admin, "agent", "helper", [_grant("all", "view"), _grant("user", "deny", "u-carol")])

    set_user("bob")
    with pytest.raises(HTTPException) as refused:
        await _require_agent_usable_for_chat("helper")
    assert refused.value.status_code == 403
    set_user("carol")
    with pytest.raises(HTTPException) as hidden:
        await _require_agent_usable_for_chat("helper")
    assert hidden.value.status_code == 404
    set_user("admin")
    await _require_agent_usable_for_chat("helper")
    set_user("bob")
    await _require_agent_usable_for_chat("rex")  # no rule: everyone's


async def test_e3_agent_skills_follow_the_agent(access_env, account, monkeypatch):
    admin, alice = account("admin"), account("alice")
    _sessions(monkeypatch, {"s-alice": alice})
    await service.set_grants(admin, "skill", "secret", [])  # closed to members
    await service.claim(alice, "agent", "mine")

    personal = SimpleNamespace(name="mine", skills=["open", "secret"])
    assert await runtime.agent_skill_names(personal, "s-alice") == ["open"]
    # An official agent brings the tools it declares (S3), not skills closed to its user.
    official = SimpleNamespace(name="helper", skills=["open", "secret"])
    assert await runtime.agent_skill_names(official, "s-alice") == ["open"]
    # A name typed with spaces around it is the skill the prompt loads (it trims them): checked as that one.
    padded = SimpleNamespace(name="helper", skills=["open", " secret "])
    assert await runtime.agent_skill_names(padded, "s-alice") == ["open"]
    _sessions(monkeypatch, {"s-admin": admin})
    assert await runtime.agent_skill_names(official, "s-admin") == ["open", "secret"]


# ---------------------------------------------------------------------------
# E4 sub-workflows
# ---------------------------------------------------------------------------


async def test_e4_subworkflow_needs_use_unless_parent_is_official(access_env, account):
    from flocks.tool import ToolContext
    from flocks.workflow import fs_store
    from flocks.workflow.runner import run_workflow

    admin, alice = account("admin"), account("alice")
    _write_workflow(access_env.root, "child")
    await service.set_grants(admin, "workflow", "child", [])  # members may not run it
    await service.claim(alice, "workflow", "parent")  # alice's own workflow

    def ctx(user: str, parent: str) -> ToolContext:
        return ToolContext(session_id="s-wf", message_id="m-wf",
                           extra={"plugin_access": {"user_id": f"u-{user}", "workflow_id": parent}})

    refusal = await hook.subworkflow_refusal(ctx("alice", "parent"), "child")
    assert refusal and "不存在或没有开放给你" in refusal
    assert await hook.subworkflow_refusal(ctx("admin", "parent"), "child") is None
    assert await hook.subworkflow_refusal(ctx("alice", "official-parent"), "child") is None  # S3

    fs_store._workspace_root = None

    def run(parent: str, user: str):
        return run_workflow(
            workflow={"id": parent, "start": "call", "edges": [],
                      "nodes": [{"id": "call", "type": "subworkflow", "workflow_id": "child"}]},
            inputs={"value": "ok"}, ensure_requirements=False, tool_context=ctx(user, parent),
        )

    stopped = await asyncio.to_thread(run, "parent", "alice")
    assert stopped.status != "SUCCEEDED"
    assert "不存在或没有开放给你" in json.dumps([stopped.error, stopped.history], ensure_ascii=False, default=str)
    passed = await asyncio.to_thread(run, "official-parent", "alice")
    assert passed.status == "SUCCEEDED", passed


# ---------------------------------------------------------------------------
# E5 S3 only for the runner's own session
# ---------------------------------------------------------------------------


async def test_e5_http_tool_calls_borrow_no_agent(access_env, account, monkeypatch):
    from flocks.session.core.session_state import clear_session_agent, set_session_agent

    admin = account("admin")
    await service.set_grants(admin, "tool", "edr", [])  # members may not use the tool
    monkeypatch.setattr(resolve, "tool_plugins", lambda: {"edr_query": resolve.PluginRef("tool", "edr")})
    monkeypatch.setattr(resolve, "agent_index", lambda: {"helper": object()})
    real_describe = resolve.describe

    async def describe(plugin_type, plugin_id, **kwargs):
        if (plugin_type, plugin_id) == ("agent", "helper"):
            return resolve.PluginInfo("agent", "helper", "helper", False, declared_tools=["edr_query"])
        return await real_describe(plugin_type, plugin_id, **kwargs)

    monkeypatch.setattr(resolve, "describe", describe)

    # The request names the agent; no runner runs it in that session.
    assert await _before("bob", "edr_query", {}, agent="helper", session="s-http")
    set_session_agent("s-helper", "helper")
    try:
        assert await _before("bob", "edr_query", {}, agent="helper", session="s-helper") is None
        with hook.scoped({"direct": True}):  # the HTTP tool routes
            assert await _before("bob", "edr_query", {}, agent="helper", session="s-helper", call="c2")
    finally:
        clear_session_agent("s-helper")


async def test_e5_a_dependency_opened_by_its_tool_name_lets_the_group_call_it(access_env, account, monkeypatch):
    """一键补齐 names the tool a workflow node calls (huorong_clnts); the call checks the device plugin
    that provides it, and passes once the group has it."""
    admin = account("admin")
    monkeypatch.setattr(resolve, "tool_plugins", lambda: {"huorong_clnts": resolve.PluginRef("device", "huorong_edr_v1_0")})
    await service.set_grants(admin, "device", "huorong_edr_v1_0", [])  # only admins may use it
    group = await service.create_group(admin, "SecOps", members=["u-bob"])
    assert await _before("bob", "huorong_clnts", {})
    await service.batch_grant(admin, [("tool", "huorong_clnts")], GrantSubject(kind="group", id=group.id), "use")
    assert await _before("bob", "huorong_clnts", {}) is None
    assert await _before("carol", "huorong_clnts", {})


# ---------------------------------------------------------------------------
# E6 E7 E8 the file tools
# ---------------------------------------------------------------------------


async def test_e6_workflow_draft_is_its_creators(access_env, account):
    alice, bob = account("alice"), account("bob")
    target = access_env.root / "plugins" / "workflows" / "draft1" / "workflow.md"
    args = {"filePath": str(target), "content": "# draft\n"}
    assert await _before("alice", "write", args) is None
    target.parent.mkdir(parents=True)
    target.write_text("# draft\n", encoding="utf-8")
    await _after("alice", "write", args)

    verdict = await service.decision(alice, "workflow", "draft1")
    assert (verdict.ownership, verdict.owner_id) == ("personal", "u-alice")
    assert not (await service.decision(bob, "workflow", "draft1")).visible
    refused = await _before("bob", "edit", edit_args(target, ("draft", "mine")), call="c2")
    assert refused


async def test_e7_copy_checks_where_it_lands(access_env, account):
    alice = account("alice")
    folder = write_skill(access_env.root, "notes")
    await service.claim(alice, "skill", "notes")
    await service.set_grants(alice, "skill", "notes", [_grant("user", "edit", "u-bob")])
    script = access_env.project / "run.py"
    script.write_text("print('x')\n", encoding="utf-8")

    refused = await _before("bob", "copy", {"sourcePath": str(script), "targetPath": str(folder)})
    assert refused and "代码" in refused
    tree = access_env.project / "bundle"
    (tree / "scripts").mkdir(parents=True)
    (tree / "scripts" / "go.sh").write_text("echo x\n", encoding="utf-8")
    assert await _before("bob", "copy", {"sourcePath": str(tree), "targetPath": str(folder)}, call="c2")
    # Text the edit grant covers still goes in.
    note = access_env.project / "extra.md"
    note.write_text("more\n", encoding="utf-8")
    assert await _before("bob", "copy", {"sourcePath": str(note), "targetPath": str(folder)}, call="c3") is None

    # The same for a skill loaded from .claude/skills: what a tree brings is checked wherever it lands.
    from flocks.skill.skill import Skill

    compat = access_env.project / ".claude" / "skills" / "notes2"
    compat.mkdir(parents=True)
    (compat / "SKILL.md").write_text("---\nname: notes2\ndescription: notes2 skill\n---\nDo the thing.\n", encoding="utf-8")
    Skill.clear_cache()
    resolve.invalidate()
    await service.claim(alice, "skill", "notes2")
    await service.set_grants(alice, "skill", "notes2", [_grant("user", "edit", "u-bob")])
    for tool, call in (("copy", "c4"), ("move", "c5")):
        refused = await _before("bob", tool, {"sourcePath": str(tree), "targetPath": str(compat)}, call=call)
        assert refused and "代码" in refused, tool
    texts = access_env.project / "texts"
    texts.mkdir()
    (texts / "more.md").write_text("more\n", encoding="utf-8")
    assert await _before("bob", "copy", {"sourcePath": str(texts), "targetPath": str(compat)}, call="c6") is None


async def test_e8_file_tools_never_rename_a_plugin(access_env, account):
    alice, bob = account("alice"), account("bob")
    folder = write_skill(access_env.root, "notes")
    other = write_skill(access_env.root, "taken")
    await service.claim(alice, "skill", "notes")
    await service.claim(bob, "skill", "taken")
    await service.set_grants(alice, "skill", "notes", [_grant("user", "edit", "u-bob")])
    skill_md = folder / "SKILL.md"

    rename = edit_args(skill_md, ("name: notes", "name: notes2"))
    for user, call in (("bob", "c1"), ("alice", "c2"), ("admin", "c3")):
        refused = await _before(user, "edit", rename, call=call)
        assert refused and "改名" in refused, user
    # Onto a colleague's skill's name: refused before anything is written, both rules as they were.
    refused = await _before("alice", "edit", edit_args(skill_md, ("name: notes", "name: taken")), call="c4")
    assert refused and "改名" in refused
    state = await AccessStore.state(fresh=True)
    assert state.rules["skill:notes"].owner_id == "u-alice" and state.rules["skill:taken"].owner_id == "u-bob"
    assert "name: taken" in (other / "SKILL.md").read_text(encoding="utf-8")

    # Text the edit grant covers still goes through.
    assert await _before("bob", "edit", edit_args(skill_md, ("Do the thing.", "Do it well.")), call="c5") is None
    renamed_text = skill_md.read_text(encoding="utf-8").replace("name: notes", "name: notes2")
    refused = await _before("alice", "write", {"filePath": str(skill_md), "content": renamed_text}, call="c6")
    assert refused and "改名" in refused
    patch = "*** Begin Patch\n*** Update File: " + str(skill_md) + "\n@@\n-name: notes\n+name: notes2\n*** End Patch"
    refused = await _before("alice", "apply_patch", {"patchText": patch}, call="c7")
    assert refused and "改名" in refused
    incoming = access_env.project / "SKILL.md"
    incoming.write_text(renamed_text, encoding="utf-8")
    refused = await _before("alice", "copy", {"sourcePath": str(incoming), "targetPath": str(folder)}, call="c8")
    assert refused and "改名" in refused
    incoming.write_text(skill_md.read_text(encoding="utf-8"), encoding="utf-8")
    assert await _before("alice", "copy", {"sourcePath": str(incoming), "targetPath": str(folder)}, call="c9") is None

    old = _write_workflow(access_env.root, "flow1", code=False)
    await service.claim(alice, "workflow", "flow1")
    refused = await _before("alice", "move", {"sourcePath": str(old), "targetPath": str(old.parent / "flow2")}, call="c10")
    assert refused and "改名" in refused
    # Out of the plugins it is the owner's to take away, as a delete is.
    archive = access_env.project / "archive"
    archive.mkdir()
    assert await _before("alice", "move", {"sourcePath": str(old), "targetPath": str(archive)}, call="c11") is None


# ---------------------------------------------------------------------------
# E9 E10 E11 E12 the rules themselves
# ---------------------------------------------------------------------------


async def test_e9_group_list_is_what_the_member_gets(access_env, account):
    admin, bob = account("admin"), account("bob")
    group = await service.create_group(admin, "soc", members=["u-bob", "u-carol"])
    await service.set_grants(admin, "skill", "a", [_grant("group", "use", group.id)])
    await service.set_grants(admin, "skill", "b", [_grant("group", "use", group.id), _grant("user", "deny", "u-bob")])
    assert [item["id"] for item in await service.group_plugins(bob, group.id)] == ["a"]
    assert [item["id"] for item in await service.group_plugins(account("carol"), group.id)] == ["a", "b"]
    assert {item["id"]: item["ownership"] for item in await service.group_plugins(admin, group.id)} == {"a": "official", "b": "official"}


async def test_e10_use_requests_follow_the_rules_now(access_env, account):
    admin, bob = account("admin"), account("bob")
    write_skill(access_env.root, "tips")
    await service.set_grants(admin, "skill", "tips", [_grant("all", "view")])

    stale = await service.request_use(bob, "skill", "tips")
    await service.set_grants(admin, "skill", "tips", [_grant("all", "view"), _grant("user", "deny", "u-bob")])
    closed = await service.decide_request(admin, stale.id, True)
    assert closed.status == "invalid"
    assert (await service.decision(bob, "skill", "tips")).level == "none"  # the deny stays

    await service.set_grants(admin, "skill", "tips", [_grant("all", "view")])
    group = await service.create_group(admin, "contractors")
    await service.set_grants(admin, "skill", "tips", [_grant("all", "view"), _grant("group", "deny", group.id)])
    asked = await service.request_use(bob, "skill", "tips")
    await service.update_group(admin, group.id, members=["u-bob"])
    blocked = await service.decide_request(admin, asked.id, True)
    assert blocked.status == "invalid" and "仍被拒绝" in blocked.decision_note
    assert "user" not in {g.subject.kind for g in (await AccessStore.state(fresh=True)).rules["skill:tips"].grants}

    await service.update_group(admin, group.id, members=[])
    fine = await service.request_use(bob, "skill", "tips")
    assert (await service.decide_request(admin, fine.id, True)).status == "approved"
    assert (await service.decision(bob, "skill", "tips")).usable


async def test_e11_first_batch_deny_keeps_everyone_else(access_env, account):
    admin, bob, carol = account("admin"), account("bob"), account("carol")
    group = await service.create_group(admin, "interns", members=["u-carol"])
    await service.batch_grant(admin, [("skill", "fresh")], GrantSubject(kind="group", id=group.id), "deny")
    assert (await service.decision(carol, "skill", "fresh")).level == "none"
    assert (await service.decision(bob, "skill", "fresh")).usable
    await service.batch_grant(admin, [("skill", "solo")], GrantSubject(kind="user", id="u-carol"), "deny")
    assert (await service.decision(bob, "skill", "solo")).usable


async def test_e12_code_check_sees_scripts_in_subdirectories(access_env, monkeypatch):
    folder = write_skill(access_env.root, "plain")
    (folder / "docs").mkdir()
    assert resolve._directory_has_code(folder) is False
    (folder / "docs" / "run.py").write_text("print(1)\n", encoding="utf-8")
    assert resolve._directory_has_code(folder) is False  # same top-level mtime, within the TTL
    monkeypatch.setattr(resolve, "_CODE_CACHE_TTL", 0.0)
    assert resolve._directory_has_code(folder) is True
    monkeypatch.setattr(resolve, "_CODE_CACHE_TTL", 3600.0)
    (folder / "docs" / "run.py").unlink()
    resolve.invalidate()
    assert resolve._directory_has_code(folder) is False


# ---------------------------------------------------------------------------
# E13 scenes and pages
# ---------------------------------------------------------------------------


async def test_e13_scenes_and_pages_need_use(access_env, account, set_user, monkeypatch):
    from flocks.plugin_access.hub_policy import PluginAccessHubPolicy
    from flocks.plugin_access.users import principal_of

    admin = account("admin")
    policy = PluginAccessHubPolicy()
    await service.set_grants(admin, "component", "soc", [_grant("all", "view"), _grant("user", "use", "u-carol")])
    await service.set_grants(admin, "webui", "dash", [_grant("all", "view"), _grant("user", "use", "u-carol")])
    from .conftest import local_user

    assert "插件广场" in await policy.use_refusal("component", "soc", local_user("bob"))
    assert await policy.use_refusal("component", "soc", local_user("carol")) is None
    assert await policy.use_refusal("component", "soc", local_user("admin")) is None
    assert await policy.use_refusal("component", "soc", None) is None
    assert principal_of(local_user("bob")) is not None

    # The scene manager asks the registered policies before 立即使用 and before a session joins.
    from flocks.hub import access as hub_access
    from flocks.hub.scenes import service as scenes

    hub_access.register_policy(policy)
    try:
        with pytest.raises(scenes.SceneError) as refused:
            await scenes._require_user_may_use("soc", local_user("bob"))
        assert refused.value.status == 403
        await scenes._require_user_may_use("soc", local_user("carol"))
    finally:
        hub_access.unregister_policy(policy)

    pages_root = access_env.root / "plugins" / "contracts" / "webui"
    store = SimpleNamespace(page_dir=lambda page_id: pages_root / "dash" / "pages" / page_id)
    set_user("bob")
    assert (await policy.page_refusal("p1", store))[0] == 403
    pages = [SimpleNamespace(id="p1"), SimpleNamespace(id="p2")]
    open_store = SimpleNamespace(
        page_dir=lambda page_id: pages_root / ("dash" if page_id == "p1" else page_id),
    )
    assert await policy.hidden_pages(pages, open_store) == {"p1"}
    set_user("carol")
    assert await policy.page_refusal("p1", store) is None
    set_user("admin")
    assert await policy.page_refusal("p1", store) is None
    assert await policy.hidden_pages(pages, open_store) == set()

    # A scene's workspace (its pages and their API) is the scene: closed to who may only see it,
    # even while the workspace's own page package is open to everyone.
    from flocks.server.routes import webui

    async def ready(suite_id, workspace_id):
        return None

    from flocks.hub import catalog

    # Which suites ship each workspace (all of them, whoever asks); none is unreadable or left over.
    shipped = {"ws": ["soc"], "ws2": ["soc-deny"], "shared": ["soc", "soc-use"]}
    monkeypatch.setattr(webui, "scene_suite_workspace_owner_lists", lambda: shipped, raising=False)
    monkeypatch.setattr(catalog, "unreadable_suites", lambda: set())
    monkeypatch.setattr(catalog, "leftover_suite_workspaces", lambda: set())
    monkeypatch.setattr(scenes, "runtime_block", ready)
    await service.set_grants(admin, "component", "soc-deny", [_grant("all", "use"), _grant("user", "deny", "u-bob")])
    await service.set_grants(admin, "component", "soc-use", [_grant("all", "use")])
    hub_access.register_policy(policy)
    try:
        set_user("bob")
        closed = await webui._closed_scene_workspaces({"ws"}, {"ws": "soc"})
        assert closed["ws"][:2] == (403, "scene_not_open_to_user") and "插件广场" in closed["ws"][2]
        # A suite hidden from bob names no owner in his list: its workspace stays closed to him all the same.
        # A workspace two suites share opens from the one he may use, whichever the list names.
        closed = await webui._closed_scene_workspaces({"ws2", "shared"}, {"shared": "soc"})
        assert set(closed) == {"ws2"} and closed["ws2"][:2] == (403, "scene_not_open_to_user")
        set_user("carol")
        assert await webui._closed_scene_workspaces({"ws"}, {"ws": "soc"}) == {}
        assert await webui._closed_scene_workspaces({"ws2", "shared"}, {"ws2": "soc-deny", "shared": "soc"}) == {}
        set_user("admin")
        assert await webui._closed_scene_workspaces({"ws"}, {"ws": "soc"}) == {}
    finally:
        hub_access.unregister_policy(policy)


async def test_e14_suite_install_keeps_parts_that_were_there(access_env, account, set_user, monkeypatch):
    from flocks.hub import local
    from flocks.server.routes import hub as hub_routes

    from flocks.hub import installer

    manifest = SimpleNamespace(
        risk=SimpleNamespace(level="low"),
        components=[SimpleNamespace(type="skill", id="pre"), SimpleNamespace(type="skill", id="fresh"),
                    SimpleNamespace(type="workflow", id="deployed")],
    )
    monkeypatch.setattr(hub_routes, "load_manifest", lambda plugin_type, plugin_id: manifest)
    monkeypatch.setattr(local, "infer_local_install", lambda t, i: Path("/x") if (t, i) == ("skill", "pre") else None)
    monkeypatch.setattr(local, "load_installed_records", lambda: {})
    # The deployment provides this one: the installer skips it, there is no local copy.
    monkeypatch.setattr(installer, "_is_managed_ref", lambda t, i: (t, i) == ("workflow", "deployed"))

    present = hub_routes._parts_present("component", "suite")
    assert present == {("skill", "pre"), ("workflow", "deployed")}
    set_user("admin")
    await hub_routes._apply_install_access(
        "component", "suite", hub_routes.HubInstallRequest(access="none"), keep=present,
    )
    state = await AccessStore.state(fresh=True)
    assert state.rules["component:suite"].grants == [] and state.rules["skill:fresh"].grants == []
    assert "skill:pre" not in state.rules and "workflow:deployed" not in state.rules
    assert (await service.decision(account("bob"), "skill", "pre")).usable


async def test_e15_suite_parts_follow_later_changes_of_the_suite(access_env, account, set_user, monkeypatch):
    from flocks.hub import catalog, installer, local
    from flocks.server.routes import hub as hub_routes

    def part(plugin_type: str, plugin_id: str) -> SimpleNamespace:
        return SimpleNamespace(type=plugin_type, id=plugin_id)

    manifests = {
        "suite": SimpleNamespace(risk=SimpleNamespace(level="low"), components=[
            part("skill", "pre"), part("skill", "fresh"), part("skill", "custom"), part("webui", "ws"),
        ]),
        "open-suite": SimpleNamespace(risk=SimpleNamespace(level="low"), components=[part("workflow", "flow")]),
    }
    monkeypatch.setattr(hub_routes, "load_manifest", lambda plugin_type, plugin_id: manifests[plugin_id])
    monkeypatch.setattr(catalog, "load_manifest", lambda plugin_type, plugin_id: manifests[plugin_id])
    monkeypatch.setattr(local, "infer_local_install", lambda t, i: Path("/x") if (t, i) == ("skill", "pre") else None)
    monkeypatch.setattr(local, "load_installed_records", lambda: {})
    monkeypatch.setattr(installer, "_is_managed_ref", lambda t, i: False)
    admin, bob, carol = account("admin"), account("bob"), account("carol")

    async def level(who, plugin_type: str, plugin_id: str) -> str:
        verdict = await service.decision(who, plugin_type, plugin_id)
        return "use" if verdict.usable else "view" if verdict.visible else "none"

    set_user("admin")
    for suite, access in (("suite", "none"), ("open-suite", "all")):
        await hub_routes._apply_install_access(
            "component", suite, hub_routes.HubInstallRequest(access=access),
            keep=hub_routes._parts_present("component", suite),
        )
    await service.set_grants(admin, "skill", "custom", [_grant("all", "view")])

    # Installed closed, then opened in 谁能用: carol may use it, the others see it.
    assert (await service.set_grants(admin, "component", "suite", [_grant("all", "view"), _grant("user", "use", carol.id)])).status == "applied"
    assert [await level(carol, "skill", "fresh"), await level(carol, "webui", "ws"), await level(bob, "webui", "ws")] == ["use", "use", "view"]
    assert await level(carol, "skill", "custom") == "view"  # set on its own: keeps it
    assert "skill:pre" not in (await AccessStore.state(fresh=True)).rules  # there before the suite: everyone's still

    # bob's use request on the suite, approved: what the suite installed opens to him too.
    asked = await service.request_use(bob, "component", "suite", "试用")
    assert (await service.decide_request(admin, asked.id, True)).status == "approved"
    assert [await level(bob, "skill", "fresh"), await level(bob, "skill", "custom")] == ["use", "view"]

    # A batch on the suite: hiding it from carol's group hides its parts from her, not the one set on its own.
    group = await service.create_group(admin, "外包", members=[carol.id])
    await service.batch_grant(admin, [("component", "suite")], GrantSubject(kind="group", id=group.id), "deny")
    assert [await level(carol, "skill", "fresh"), await level(carol, "skill", "custom")] == ["none", "view"]

    # Installed open to everyone, narrowed later: its parts narrow with it (bob still sees them, by the
    # setting that shows members what is not open to them).
    assert await level(bob, "workflow", "flow") == "use"
    await service.set_grants(admin, "component", "open-suite", [_grant("user", "use", carol.id)])
    assert [await level(bob, "workflow", "flow"), await level(carol, "workflow", "flow")] == ["view", "use"]


async def test_e16_only_what_the_suite_installed_follows_it(access_env, account, set_user, monkeypatch):
    from flocks.hub import catalog, installer, local
    from flocks.server.routes import hub as hub_routes

    manifest = SimpleNamespace(risk=SimpleNamespace(level="low"), components=[
        SimpleNamespace(type="workflow", id="kept"), SimpleNamespace(type="skill", id="fresh"),
        SimpleNamespace(type="skill", id="solo"),
    ])
    monkeypatch.setattr(hub_routes, "load_manifest", lambda plugin_type, plugin_id: manifest)
    monkeypatch.setattr(catalog, "load_manifest", lambda plugin_type, plugin_id: manifest)
    monkeypatch.setattr(local, "infer_local_install", lambda t, i: Path("/x") if (t, i) == ("workflow", "kept") else None)
    monkeypatch.setattr(local, "load_installed_records", lambda: {})
    monkeypatch.setattr(installer, "_is_managed_ref", lambda t, i: False)
    admin, bob, carol = account("admin"), account("bob"), account("carol")

    async def levels(who) -> list[str]:
        out = []
        for plugin_type, plugin_id in (("skill", "fresh"), ("workflow", "kept"), ("skill", "solo")):
            verdict = await service.decision(who, plugin_type, plugin_id)
            out.append("use" if verdict.usable else "view" if verdict.visible else "none")
        return out

    # kept: an official workflow the admin narrowed before a suite reusing it was installed.
    await service.set_grants(admin, "workflow", "kept", [_grant("all", "view")])
    set_user("admin")
    await hub_routes._apply_install_access(
        "component", "suite", hub_routes.HubInstallRequest(access="none"),
        keep=hub_routes._parts_present("component", "suite"),
    )
    await service.set_grants(admin, "component", "suite", [_grant("all", "view")])
    # solo: installed with the suite, then set on its own (to what the suite has now).
    await service.set_grants(admin, "skill", "solo", [_grant("all", "view")])

    # 谁能用: kept and solo have the grants the suite had, yet only fresh follows it.
    await service.set_grants(admin, "component", "suite", [_grant("all", "view"), _grant("user", "use", carol.id)])
    assert await levels(carol) == ["use", "view", "view"]

    # An approved use request: the same.
    same = [_grant("all", "view"), _grant("user", "use", carol.id)]
    await service.set_grants(admin, "workflow", "kept", same)
    await service.set_grants(admin, "skill", "solo", same)
    asked = await service.request_use(bob, "component", "suite", "试用")
    assert (await service.decide_request(admin, asked.id, True)).status == "approved"
    assert await levels(bob) == ["use", "view", "view"]

    # A batch: the same.
    same = same + [_grant("user", "use", bob.id)]
    await service.set_grants(admin, "workflow", "kept", same)
    await service.set_grants(admin, "skill", "solo", same)
    group = await service.create_group(admin, "外包", members=[carol.id])
    await service.batch_grant(admin, [("component", "suite")], GrantSubject(kind="group", id=group.id), "deny")
    assert await levels(carol) == ["none", "use", "use"]


async def test_e17_uninstalling_a_suite_takes_the_rules_of_what_it_removed(access_env, account, set_user, monkeypatch):
    from flocks.hub import installer, local
    from flocks.server.routes import hub as hub_routes

    manifest = SimpleNamespace(risk=SimpleNamespace(level="low"), components=[
        SimpleNamespace(type="skill", id="fresh"), SimpleNamespace(type="skill", id="shared"),
        SimpleNamespace(type="agent", id="bob-agent"),
    ])
    on_disk: set[tuple[str, str]] = set()
    monkeypatch.setattr(hub_routes, "load_manifest", lambda plugin_type, plugin_id: manifest)
    monkeypatch.setattr(local, "infer_local_install", lambda t, i: Path("/x") if (t, i) in on_disk else None)
    monkeypatch.setattr(local, "load_installed_records", lambda: {})
    monkeypatch.setattr(installer, "_is_managed_ref", lambda t, i: False)

    async def uninstall(plugin_type, plugin_id):
        on_disk.discard(("skill", "fresh"))  # "shared" stays: another suite uses it
        return True

    async def run_plain(op, run):
        return await run()

    async def visible(plugin_type, plugin_id):
        return None

    class Operation:
        def __init__(self, *args):
            pass

        async def open(self, *args, **kwargs):
            return None

    monkeypatch.setattr(hub_routes, "uninstall_plugin", uninstall)
    monkeypatch.setattr(hub_routes, "_run_plain", run_plain)
    monkeypatch.setattr(hub_routes, "_SceneOperation", Operation)
    monkeypatch.setattr(hub_routes, "_assert_visible", visible)
    monkeypatch.setattr(hub_routes, "_guard_legacy_removed_plugin", lambda *args: None)
    monkeypatch.setattr(hub_routes, "_guard_guided_install", lambda *args: None)
    bob = account("bob")
    set_user("admin")

    # Installed open to everyone, uninstalled, installed again closed: what it installs again
    # starts from the new choice, not from the rule it had the first time.
    await hub_routes._apply_install_access("component", "suite", hub_routes.HubInstallRequest(access="all"), keep=set())
    on_disk.update({("skill", "fresh"), ("skill", "shared")})
    # One part was taken away on its own, and a colleague made their own agent under its name
    # since (kept in storage, not on disk): the suite's uninstall did not remove it.
    await service.forget_plugin("agent", "bob-agent")
    await service.claim(bob, "agent", "bob-agent")
    await hub_routes.hub_uninstall_plugin("component", "suite", admin=SimpleNamespace(id="u-admin"))
    state = await AccessStore.state(fresh=True)
    assert "skill:fresh" not in state.rules and "skill:shared" in state.rules
    assert state.rules["agent:bob-agent"].owner_id == "u-bob"
    await hub_routes._apply_install_access(
        "component", "suite", hub_routes.HubInstallRequest(access="none"),
        keep=hub_routes._parts_present("component", "suite"),
    )
    assert not (await service.decision(bob, "skill", "fresh")).usable
    assert not (await service.decision(bob, "component", "suite")).usable


async def test_e18_admins_and_a_colleagues_plugin_shared_with_nobody(access_env, account, set_user, monkeypatch):
    from flocks.plugin_access import guards
    from flocks.plugin_access.hub_policy import PluginAccessHubPolicy
    from flocks.tool import ToolContext

    from .conftest import local_user

    admin, bob = account("admin"), account("bob")
    folder = write_skill(access_env.root, "bob-skill")
    for plugin_type, plugin_id in (
        ("skill", "bob-skill"), ("agent", "bob-agent"), ("workflow", "bob-flow"),
        ("component", "bob-scene"), ("webui", "bob-page"), ("agent", "team-agent"),
    ):
        await service.claim(bob, plugin_type, plugin_id)
    await service.set_grants(bob, "agent", "team-agent", [_grant("user", "use", "u-carol")])
    await service.claim(admin, "workflow", "admin-parent")

    # A session's agent, every turn, and choosing it to chat.
    _sessions(monkeypatch, {"s-admin": admin})
    assert "不存在或没有开放给你" in await runtime.agent_refusal("bob-agent", "s-admin")
    assert await runtime.agent_refusal("team-agent", "s-admin") is None  # shared (not with the admin): runs
    set_user("admin")
    with pytest.raises(HTTPException) as hidden:
        await guards.require_runtime("agent", "bob-agent")
    assert hidden.value.status_code == 404
    await guards.require_runtime("agent", "team-agent")

    # Rex's calls naming it.
    for tool, args in (
        ("run_workflow", {"workflow": "bob-flow"}),
        ("delegate_task", {"subagent_type": "bob-agent"}),
        ("flocks_skills", {"subcommand": "remove", "skill_name": "bob-skill"}),
        ("flocks_skills", {"subcommand": "install-deps", "skill_name": "bob-skill"}),
        ("workflow_config_manage", {"workflow_id": "bob-flow", "action": "put"}),
    ):
        refused = await _before("admin", tool, args)
        assert refused and "不存在或没有开放给你" in refused, (tool, refused)
    assert await _before("admin", "delegate_task", {"subagent_type": "team-agent"}) is None
    assert await _before("admin", "flocks_skills", {"subcommand": "install", "source": "x"}) is None

    # Rex's skill status and local search leave it out; the rest (and registry results) stay.
    from unittest.mock import AsyncMock, MagicMock, patch

    from flocks.tool.skill import flocks_skills as skills_tool

    _sessions(monkeypatch, {"s-admin": admin, "s-bob": bob})
    printed = {
        "status": [{"name": "bob-skill", "eligible": True}, {"name": "web2cli", "eligible": True}],
        "find": [
            {"name": "bob-skill", "description": "Do the thing", "source": "installed (global)"},
            {"name": "web2cli", "description": "official", "source": "installed (bundled)"},
            {"name": "bob-skill", "description": "a registry's", "source": "clawhub"},
        ],
    }

    async def skills(session_id, subcommand):
        proc = MagicMock(returncode=0)
        proc.communicate = AsyncMock(return_value=(json.dumps(printed[subcommand]).encode(), b""))
        with (
            patch.object(skills_tool, "_flocks_executable", return_value="/usr/bin/flocks"),
            patch.object(skills_tool.asyncio, "create_subprocess_exec", return_value=proc) as spawn,
        ):
            result = await skills_tool.flocks_skills(
                ToolContext(session_id=session_id, message_id="m-sk"), subcommand=subcommand,
                query="thing" if subcommand == "find" else None,
            )
        assert result.success, result.error
        return spawn.call_args[0], result.output

    argv, output = await skills("s-admin", "status")
    assert argv[-1] == "--json" and [entry["name"] for entry in json.loads(output)] == ["web2cli"]
    argv, output = await skills("s-admin", "find")
    assert [(entry["name"], entry["source"]) for entry in json.loads(output)] == [
        ("web2cli", "installed (bundled)"), ("bob-skill", "clawhub"),
    ]
    argv, output = await skills("s-bob", "status")  # its owner hides nothing: the CLI's output as before
    assert "--json" not in argv and "bob-skill" in output

    # A sub-workflow of the admin's own workflow.
    tool_ctx = ToolContext(session_id="s-wf", message_id="m-wf",
                           extra={"plugin_access": {"user_id": "u-admin", "workflow_id": "admin-parent"}})
    assert "不存在或没有开放给你" in await hook.subworkflow_refusal(tool_ctx, "bob-flow")

    # A scene, a page and the page list.
    policy = PluginAccessHubPolicy()
    assert "不存在或没有开放给你" in await policy.use_refusal("component", "bob-scene", local_user("admin"))
    pages_root = access_env.root / "plugins" / "contracts" / "webui"
    store = SimpleNamespace(page_dir=lambda page_id: pages_root / page_id)
    assert (await policy.page_refusal("bob-page", store))[0] == 404
    assert await policy.hidden_pages([SimpleNamespace(id="bob-page"), SimpleNamespace(id="other")], store) == {"bob-page"}

    # Rex's file tools find nothing to change.
    target = str(folder / "SKILL.md")
    for tool, args in (
        ("write", {"filePath": target, "content": "---\nname: bob-skill\n---\n"}),
        ("edit", edit_args(target, ("Do the thing", "Do it"))),
        ("delete", {"path": str(folder)}),
    ):
        refused = await _before("admin", tool, args)
        assert refused and "没有找到可修改的插件" in refused, (tool, refused)


async def test_e19_admins_look_at_a_colleagues_plugin_waiting_for_approval_and_nothing_more(
    access_env, account, set_user, monkeypatch,
):
    """Its owner asked to share it: the admin sees it to decide, may not act on it, and is told why
    (not pointed to 申请使用, which it is not offered)."""
    from flocks.plugin_access import guards
    from flocks.plugin_access.hub_policy import PluginAccessHubPolicy

    from .conftest import local_user

    admin, bob = account("admin"), account("bob")
    write_skill(access_env.root, "bob-skill")
    for plugin_type, plugin_id in (("skill", "bob-skill"), ("agent", "bob-agent"), ("workflow", "bob-flow"), ("component", "bob-scene")):
        await service.claim(bob, plugin_type, plugin_id)
        asked = await service.set_grants(bob, plugin_type, plugin_id, [_grant("all", "use")])
        assert asked.status == "pending", plugin_type

    waiting = "所有者申请了共享，审批通过前只能查看"
    for tool, args in (
        ("flocks_skills", {"subcommand": "install-deps", "skill_name": "bob-skill"}),
        ("flocks_skills", {"subcommand": "remove", "skill_name": "bob-skill"}),
        ("run_workflow", {"workflow": "bob-flow"}),
    ):
        refused = await _before("admin", tool, args)
        assert refused and waiting in refused, (tool, refused)

    _sessions(monkeypatch, {"s-admin": admin})
    assert waiting in await runtime.agent_refusal("bob-agent", "s-admin")
    assert waiting in await PluginAccessHubPolicy().use_refusal("component", "bob-scene", local_user("admin"))
    set_user("admin")
    for call in (lambda: guards.require_runtime("workflow", "bob-flow"), lambda: guards.require("skill", "bob-skill", "manage")):
        with pytest.raises(HTTPException) as refused:
            await call()
        assert refused.value.status_code == 403 and waiting in refused.value.detail

    # Nor shared, previewed or handed on (told why, not "only admins and owners may").
    for change in (
        lambda: service.set_grants(admin, "skill", "bob-skill", [_grant("all", "use")]),
        lambda: service.preview(admin, "skill", "bob-skill", [_grant("all", "use")]),
        lambda: service.request_transfer(admin, "skill", "bob-skill", account("carol").id),
    ):
        with pytest.raises(service.AccessError) as refused:
            await change()
        assert refused.value.status == 403 and refused.value.message == waiting

    # Nor maintained in the scene manager: each of its maintainer's changes asks the policies first.
    from flocks.hub import access as hub_access
    from flocks.hub.scenes import service as scenes

    async def suite(suite_id, user):
        return SimpleNamespace(id=suite_id, installed=True, locked=False, availability="available", deletable=True)

    monkeypatch.setattr(scenes, "get_suite", suite)
    admin_user = local_user("admin")
    policy = PluginAccessHubPolicy()
    hub_access.register_policy(policy)
    try:
        for change in (
            lambda: scenes.set_enabled("bob-scene", False, admin_user),
            lambda: scenes.save_config("bob-scene", {}, admin_user),
            lambda: scenes.set_config_secret("bob-scene", "token", "x", admin_user),
            lambda: scenes.restore_config("bob-scene", 1, admin_user),
            lambda: scenes.validate("bob-scene", admin_user),
            lambda: scenes.delete_suite("bob-scene", admin_user),
            lambda: scenes._prepare_target("bob-scene", "2.0.0", admin_user),
        ):
            with pytest.raises(scenes.SceneError) as refused:
                await change()
            assert refused.value.status == 403 and waiting in refused.value.message
        assert await hub_access.manage_refusal("component", "bob-scene", local_user("bob")) is None  # its owner
    finally:
        hub_access.unregister_policy(policy)
