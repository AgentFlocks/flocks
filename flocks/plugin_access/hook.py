"""Plugin rules at the moment a tool runs (``tool.execute.before``).

Every tool call -- Rex's, a sub-agent's, a workflow node's, one made through
the HTTP tool route -- passes the tool gate with the user it runs for.  This
hook answers there:

* ``write`` / ``edit`` / ``apply_patch`` / ``copy`` / ``move`` / ``delete`` /
  ``mkdir`` on a plugin's files: may this user change that plugin?  A file
  in a plugin that does not exist yet creates one: members may create
  skills, agents and workflows (theirs from then on), not tools, devices,
  pages or scene suites (code that runs in the server);
* calling a tool that a tool or device plugin provides, loading a skill,
  delegating to a plugin agent, running a workflow: may this user use it?

What is decided here is decided for the user the session runs for (its
owner), or the user a workflow run was started by.  Admins and work no user
started pass.  Two exceptions follow requirement S3 (连带调用): the tools an
official workflow calls run for whoever may run the workflow, and so do
the tools an official agent declares, in that
agent's own sessions.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from flocks.hooks.pipeline import HookBase, HookContext
from flocks.plugin_access import resolve, service
from flocks.plugin_access.models import EDITABLE_BY_OTHERS, plugin_key
from flocks.plugin_access.store import AccessStore
from flocks.plugin_access.users import UNATTENDED_ID, Principal, enabled, get_user, list_users
from flocks.utils.log import Log

log = Log.create(service="plugin_access.hook")

HOOK_NAME = "plugin_access.guard"

FILE_TOOLS = {"write", "edit", "apply_patch", "copy", "move", "delete", "mkdir"}
_MEMBER_CREATABLE = {"skill", "agent", "workflow"}
_TYPE_NAMES = {
    "skill": "技能", "agent": "智能体", "workflow": "工作流", "tool": "工具",
    "device": "设备", "webui": "页面", "component": "场景套件",
}

#: Set around a workflow's tool calls (flocks.workflow.tools_adapter): the
#: workflow and the user its run was started by.
_scope: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "plugin_access_scope", default=None
)


@contextmanager
def scoped(scope: Optional[Mapping[str, Any]]) -> Iterator[None]:
    if not isinstance(scope, Mapping):
        yield
        return
    token = _scope.set(dict(scope))
    try:
        yield
    finally:
        _scope.reset(token)


def current_scope() -> Optional[dict[str, Any]]:
    return _scope.get()


# ---------------------------------------------------------------------------
# Who
# ---------------------------------------------------------------------------


async def principal_for_subject(subject_id: Optional[str], subject_type: Optional[str] = None) -> Optional[Principal]:
    """The account a tool call runs for; None for work no user started."""
    if not subject_id:
        return None
    if (subject_type or "").lower() == "service":
        return Principal(id=subject_id, name=subject_id, role="admin")
    user = await get_user(subject_id)
    if user is not None:
        return user
    for candidate in (await list_users()).values():
        if candidate.name == subject_id:
            return candidate
    # An account that is gone: no more than a member with no grants.
    return Principal(id=subject_id, name=subject_id, role="member", active=False)


#: Whom a scheduled task's run is for when no person is recorded for it (a task
#: set up before the runtime kept that record, or from the command line, an API
#: call or a plugin's own definition): no one -- no account, so no account's
#: grants (engine.match): a plugin without a rule, or opened to 全员, stays open
#: to it, the rest are closed, and an official agent or workflow still brings
#: its own tools along (S3).
UNATTENDED = Principal(id=UNATTENDED_ID, name="没有设定人的定时任务", role="member")

#: Session metadata marking the session of such a run (flocks.task.executor).
UNATTENDED_TASK_KEY = "unattendedTask"


def is_unattended(principal: Optional[Principal]) -> bool:
    return principal is not None and principal.id == UNATTENDED.id


def unattended_task_metadata() -> dict[str, Any]:
    """Metadata for the session of a scheduled task's run, made while the run is set up.

    The task runtime runs a task as the person recorded for it: their account
    is signed in for the run, and the session is theirs. A run with nobody
    recorded has no account signed in, and its session is marked so: the
    sessions started from it (a delegated agent) are held to UNATTENDED too.
    """
    from flocks.auth.context import get_current_auth_user

    return {} if get_current_auth_user() is not None else {UNATTENDED_TASK_KEY: True}


async def mark_unattended_session(session_id: Optional[str]) -> None:
    """Mark *session_id* for a run nobody is recorded for that goes on in it: a
    held run resumed in its own session, made before sessions were marked."""
    if not session_id or not unattended_task_metadata():
        return
    from flocks.session.session import Session

    info = await Session.get_by_id_unfiltered(session_id)
    if info is None or (getattr(info, "metadata", None) or {}).get(UNATTENDED_TASK_KEY):
        return
    await Session.mutate_metadata(info.project_id, session_id, lambda metadata: {**metadata, UNATTENDED_TASK_KEY: True})


async def unattended_session(session_id: Optional[str]) -> bool:
    """*session_id* works for a scheduled task's run nobody is recorded for.

    It is, or was started from, a session marked by unattended_task_metadata,
    and no account is signed in: someone who opens that session later and
    goes on in it by hand is not the task's run.
    """
    from flocks.auth.context import get_current_auth_user

    if not session_id or get_current_auth_user() is not None:
        return False
    from flocks.session.session import Session

    seen: set[str] = set()
    current: Optional[str] = str(session_id)
    while current and current not in seen and len(seen) < 32:
        seen.add(current)
        info = await Session.get_by_id_unfiltered(current)
        if info is None:
            return False
        if (getattr(info, "metadata", None) or {}).get(UNATTENDED_TASK_KEY):
            return True
        current = getattr(info, "parent_id", None)
    return False


async def principal_in_session(
    subject_id: Optional[str], subject_type: Optional[str], session_id: Optional[str]
) -> Optional[Principal]:
    """The account a session's call runs for: its subject (the owner), unless the
    session works for a task's run nobody is recorded for -- the service account's."""
    if (not subject_id or (subject_type or "").lower() == "service") and await unattended_session(session_id):
        return UNATTENDED
    return await principal_for_subject(subject_id, subject_type)


async def actor_of(execution: Mapping[str, Any]) -> Optional[Principal]:
    scope = current_scope()
    if scope and scope.get("user_id"):
        return await principal_for_subject(str(scope["user_id"]))
    if scope and scope.get("unattended"):
        # A scheduled task's workflow nobody is recorded for (flocks.workflow.tool_context).
        return UNATTENDED
    if scope and scope.get("workflow_id") and scope.get("background"):
        # A run no user started (a trigger, a schedule): a personal workflow runs as its owner.
        state = await AccessStore.state()
        rule = state.rules.get(plugin_key("workflow", str(scope["workflow_id"])))
        if rule is not None and rule.owner_id:
            owner = await get_user(rule.owner_id)
            if owner is not None and owner.active:
                return owner
    actor = execution.get("actor") if isinstance(execution, Mapping) else None
    subject = actor.get("subject") if isinstance(actor, Mapping) else None
    session = execution.get("session") if isinstance(execution, Mapping) else None
    if not isinstance(subject, Mapping):
        subject = {}
    return await principal_in_session(
        subject.get("id"), subject.get("type"), session.get("id") if isinstance(session, Mapping) else None
    )


# ---------------------------------------------------------------------------
# What a call touches
# ---------------------------------------------------------------------------


_IDENTITY_FILES = {"SKILL.md", "agent.yaml", "agent.yml"}
_LANDING_LIMIT = 500


def _file_targets(
    tool_name: str, args: Mapping[str, Any], working_dir: Optional[str] = None
) -> list[tuple[str, Optional[str], str]]:
    """(path, content written there when known, what happens) of a file tool call."""
    out: list[tuple[str, Optional[str], str]] = []

    def add(value: Any, content: Optional[str], action: str) -> None:
        if isinstance(value, str) and value.strip():
            out.append((value.strip(), content, action))

    if tool_name == "write":
        content = args.get("content")
        add(args.get("filePath"), content if isinstance(content, str) else None, "write")
    elif tool_name == "edit":
        add(args.get("filePath"), _edited(args, working_dir), "write")
    elif tool_name == "apply_patch":
        text = args.get("patchText")
        if isinstance(text, str):
            from flocks.tool.file.apply_patch import parse_patch

            try:
                hunks = parse_patch(text)
            except Exception:
                hunks = []
            for hunk in hunks:
                if hunk.type == "add":
                    body = "\n".join(line[1:] if line.startswith("+") else line for line in hunk.contents.splitlines())
                    add(hunk.path, body, "write")
                elif hunk.type == "delete":
                    add(hunk.path, None, "delete")
                else:
                    add(hunk.path, _patched(hunk.path, hunk.chunks, hunk.path, working_dir), "move" if hunk.move_path else "write")
                    if hunk.move_path:
                        add(hunk.move_path, _patched(hunk.path, hunk.chunks, hunk.move_path, working_dir), "write")
    elif tool_name in {"copy", "move"}:
        if tool_name == "move":
            add(args.get("sourcePath"), None, "move")
        landings = _landings(tool_name, args.get("sourcePath"), args.get("targetPath"), working_dir)
        for landing, origin in landings or [(args.get("targetPath"), None)]:
            add(landing, _incoming(landing, origin), "write")
    elif tool_name == "delete":
        add(args.get("path"), None, "delete")
    elif tool_name == "mkdir":
        add(args.get("path"), None, "write")
    return out


def _read_identity_file(raw: Any, working_dir: Optional[str]) -> Optional[str]:
    if not isinstance(raw, str) or Path(raw).name not in _IDENTITY_FILES:
        return None
    try:
        return _absolute(raw, working_dir).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _edited(args: Mapping[str, Any], working_dir: Optional[str]) -> Optional[str]:
    """What an edit leaves in a plugin's identity file, matched the way the edit tool matches.

    None: not an identity file, or edits the tool would refuse (it then writes nothing).
    """
    raw = args.get("filePath")
    text = _read_identity_file(raw, working_dir)
    if text is None:
        return None
    from flocks.tool.file.edit import (
        _apply_edits_to_normalized_content,
        _prepare_edits,
        normalize_line_endings,
        strip_bom,
    )

    prepared, error = _prepare_edits(str(raw), args.get("edits"))
    if error or not prepared:
        return None
    _bom, body = strip_bom(text)
    try:
        return _apply_edits_to_normalized_content(normalize_line_endings(body), prepared, str(raw))[1]
    except ValueError:
        return None


def _patched(source_raw: Any, chunks: Any, dest_raw: Any, working_dir: Optional[str]) -> Optional[str]:
    """What a patch's update of *source_raw* leaves at *dest_raw*, when that is an identity file (None: not one, or unknown)."""
    if not isinstance(dest_raw, str) or Path(dest_raw).name not in _IDENTITY_FILES:
        return None
    try:
        text = _absolute(source_raw, working_dir).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, TypeError):
        return None
    from flocks.tool.file.apply_patch import apply_chunks

    try:
        return apply_chunks(text, chunks)
    except Exception:
        return None


def _incoming(landing: Any, origin: Optional[str]) -> Optional[str]:
    """What a copy or move puts in an identity file: the file it comes from (None: not one, or unreadable)."""
    if origin is None or not isinstance(landing, str) or Path(landing).name not in _IDENTITY_FILES:
        return None
    try:
        return Path(origin).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _landings(tool_name: str, source_raw: Any, target_raw: Any, working_dir: Optional[str]) -> list[tuple[str, Optional[str]]]:
    """Where a copy or move puts things (as the tools do), then the scripts and identity files it brings,
    each with the file it comes from (None for where a whole tree lands).

    A file, or a moved tree, lands inside an existing target directory; a
    copied tree is merged into the target.  A tree is walked wherever it
    lands: each file is then placed by the same lookup as any other path
    (skills load from more places than the plugins directories).
    """
    if not all(isinstance(raw, str) and raw.strip() for raw in (source_raw, target_raw)):
        return []
    from flocks.tool.path_utils import landing_location

    source = str(_absolute(source_raw, working_dir))
    target = str(_absolute(target_raw, working_dir))
    tree = os.path.isdir(source)
    base = target if (tree and tool_name == "copy") else landing_location(source, target, target)[0]
    out: list[tuple[str, Optional[str]]] = [(base, None if tree else source)]
    if tree:
        for root, dirs, files in os.walk(source):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", "node_modules"}]
            for name in files:
                origin = Path(root, name)
                landed = Path(base) / origin.relative_to(source)
                if name in _IDENTITY_FILES or resolve.is_code_file(landed):
                    out.append((str(landed), str(origin)))
                    if len(out) > _LANDING_LIMIT:
                        return out
    return out


def _identity_name(plugin_type: str, target: Path, content: Optional[str]) -> Optional[str]:
    """The plugin id *content* gives when written to *target* (None: not an identity file, or no name)."""
    if content is None:
        return None
    if plugin_type == "skill" and target.name == "SKILL.md":
        return resolve.frontmatter_name(content)
    if plugin_type == "agent" and target.name in {"agent.yaml", "agent.yml"}:
        try:
            import yaml

            data = yaml.safe_load(content) or {}
        except Exception:
            return None
        name = data.get("name") if isinstance(data, dict) else None
        return str(name).strip() or None if name else None
    return None


def _absolute(raw: str, working_dir: Optional[str]) -> Path:
    expanded = Path(raw).expanduser()
    if not expanded.is_absolute():
        expanded = Path(working_dir or os.getcwd()) / expanded
    return Path(os.path.normpath(str(expanded))).resolve(strict=False)


def _plugin_container(target: Path) -> Optional[Path]:
    """The plugins root a path lies in when it names no single plugin (a type directory, the root, an ancestor)."""
    for root, _shipped in resolve.plugin_roots():
        if target == root or root.is_relative_to(target):
            return root
        if target.is_relative_to(root):
            return root
    return None


async def _known(plugin_type: str, plugin_id: str, found: resolve.PathPlugin) -> bool:
    """Whether the plugin exists already (a write there changes it rather than creates it)."""
    state = await AccessStore.state()
    if plugin_key(plugin_type, plugin_id) in state.rules:
        return True
    if plugin_type == "skill":
        return plugin_id in await resolve.skill_index()
    if plugin_type == "agent":
        return plugin_id in resolve.agent_index() or plugin_id in await resolve.storage_agent_names()
    if plugin_type == "workflow":
        return _workflow_present(found.directory)
    return found.directory.exists()


def _builtin_agent_names() -> set[str]:
    try:
        from flocks.agent.agent_factory import _BUILTIN_AGENTS_DIR, agent_definitions

        return {
            name for name, path in agent_definitions()
            if Path(path).resolve(strict=False).is_relative_to(Path(_BUILTIN_AGENTS_DIR).resolve(strict=False))
        }
    except Exception:
        return set()


def _label(plugin_type: str, name: str) -> str:
    return f"{_TYPE_NAMES.get(plugin_type, '插件')}「{name}」"


async def _check_file_call(
    principal: Principal, tool_name: str, args: Mapping[str, Any], working_dir: Optional[str]
) -> tuple[Optional[str], list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """(refusal, plugins created, plugins a delete or move may remove) for a file tool call.

    A plugin's name is what its rule and every reference to it go by: file
    tools do not change it (a new name in its SKILL.md or agent.yaml, its
    directory moved among the plugins), whoever asks.  Skills are renamed on
    their page, which checks the new name and moves the rule.
    """
    created: list[tuple[str, str, str]] = []
    removed: list[tuple[str, str, str]] = []
    # Reading what a call writes, and walking a tree it copies, stays off the event loop.
    for raw, content, action in await asyncio.to_thread(_file_targets, tool_name, args, working_dir):
        target = _absolute(raw, working_dir)
        resolved = await resolve.resolve_path(target, content=content)
        if resolved is None:
            container = _plugin_container(target)
            if container is not None and not principal.is_admin:
                if target.is_relative_to(container) and target != container and action == "write":
                    # A file of no plugin inside the plugins directory (loaded at start-up, maybe).
                    return "插件目录里的这个位置只有管理员能改", created, removed
                if action in {"delete", "move"}:
                    return "只有管理员能删除或移动整个插件目录", created, removed
            continue
        ref, found = resolved
        whole = target == found.directory
        if not await _known(ref.type, ref.id, found):
            if action != "write":
                continue  # nothing there to remove
            if not principal.is_admin:
                if ref.type not in _MEMBER_CREATABLE:
                    return f"只有管理员能新建{_TYPE_NAMES.get(ref.type, '插件')}（它运行的是服务器上的代码）", created, removed
                if ref.type == "agent" and ref.id in _builtin_agent_names():
                    return f"智能体名称「{ref.id}」和内置智能体重名，换一个名字", created, removed
            created.append((ref.type, ref.id, str(found.directory)))
            continue
        info = await resolve.describe(ref.type, ref.id)
        verdict = await service.decision(principal, ref.type, ref.id, info=info)
        if not verdict.visible:
            return f"没有找到可修改的插件：{raw}", created, removed
        if action == "write" and target.name in _IDENTITY_FILES and target.parent == found.directory:
            if content is None and tool_name in {"copy", "move"}:
                return f"不能用复制或移动覆盖{_label(ref.type, info.name)}的 {target.name}：读不到要放进来的文件，没法确认名称不变", created, removed
            if content is not None and (_identity_name(ref.type, target, content) or found.directory.name) != ref.id:
                return _rename_refusal(ref.type, info.name), created, removed
        if (
            action == "write" and verdict.editable and verdict.reason not in {"owner", "admin", "system"}
            and resolve.is_code_file(target)
        ):
            # Edit on a colleague's plugin covers its prompts and settings: code
            # added there would run for everyone it is shared with.
            return f"不能往{_label(ref.type, info.name)}里写代码文件：只有所有者和管理员能给插件加代码", created, removed
        if action in {"delete", "move"} and whole:
            if not verdict.can_manage:
                return f"只有所有者和管理员能删除或移动{_label(ref.type, info.name)}", created, removed
            removed.append((ref.type, ref.id, str(found.directory)))
            continue
        if not verdict.editable:
            if verdict.ownership == "official":
                why = "官方插件只读"
            elif verdict.usable and (info.has_code or ref.type not in EDITABLE_BY_OTHERS):
                why = "会运行代码的插件只有所有者和管理员能改"
            else:
                why = "没有开放编辑给你"
            return f"不能修改{_label(ref.type, info.name)}：{why}。可以请所有者或管理员开放编辑，或另建一个自己的插件。", created, removed
    if tool_name == "move" and removed and created:
        # A whole plugin moved to another place among the plugins: a rename.
        moved_type, moved_id, _moved_dir = removed[0]
        return _rename_refusal(moved_type, moved_id), created, removed
    return None, created, removed


def _rename_refusal(plugin_type: str, name: str) -> str:
    if plugin_type == "skill":
        how = "改名请到技能页面上操作，授权会跟着新名字走"
    else:
        how = "名称是它的标识，要换名字请另建一个"
    return f"不能用文件工具给{_label(plugin_type, name)}改名：{how}"


def _workflow_ref(value: Any) -> Optional[str]:
    """The registered workflow a ``run_workflow`` argument names (None: an inline definition)."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        return None
    if isinstance(parsed, str):
        raw = parsed.strip()
    from flocks.content.managed import parse_managed_location

    managed = parse_managed_location(raw)
    if managed is not None and managed[0] == "workflow":
        return managed[1]
    if "/" in raw or raw.endswith(".json"):
        found = resolve.plugin_for_path(Path(raw).expanduser())
        return found.dir_id if found is not None and found.type == "workflow" else None
    return raw


async def _agent_exempts(execution: Mapping[str, Any], tool_name: str) -> bool:
    """The session's agent is an official agent that declares *tool_name* (S3).

    Only the agent the session runner is running counts: a call that names an
    agent itself (the HTTP tool routes take one from the request) borrows nothing.
    """
    scope = current_scope()
    if scope and scope.get("direct"):
        return False  # the HTTP tool routes: the caller names the agent
    actor = execution.get("actor") if isinstance(execution, Mapping) else None
    agent = actor.get("agent") if isinstance(actor, Mapping) else None
    agent_name = agent.get("id") if isinstance(agent, Mapping) else None
    if not agent_name or agent_name not in resolve.agent_index():
        return False
    session = execution.get("session") if isinstance(execution.get("session"), Mapping) else {}
    from flocks.session.core.session_state import get_session_agent

    if not session.get("id") or get_session_agent(str(session["id"])) != agent_name:
        return False
    info = await resolve.describe("agent", str(agent_name))
    if tool_name not in set(info.declared_tools):
        return False
    verdict = await service.decision(None, "agent", str(agent_name), info=info)
    return verdict.ownership != "personal"


async def _workflow_exempts() -> bool:
    """The tool call is a node of an official workflow (S3)."""
    scope = current_scope()
    workflow_id = scope.get("workflow_id") if scope else None
    if not workflow_id or scope.get("direct"):
        return False
    info = await resolve.describe("workflow", str(workflow_id))
    verdict = await service.decision(None, "workflow", str(workflow_id), info=info)
    return verdict.ownership != "personal"


async def use_refusal(principal: Principal, plugin_type: str, plugin_id: str) -> Optional[str]:
    """Why *principal* may not use the plugin they named, worded for the model to pass on; None when they may.

    Admins use what they manage; a colleague's plugin shared with nobody is not theirs to run.
    """
    verdict = await service.runtime_decision(principal, plugin_type, plugin_id)
    if verdict.usable:
        return None
    if is_unattended(principal):
        return (
            f"{_label(plugin_type, plugin_id)}设了使用授权，这个定时任务没有记录设定人，不能用它。"
            "告诉用户：由有权限的人改动任务内容并保存后，任务就按这个人的权限运行；不要换别的方法绕过。"
        )
    if verdict.reason == "review":
        return f"{_label(plugin_type, plugin_id)}的{service.UNDER_REVIEW}。告诉用户到审批清单里处理；不要换别的方法绕过。"
    if verdict.visible:
        return (
            f"{_label(plugin_type, plugin_id)}没有开放给你使用。告诉用户可以在插件广场找到它，点「申请使用」，"
            "管理员同意后就能用；不要换别的方法绕过。"
        )
    return f"{_TYPE_NAMES.get(plugin_type, '插件')}「{plugin_id}」不存在或没有开放给你。"


async def _check_use(
    principal: Principal, tool_name: str, args: Mapping[str, Any], execution: Mapping[str, Any]
) -> Optional[str]:
    if tool_name == "skill_load":
        name = args.get("name")
        if isinstance(name, str) and name.strip():
            return await use_refusal(principal, "skill", name.strip())
        return None
    if tool_name in {"delegate_task", "task"}:
        agent = args.get("subagent_type")
        if isinstance(agent, str) and agent.strip():
            refusal = await use_refusal(principal, "agent", agent.strip())
            if refusal:
                return refusal
        skills = args.get("load_skills")
        if isinstance(skills, list):
            for skill in skills:
                if isinstance(skill, str) and skill.strip():
                    refusal = await use_refusal(principal, "skill", skill.strip())
                    if refusal:
                        return refusal
        return None
    if tool_name in {"run_workflow", "run_workflow_node"}:
        workflow_id = _workflow_ref(args.get("workflow"))
        return await use_refusal(principal, "workflow", workflow_id) if workflow_id else None
    if tool_name == "workflow_config_manage":
        workflow_id = args.get("workflow_id")
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            return None
        if str(args.get("action") or "").strip().lower() in {"put", "sync"}:
            info = await resolve.describe("workflow", workflow_id.strip())
            verdict = await service.decision(principal, "workflow", workflow_id.strip(), info=info)
            if not verdict.visible:
                return f"工作流「{workflow_id.strip()}」不存在或没有开放给你。"
            return None if verdict.editable else f"不能修改{_label('workflow', info.name)}的配置：没有编辑权限"
        return await use_refusal(principal, "workflow", workflow_id.strip())
    if tool_name == "flocks_skills":
        sub = str(args.get("subcommand") or "").strip().lower()
        if sub in {"install", "install-deps"} and not principal.is_admin:
            return "只有管理员能安装技能和技能的依赖；需要的话请管理员在插件广场安装后开放给你"
        name = args.get("skill_name")
        if sub in {"install-deps", "remove"} and isinstance(name, str) and name.strip():
            # A named skill's dependencies are installed by running what it declares: its manager's call.
            info = await resolve.describe("skill", name.strip())
            verdict = await service.decision(principal, "skill", name.strip(), info=info)
            if not verdict.visible:
                return f"技能「{name.strip()}」不存在或没有开放给你。"
            if verdict.reason == "review":
                return f"{_label('skill', info.name)}的{service.UNDER_REVIEW}。"
            if not verdict.can_manage:
                return f"只有所有者和管理员能删除{_label('skill', info.name)}"
        return None
    plugin = resolve.tool_plugins().get(tool_name)
    if plugin is None:
        return None
    if await _workflow_exempts() or await _agent_exempts(execution, tool_name):
        return None
    return await use_refusal(principal, plugin.type, plugin.id)


async def subworkflow_refusal(ctx: Any, workflow_id: str) -> Optional[str]:
    """A workflow's sub-workflow node: may the run's user run *workflow_id*?

    The sub-workflow runs inside its parent without a tool call, so the tool
    gate never sees it.  An official parent brings its sub-workflows along
    (S3); a personal one runs only those its user may run themselves.
    """
    if not enabled():
        return None
    extra = getattr(ctx, "extra", None)
    scope = extra.get("plugin_access") if isinstance(extra, Mapping) else None
    with scoped(scope if isinstance(scope, Mapping) else None):
        principal = await actor_of({})
        if principal is None:
            from flocks.plugin_access.runtime import actor_for_session

            principal = await actor_for_session(getattr(ctx, "session_id", None))
        if principal is None or await _workflow_exempts():
            return None
        return await use_refusal(principal, "workflow", workflow_id)


async def task_workflow_refusal(workflow_id: str) -> Optional[str]:
    """Before a scheduled task runs its stored workflow: why the run may not (None: it may).

    Asked of the run's person -- the account signed in for it -- or, with
    nobody recorded, of UNATTENDED, on every run, as a task's agent is on
    every turn of its session (flocks.plugin_access.runtime.agent_refusal).
    The workflow is started directly, without a tool call the gate would see;
    what its nodes call is checked when they call it.
    """
    if not enabled():
        return None
    from flocks.auth.context import get_current_auth_user

    user = get_current_auth_user()
    principal = await principal_for_subject(str(user.id)) if user is not None else UNATTENDED
    if principal is None:
        return None
    verdict = await service.runtime_decision(principal, "workflow", workflow_id)
    if verdict.usable:
        return None
    if is_unattended(principal):
        return (
            f"这个定时任务没有记录设定人，不能运行设了使用授权的工作流「{workflow_id}」。"
            "由有权限的人改动任务内容并保存后，任务就按这个人的权限运行。"
        )
    return f"定时任务的设定人 {principal.name} 现在不能使用工作流「{workflow_id}」（没有开放给设定人，或授权已收回），这次没有运行。"


# ---------------------------------------------------------------------------
# The hook
# ---------------------------------------------------------------------------

_PENDING_TTL_S = 600.0
_pending: dict[tuple[str, str, str], tuple[float, Optional[Principal], list, list]] = {}


def _call_key(execution: Mapping[str, Any]) -> tuple[str, str, str]:
    session = execution.get("session") if isinstance(execution.get("session"), Mapping) else {}
    ident = execution.get("execution") if isinstance(execution.get("execution"), Mapping) else {}
    tool = execution.get("tool") if isinstance(execution.get("tool"), Mapping) else {}
    return (
        str(session.get("id") or ""),
        str(ident.get("tool_call_id") or ident.get("id") or ""),
        str(tool.get("name") or ""),
    )


def _prune() -> None:
    now = time.monotonic()
    for key in [k for k, (at, *_rest) in _pending.items() if now - at > _PENDING_TTL_S]:
        _pending.pop(key, None)


class PluginAccessGuard(HookBase):
    name = HOOK_NAME

    async def tool_before(self, ctx: HookContext) -> None:
        if not enabled():
            return
        execution = ctx.input.get("tool_execution")
        if not isinstance(execution, Mapping):
            return
        tool = execution.get("tool") if isinstance(execution.get("tool"), Mapping) else {}
        tool_name = str(tool.get("name") or "")
        args = tool.get("validated_input") or tool.get("raw_input") or {}
        if not isinstance(args, Mapping):
            args = {}
        principal = await actor_of(execution)
        if tool_name in FILE_TOOLS:
            if principal is None:
                return
            refusal, created, removed = await _check_file_call(
                principal, tool_name, args, tool.get("working_dir")
            )
            if refusal:
                self._deny(ctx, principal, tool_name, refusal)
                return
            if created or removed:
                _prune()
                _pending[_call_key(execution)] = (time.monotonic(), principal, created, removed)
            return
        if principal is None:
            return
        refusal = await _check_use(principal, tool_name, args, execution)
        if refusal:
            self._deny(ctx, principal, tool_name, refusal)

    async def tool_after(self, ctx: HookContext) -> None:
        execution = ctx.input.get("tool_execution")
        if not isinstance(execution, Mapping):
            return
        pending = _pending.pop(_call_key(execution), None)
        if pending is None:
            return
        outcome = ctx.input.get("outcome") if isinstance(ctx.input.get("outcome"), Mapping) else {}
        if str(outcome.get("status") or "") != "success":
            return
        _at, principal, created, removed = pending
        if any(item[0] == "skill" for item in [*created, *removed]):
            from flocks.skill.skill import Skill

            Skill.clear_cache()  # the skill watcher would, a moment later
        resolve.invalidate()
        for plugin_type, plugin_id, directory in created:
            if _created(plugin_type, plugin_id, Path(directory)):
                await service.claim(principal, plugin_type, plugin_id)
        for plugin_type, plugin_id, directory in removed:
            if not Path(directory).exists():
                await service.forget_plugin(plugin_type, plugin_id)

    @staticmethod
    def _deny(ctx: HookContext, principal: Principal, tool_name: str, reason: str) -> None:
        log.info("plugin_access.tool_denied", {"tool": tool_name, "user": principal.id, "reason": reason})
        ctx.output["decision"] = {"action": "deny", "reason": reason}


def _created(plugin_type: str, plugin_id: str, directory: Path) -> bool:
    """The plugin a call meant to create is on disk now (a skill once its SKILL.md names it).

    Read from the files, not from the loaders' caches: they catch up later.
    """
    if plugin_type == "skill":
        skill_md = directory / "SKILL.md"
        try:
            text = skill_md.read_text(encoding="utf-8")
        except OSError:
            return False
        return (resolve.frontmatter_name(text) or directory.name) == plugin_id
    if plugin_type == "workflow":
        return _workflow_present(directory)
    return directory.exists()


def _workflow_present(directory: Path) -> bool:
    """A workflow exists from its first file: workflow.json, or the draft the builder writes first."""
    return any((directory / name).is_file() for name in ("workflow.json", "workflow.md", "workflow.edit.md"))


def register() -> None:
    from flocks.hooks.pipeline import HookPipeline

    # Early, before hooks that act on what a tool is allowed to do; a failure denies the call.
    HookPipeline.register(HOOK_NAME, PluginAccessGuard(), order=-100, timeout_seconds=15.0, fail_policy="fail_closed")


def _reset_for_testing() -> None:
    _pending.clear()
