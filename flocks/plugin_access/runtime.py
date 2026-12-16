"""Plugin rules in conversations: what Rex is told about and which tools it gets.

* The agent prompts that list skills, delegation agents and workflows (Rex's)
  are built again for a user who may not use some of them, without those
  (cached per user's set of closed plugins);
* the tools a tool or device plugin provides are left out of a turn's tools
  for a user who may not use the plugin (S3: but not out of an official agent's
  own sessions when the agent declares them);
* ``run_workflow``'s description lists only the workflows the user may run;
* lists of "available" skills in error messages leave out the closed ones.

The checks that stop a call are in :mod:`flocks.plugin_access.hook`; what
is here keeps the model from being told about what it may not use.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from flocks.plugin_access import resolve, service
from flocks.plugin_access.users import Principal, enabled
from flocks.utils.log import Log

log = Log.create(service="plugin_access.runtime")


# ---------------------------------------------------------------------------
# Who a session runs for
# ---------------------------------------------------------------------------


async def actor_for_profile(
    profile: Optional[Mapping[str, Any]], session_id: Optional[str] = None
) -> Optional[Principal]:
    """The user the session with *profile* runs for; *session_id* tells a scheduled
    task's run nobody is recorded for (flocks.plugin_access.hook.UNATTENDED)."""
    from flocks.plugin_access.hook import principal_in_session
    from flocks.session.caller import resolve_actor_subject

    subject_id, subject_type = resolve_actor_subject(dict(profile or {}))
    return await principal_in_session(subject_id, subject_type, session_id)


async def actor_for_session(session_id: Optional[str]) -> Optional[Principal]:
    if not session_id:
        return None
    from flocks.session.execution_profile import get_session_execution_profile

    try:
        profile = await get_session_execution_profile(session_id)
    except Exception:
        profile = None
    return await actor_for_profile(profile if isinstance(profile, Mapping) else None, session_id)


async def actor_for_context(ctx: Any) -> Optional[Principal]:
    """The user a tool call runs for (as the hook sees it)."""
    from flocks.plugin_access.hook import UNATTENDED, current_scope, principal_for_subject

    scope = current_scope()
    if scope and scope.get("user_id"):
        return await principal_for_subject(str(scope["user_id"]))
    if scope and scope.get("unattended"):
        return UNATTENDED
    extra = getattr(ctx, "extra", None) or {}
    override = extra.get("actor_subject") if isinstance(extra, Mapping) else None
    if isinstance(override, Mapping) and str(override.get("id") or "").strip():
        return await principal_for_subject(str(override["id"]).strip(), str(override.get("type") or ""))
    profile = extra.get("session_execution_profile") if isinstance(extra, Mapping) else None
    if isinstance(profile, Mapping) and profile:
        return await actor_for_profile(profile, getattr(ctx, "session_id", None))
    return await actor_for_session(getattr(ctx, "session_id", None))


async def closed_for(principal: Optional[Principal]) -> set[tuple[str, str]]:
    if principal is None or not enabled():
        return set()
    return await service.unusable(principal)


async def agent_refusal(agent_name: Optional[str], session_id: Optional[str]) -> Optional[str]:
    """Why the session's user may not run *agent_name* (checked on every turn); None when they may.

    A session started with an agent its user may use keeps that agent only
    while they still may: a revoked grant stops the next turn.
    """
    if not enabled() or not agent_name:
        return None
    principal = await actor_for_session(session_id)
    if principal is None:
        return None
    # The session's agent was picked by name: admins keep the ones they manage.
    verdict = await service.runtime_decision(principal, "agent", agent_name)
    if verdict.usable:
        return None
    from flocks.plugin_access.hook import is_unattended

    if is_unattended(principal):
        return (
            f"这个定时任务没有记录设定人，不能用设了使用授权的智能体「{agent_name}」。"
            "由有权限的人改动任务内容并保存后，任务就按这个人的权限运行。"
        )
    if verdict.reason == "review":
        return f"智能体「{agent_name}」的{service.UNDER_REVIEW}，到审批清单里通过后就能继续对话。"
    if verdict.visible:
        return f"智能体「{agent_name}」没有开放给你使用，可以在插件广场申请使用，管理员同意后就能继续对话。"
    return f"智能体「{agent_name}」不存在或没有开放给你。"


async def agent_skill_names(agent: Any, session_id: Optional[str]) -> list[str]:
    """The skills an agent's configuration loads into the session's prompt: the ones
    the session's user may use, as when a skill is loaded with skill_load.

    S3 does not reach these: what an official agent brings along is the tools it
    declares, while a skill is content its user is shown.
    """
    # Trimmed as the prompt trims them before it reads the skill (flocks.session.prompt).
    names = [str(name).strip() for name in (getattr(agent, "skills", None) or ()) if str(name).strip()]
    if not names or not enabled():
        return names
    closed = await closed_for(await actor_for_session(session_id))
    return [name for name in names if ("skill", name) not in closed]


async def usable_names(ctx: Any, plugin_type: str, names: Iterable[str]) -> list[str]:
    """*names* without the plugins the call's user may not use (for "available" lists)."""
    names = list(names)
    if not enabled():
        return names
    closed = await closed_for(await actor_for_context(ctx))
    return [name for name in names if (plugin_type, name) not in closed]


async def hidden_tool_names(ctx: Any) -> set[str]:
    """Tools whose tool or device plugin the call's user may not see (tool results leave them out)."""
    if not enabled():
        return set()
    hidden = await service.hidden(await actor_for_context(ctx))
    if not hidden:
        return set()
    return {name for name, ref in resolve.tool_plugins().items() if (ref.type, ref.id) in hidden}


# ---------------------------------------------------------------------------
# Agent prompts
# ---------------------------------------------------------------------------

_prompt_inputs: Optional[dict[str, Any]] = None
_prompt_cache: dict[tuple, str] = {}
_PROMPT_CACHE_MAX = 64


def remember_prompt_inputs(agents: list, tools: list, skills: list, workflows: list) -> None:
    """What the agent registry built the dynamic prompts from (called on every reload)."""
    global _prompt_inputs
    _prompt_inputs = {"agents": list(agents), "tools": tools, "skills": list(skills), "workflows": list(workflows)}
    _prompt_cache.clear()


def workflow_id_of(path: str) -> str:
    from flocks.content.managed import parse_managed_location

    managed = parse_managed_location(path or "")
    if managed is not None:
        return managed[1]
    candidate = Path(path or "")
    if candidate.name == "workflow.json" or candidate.suffix in {".json", ".md"}:
        return candidate.parent.name
    return candidate.name


async def agent_prompt(agent: Any, session_id: Optional[str]) -> Optional[str]:
    """The agent's prompt for the user the session runs for."""
    prompt = getattr(agent, "prompt", None)
    if not enabled() or not getattr(agent, "prompt_builder", None) or _prompt_inputs is None:
        return prompt
    try:
        closed = await closed_for(await actor_for_session(session_id))
        if not closed:
            return prompt
        inputs = _prompt_inputs
        agents = [a for a in inputs["agents"] if ("agent", a.name) not in closed]
        skills = [s for s in inputs["skills"] if ("skill", s.name) not in closed]
        workflows = [w for w in inputs["workflows"] if ("workflow", workflow_id_of(w.path)) not in closed]
        if (len(agents), len(skills), len(workflows)) == (
            len(inputs["agents"]), len(inputs["skills"]), len(inputs["workflows"])
        ):
            return prompt
        key = (
            agent.name, id(inputs), prompt,
            frozenset(a.name for a in agents), frozenset(s.name for s in skills),
            frozenset(w.path for w in workflows),
        )
        cached = _prompt_cache.get(key)
        if cached is not None:
            return cached
        from flocks.agent.agent_factory import inject_dynamic_prompts

        copy = agent.model_copy(deep=False)
        inject_dynamic_prompts({agent.name: copy}, agents, inputs["tools"], skills, workflows)
        built = copy.prompt or prompt
        if len(_prompt_cache) >= _PROMPT_CACHE_MAX:
            _prompt_cache.clear()
        _prompt_cache[key] = built
        return built
    except Exception as exc:
        # Leaving out what the user may not use is a courtesy to the model; the
        # tool gate still refuses the calls.  Never break a turn over it.
        log.warning("plugin_access.prompt_filter_failed", {"agent": getattr(agent, "name", None), "error": str(exc)})
        return prompt


# ---------------------------------------------------------------------------
# A turn's tools
# ---------------------------------------------------------------------------

_WORKFLOW_BLOCK = re.compile(r"\n  <workflow>\n.*?\n  </workflow>", re.S)
_PATH = re.compile(r"<path>(.*?)</path>", re.S)


def _without_closed_workflows(description: str, closed: set[tuple[str, str]]) -> str:
    def keep(match: re.Match) -> str:
        path = _PATH.search(match.group(0))
        if path and ("workflow", workflow_id_of(path.group(1).strip())) in closed:
            return ""
        return match.group(0)

    return _WORKFLOW_BLOCK.sub(keep, description)


async def _agent_declared_tools(agent_name: Optional[str]) -> set[str]:
    """Tools an official plugin agent declares (S3); empty otherwise."""
    if not agent_name or agent_name not in resolve.agent_index():
        return set()
    info = await resolve.describe("agent", agent_name)
    verdict = await service.decision(None, "agent", agent_name, info=info)
    if verdict.ownership == "personal":
        return set()
    return {tool for tool in info.declared_tools if tool and "*" not in tool}


async def callable_tools_resolver(tool_infos: list, context: Mapping[str, Any]) -> list:
    """Registered with flocks.session.callable_schema: a turn's tools for the session's user."""
    if not enabled():
        return tool_infos
    profile = context.get("session_execution_profile")
    principal = await actor_for_profile(
        profile if isinstance(profile, Mapping) else None, context.get("session_id") or None
    )
    if principal is None:
        return tool_infos
    closed = await service.unusable(principal)
    if not closed:
        return tool_infos
    plugins = resolve.tool_plugins()
    declared = await _agent_declared_tools(context.get("agent"))
    has_closed_workflow = any(kind == "workflow" for kind, _id in closed)
    kept = []
    for info in tool_infos:
        ref = plugins.get(getattr(info, "name", ""))
        if ref is not None and (ref.type, ref.id) in closed and info.name not in declared:
            continue
        if info.name == "run_workflow" and has_closed_workflow and getattr(info, "description", None):
            info = info.model_copy(update={"description": _without_closed_workflows(info.description, closed)})
        kept.append(info)
    return kept


def register() -> None:
    from flocks.session.callable_schema import register_callable_tool_resolver

    register_callable_tool_resolver("plugin_access", callable_tools_resolver)
