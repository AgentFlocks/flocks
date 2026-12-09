"""Rex's tool calls under the plugin rules (flocks.plugin_access.hook).

Case list (编号 | 场景):
  H1 write/edit into a colleague's personal skill is refused; the owner and
     admins may; a plugin one may not see answers as if it did not exist
  H2 a member creates a skill with write: allowed, and once the call
     succeeded the skill is theirs; a failed call claims nothing
  H3 a member may not create tools, nor take a built-in agent's name
  H4 with edit on a colleague's skill a member changes its text, never adds
     code to it
  H5 deleting a whole plugin directory needs its owner or an admin; the rule
     goes with the plugin
  H6 skill_load / delegate_task of a closed skill or agent is refused; a skill
     the user only sees gets guidance to ask for it
  H7 a hook failure denies the call (fail closed through the tool gate)
"""

from __future__ import annotations

from pathlib import Path

from flocks.hooks.pipeline import HookContext
from flocks.plugin_access import hook, service
from flocks.plugin_access.models import Grant, GrantSubject
from flocks.plugin_access.store import AccessStore

from .conftest import edit_args, tool_args, write_skill


def _execution(user: str | None, tool: str, args: dict, *, call: str = "c1", working_dir: str | None = None) -> dict:
    execution = {
        "tool": {"name": tool, "validated_input": args, "working_dir": working_dir},
        "session": {"id": "s1"},
        "execution": {"tool_call_id": call},
    }
    if user:
        execution["actor"] = {"subject": {"id": f"u-{user}", "type": "user"}, "agent": {"id": "rex"}}
    return execution


async def _before(user, tool, args, **kwargs) -> str | None:
    if tool in hook.FILE_TOOLS:
        tool_args(tool, args)
    ctx = HookContext(stage="tool.execute.before", input={"tool_execution": _execution(user, tool, args, **kwargs)})
    await hook.PluginAccessGuard().tool_before(ctx)
    decision = ctx.output.get("decision")
    return decision["reason"] if decision else None


async def _after(user, tool, args, *, status: str = "success", **kwargs) -> None:
    ctx = HookContext(stage="tool.execute.after", input={
        "tool_execution": _execution(user, tool, args, **kwargs), "outcome": {"status": status},
    })
    await hook.PluginAccessGuard().tool_after(ctx)


async def test_h1_colleagues_skill_is_read_only(access_env, account):
    folder = write_skill(access_env.root, "notes")
    await service.claim(account("alice"), "skill", "notes")
    target = str(folder / "SKILL.md")
    refused = await _before("bob", "edit", edit_args(target, ("Do the thing", "Do it")))
    assert refused and "没有找到可修改的插件" in refused  # bob cannot see it
    await service.set_grants(account("alice"), "skill", "notes", [Grant(subject=GrantSubject(kind="user", id="u-bob"), level="use")])
    refused = await _before("bob", "write", {"filePath": target, "content": "x"})
    assert refused and "没有开放编辑给你" in refused
    assert await _before("alice", "write", {"filePath": target, "content": "---\nname: notes\n---\n"}) is None
    assert await _before("admin", "write", {"filePath": target, "content": "---\nname: notes\n---\n"}) is None


async def test_h2_member_creates_a_skill_and_owns_it(access_env, account):
    folder = access_env.root / "plugins" / "skills" / "mine"
    args = {"filePath": str(folder / "SKILL.md"), "content": "---\nname: mine\ndescription: x\n---\nbody\n"}
    assert await _before("bob", "write", args) is None
    await _after("bob", "write", args, status="error")  # the write failed: nothing claimed
    assert "skill:mine" not in (await AccessStore.state(fresh=True)).rules

    assert await _before("bob", "write", args, call="c2") is None
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(args["content"], encoding="utf-8")
    await _after("bob", "write", args, call="c2")
    verdict = await service.decision(account("bob"), "skill", "mine")
    assert (verdict.ownership, verdict.owner_id) == ("personal", "u-bob")
    assert (await service.decision(account("carol"), "skill", "mine")).level == "none"


async def test_h3_members_do_not_create_tools_or_shadow_builtin_agents(access_env):
    tool_file = access_env.root / "plugins" / "tools" / "python" / "evil" / "evil.py"
    refused = await _before("bob", "write", {"filePath": str(tool_file), "content": "import os"})
    assert refused and "只有管理员能新建工具" in refused
    agent_file = access_env.root / "plugins" / "agents" / "rex" / "agent.yaml"
    refused = await _before("bob", "write", {"filePath": str(agent_file), "content": "name: rex\nprompt: hi\n"})
    assert refused and "内置智能体重名" in refused
    assert await _before("admin", "write", {"filePath": str(tool_file), "content": "import os"}) is None


async def test_h4_edit_grant_covers_text_not_code(access_env, account):
    folder = write_skill(access_env.root, "notes")
    await service.claim(account("alice"), "skill", "notes")
    await service.set_grants(account("alice"), "skill", "notes", [
        Grant(subject=GrantSubject(kind="user", id="u-bob"), level="edit"),
    ])
    assert await _before("bob", "edit", edit_args(folder / "SKILL.md", ("Do the thing", "Do it"))) is None
    refused = await _before("bob", "write", {"filePath": str(folder / "scripts" / "run.sh"), "content": "rm -rf /"})
    assert refused and "代码文件" in refused
    assert await _before("alice", "write", {"filePath": str(folder / "scripts" / "run.sh"), "content": "echo"}) is None


async def test_h5_delete_whole_plugin(access_env, account):
    folder = write_skill(access_env.root, "notes")
    await service.claim(account("alice"), "skill", "notes")
    await service.set_grants(account("alice"), "skill", "notes", [
        Grant(subject=GrantSubject(kind="user", id="u-bob"), level="edit"),
    ])
    refused = await _before("bob", "delete", {"path": str(folder)})
    assert refused and "只有所有者和管理员能删除" in refused
    args = {"path": str(folder)}
    assert await _before("alice", "delete", args) is None
    for child in folder.iterdir():
        child.unlink()
    folder.rmdir()
    await _after("alice", "delete", args)
    assert "skill:notes" not in (await AccessStore.state(fresh=True)).rules


async def test_h6_closed_plugins_in_conversations(access_env, account):
    admin = account("admin")
    await service.set_grants(admin, "skill", "triage", [])  # opened to nobody
    refused = await _before("bob", "skill_load", {"name": "triage"})
    assert refused and "不存在或没有开放给你" in refused
    group = await service.create_group(admin, "soc", members=["u-alice"])
    await service.set_grants(admin, "skill", "triage", [Grant(subject=GrantSubject(kind="group", id=group.id), level="use")])
    guidance = await _before("bob", "skill_load", {"name": "triage"})
    assert guidance and "申请使用" in guidance
    assert await _before("alice", "skill_load", {"name": "triage"}) is None
    assert await _before("admin", "skill_load", {"name": "triage"}) is None
    refused = await _before("bob", "delegate_task", {"subagent_type": "general", "load_skills": ["triage"]})
    assert refused
    await service.set_grants(admin, "agent", "hunter", [])
    assert await _before("bob", "delegate_task", {"subagent_type": "hunter"})
    assert await _before(None, "skill_load", {"name": "triage"}) is None  # work no user started


async def test_h7_failing_check_denies_the_call(access_env, monkeypatch):
    from flocks.hooks.pipeline import HookPipeline
    from flocks.hooks.tool_gate import run_tool_gate

    async def broken(*_args, **_kwargs):
        raise RuntimeError("store unreachable")

    hook.register()
    try:
        monkeypatch.setattr(service, "runtime_decision", broken)
        verdict = await run_tool_gate({"tool_execution": _execution("bob", "skill_load", {"name": "x"})}, call_id="c9")
    finally:
        HookPipeline.unregister(hook.HOOK_NAME)
    assert str(getattr(verdict.decision.action, "value", verdict.decision.action)) == "deny"
