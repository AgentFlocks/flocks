"""Scheduled tasks under the plugin rules (flocks.plugin_access.hook, flocks.task.executor).

A task's run is judged as the person it runs for -- the account signed in for
it -- or, with nobody recorded, as no one: a member with no grants
(hook.UNATTENDED), so the plugins with rules stay closed to it.

Case list (编号 | 场景):
  T1 a task's session made with nobody signed in is marked; a tool of a plugin
     with rules is refused there and in a session delegated from it, and left
     out of its turns, while one without rules is not; its agent is checked as
     no one's; someone signed in who goes on in that session by hand is not
     held to it
  T2 a task's session made for a signed-in member is hers: refused once her
     grant is taken back
  T3 a task's workflow is checked before it runs: no one may run one with
     rules, a member only while she has it; the executor does not start it
  T4 a task's workflow nodes run as no one with nobody recorded, not as the
     workflow's owner; other runs no user started still run as the owner
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from flocks.hooks.pipeline import HookContext
from flocks.plugin_access import hook, resolve, runtime, service
from flocks.plugin_access.models import Grant, GrantSubject
from flocks.session.session import Session
from flocks.session.tool_execution import build_session_tool_execution_payload
from flocks.task.executor import TaskExecutor
from flocks.task.models import SchedulerMode, TaskExecution, TaskScheduler, TaskTrigger


@pytest.fixture
def plugins(access_env, account, monkeypatch):
    """``edr_query`` is the tool of plugin ``edr``, which only admins may use; ``ti_lookup`` has no rule."""
    monkeypatch.setattr(
        resolve, "tool_plugins",
        lambda: {"edr_query": resolve.PluginRef("tool", "edr"), "ti_lookup": resolve.PluginRef("tool", "ti")},
    )

    async def close(plugin_type: str, plugin_id: str, *users: str) -> None:
        await service.set_grants(
            account("admin"), plugin_type, plugin_id,
            [Grant(subject=GrantSubject(kind="user", id=f"u-{name}"), level="use") for name in users],
        )

    return close


def _scheduler() -> TaskScheduler:
    return TaskScheduler(
        title="EDR 日报", mode=SchedulerMode.CRON, trigger=TaskTrigger(runImmediately=False, cron="0 9 * * *"),
    )


async def _task_session(access_env) -> str:
    scheduler = _scheduler()
    execution = TaskExecution(
        schedulerID=scheduler.id, title="EDR 日报", agentName="rex",
        workspaceDirectory=str(access_env.project / "runs"),
    )
    return await TaskExecutor._create_task_session(execution, scheduler)


async def _call(session_id: str, tool: str) -> str | None:
    """The plugin rules' answer to *tool* called in *session_id*, from the payload the runner builds."""
    payload = await build_session_tool_execution_payload(
        session_id=session_id, message_id="m1", agent="rex", tool_name=tool,
        tool_input={}, tool_schema={}, validated_input={},
    )
    ctx = HookContext(stage="tool.execute.before", input=payload, output={})
    await hook.PluginAccessGuard().tool_before(ctx)
    decision = ctx.output.get("decision")
    return decision["reason"] if decision else None


async def test_t1_a_run_nobody_is_recorded_for_gets_no_plugin_with_rules(access_env, plugins, set_user):
    await plugins("tool", "edr")
    session_id = await _task_session(access_env)
    session = await Session.get_by_id(session_id)
    assert session.metadata.get(hook.UNATTENDED_TASK_KEY) is True
    assert session.owner_user_id == "api-token-service"

    refused = await _call(session_id, "edr_query")
    assert refused and "没有记录设定人" in refused
    assert await _call(session_id, "ti_lookup") is None
    assert hook.is_unattended(await runtime.actor_for_session(session_id))

    # A delegated agent's session works for the same run.
    child = await Session.create(
        project_id=session.project_id, directory=session.directory, title="child", agent="rex",
        category="task", parent_id=session_id,
    )
    assert child.owner_user_id == "api-token-service"
    assert (await _call(child.id, "edr_query") or "").count("没有记录设定人") == 1

    # Its turns are not offered the closed tool.
    tools = [SimpleNamespace(name="edr_query"), SimpleNamespace(name="ti_lookup")]
    kept = await runtime.callable_tools_resolver(tools, {"session_id": session_id, "session_execution_profile": {
        "owner_user_id": "api-token-service",
    }})
    assert [info.name for info in kept] == ["ti_lookup"]

    await plugins("agent", "hunter")
    refusal = await runtime.agent_refusal("hunter", session_id)
    assert refusal and "没有记录设定人" in refusal
    assert await runtime.agent_refusal("rex", session_id) is None

    # An admin who opens the session and goes on in it is not the task's run.
    set_user("admin")
    assert await _call(session_id, "edr_query") is None


async def test_t2_a_run_for_a_signed_in_member_is_hers(access_env, plugins, set_user):
    await plugins("tool", "edr", "alice")
    set_user("alice")
    session_id = await _task_session(access_env)
    session = await Session.get_by_id(session_id)
    assert hook.UNATTENDED_TASK_KEY not in (session.metadata or {})
    assert session.owner_user_id == "u-alice"
    assert await _call(session_id, "edr_query") is None

    await plugins("tool", "edr")  # taken back
    refused = await _call(session_id, "edr_query")
    assert refused and "没有记录设定人" not in refused


async def test_t3_a_tasks_workflow_is_checked_before_it_runs(access_env, plugins, set_user, monkeypatch):
    await plugins("workflow", "triage", "alice")
    refused = await hook.task_workflow_refusal("triage")
    assert refused and "没有记录设定人" in refused
    assert await hook.task_workflow_refusal("open_wf") is None

    # The executor does not start it: not even its context is built.
    from flocks.workflow import fs_store, tool_context

    async def still_running(_execution_id):
        return True

    async def build(**_kwargs):
        raise AssertionError("the workflow's context was built")

    monkeypatch.setattr(TaskExecutor, "_still_running", staticmethod(still_running))
    monkeypatch.setattr(fs_store, "read_workflow_from_fs", lambda _id: {"workflowJson": {"start": "n", "nodes": []}})
    monkeypatch.setattr(tool_context, "build_workflow_tool_context", build)
    scheduler = _scheduler()
    execution = TaskExecution(schedulerID=scheduler.id, title="triage", executionMode="workflow", workflowID="triage")
    with pytest.raises(PermissionError, match="没有记录设定人"):
        await TaskExecutor._trigger_workflow(execution, scheduler)

    set_user("alice")
    assert await hook.task_workflow_refusal("triage") is None
    await plugins("workflow", "triage")  # taken back
    refused = await hook.task_workflow_refusal("triage")
    assert refused and "alice" in refused


async def test_t4_a_tasks_workflow_nodes_run_as_no_one_not_as_its_owner(access_env, account):
    from flocks.workflow.tool_context import build_workflow_tool_context

    await service.claim(account("alice"), "workflow", "alices_wf")
    task = await build_workflow_tool_context(workflow_id="alices_wf", action_name="task")
    with hook.scoped(task.extra["plugin_access"]):
        assert hook.is_unattended(await hook.actor_of({}))
        assert hook.is_unattended(await runtime.actor_for_context(task))

    trigger = await build_workflow_tool_context(workflow_id="alices_wf", action_name="trigger:schedule")
    with hook.scoped(trigger.extra["plugin_access"]):
        owner = await hook.actor_of({})
    assert owner is not None and owner.id == "u-alice"


async def test_t5_a_run_nobody_is_recorded_for_holds_no_account_s_grant(access_env, account):
    admin = account("admin")
    members = Grant(subject=GrantSubject(kind="role", id="member"), level="use")
    everyone = Grant(subject=GrantSubject(kind="all"), level="use")

    # Given to every member: a member may, a run nobody set up may not.
    await service.set_grants(admin, "workflow", "triage", [members])
    assert (await service.runtime_decision(account("bob"), "workflow", "triage")).usable
    assert not (await service.runtime_decision(hook.UNATTENDED, "workflow", "triage")).usable
    refused = await hook.task_workflow_refusal("triage")
    assert refused and "没有记录设定人" in refused

    # Given to everyone (全员): the run may too.
    await service.set_grants(admin, "workflow", "triage", [everyone])
    assert await hook.task_workflow_refusal("triage") is None

    # Hidden from members though open to everyone: hidden from the run as well.
    await service.set_grants(
        admin, "workflow", "triage", [everyone, Grant(subject=GrantSubject(kind="role", id="member"), level="deny")]
    )
    assert await hook.task_workflow_refusal("triage") is not None


async def test_t6_what_a_tasks_workflow_delegates_is_held_to_no_one_too(access_env, plugins, set_user):
    from flocks.workflow.tool_context import build_workflow_tool_context

    await plugins("tool", "edr")
    task = await build_workflow_tool_context(workflow_id="open_wf", action_name="task")
    parent = await Session.get_by_id(task.session_id)
    assert parent.metadata.get(hook.UNATTENDED_TASK_KEY) is True
    child = await Session.create(
        project_id=parent.project_id, directory=parent.directory, title="delegated", agent="rex",
        category="task", parent_id=parent.id,
    )
    assert hook.is_unattended(await runtime.actor_for_session(child.id))
    assert "没有记录设定人" in (await _call(child.id, "edr_query") or "")

    # A trigger's run (nobody signed in, not a task's) and a person's task run are not marked.
    trigger = await build_workflow_tool_context(workflow_id="open_wf", action_name="trigger:schedule")
    assert hook.UNATTENDED_TASK_KEY not in ((await Session.get_by_id(trigger.session_id)).metadata or {})
    set_user("alice")
    mine = await build_workflow_tool_context(workflow_id="open_wf", action_name="task")
    assert hook.UNATTENDED_TASK_KEY not in ((await Session.get_by_id(mine.session_id)).metadata or {})


async def test_t7_a_held_run_resumed_in_a_session_made_before_the_mark_is_held_to_no_one(access_env, plugins, set_user):
    await plugins("tool", "edr")
    directory = str(access_env.project / "runs")

    async def held_run() -> TaskExecution:
        # A session as task runs made them before they were marked.
        session = await Session.create(
            project_id="default", directory=directory, title="EDR 日报", agent="rex", category="task",
        )
        return TaskExecution(
            schedulerID="sch_old", title="EDR 日报", agentName="rex", workspaceDirectory=directory,
            sessionID=session.id,
        )

    old = await held_run()
    assert await _call(old.session_id, "edr_query") is None  # the service account's, as before
    await TaskExecutor._resume_task_session(old)
    assert (await Session.get_by_id(old.session_id)).metadata.get(hook.UNATTENDED_TASK_KEY) is True
    assert "没有记录设定人" in (await _call(old.session_id, "edr_query") or "")

    set_user("alice")  # a person's run: theirs, not marked
    theirs = await held_run()
    await TaskExecutor._resume_task_session(theirs)
    assert hook.UNATTENDED_TASK_KEY not in ((await Session.get_by_id(theirs.session_id)).metadata or {})
