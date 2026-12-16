"""Plugin rules as the pages and the runtime use them.

Who may change what:

* admins set anyone's grants (``deny`` included), manage user groups and the
  settings, decide requests and hand a leaving user's plugins over;
* the owner of a personal plugin shares it (view / use / edit) and offers it
  to a colleague; sharing it with everyone, or sharing one that runs code
  with anybody new, waits for an admin;
* a member who sees a plugin they may not use asks to use it.

Every check reads the rules through :class:`AccessStore` (one record, cached
for two seconds), so a change is in force everywhere within that time.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from flocks.plugin_access import resolve
from flocks.plugin_access.engine import Decision, active_groups_of, best_source, decide, match, rule_digest
from flocks.plugin_access.models import (
    EDITABLE_BY_OTHERS,
    LEVEL_RANK,
    PLUGIN_TYPES,
    ROLE_IDS,
    AccessRequest,
    AccessSettings,
    AccessState,
    Grant,
    GrantSubject,
    PluginRule,
    UserGroup,
    plugin_key,
)
from flocks.plugin_access.store import AccessStore, now_ms
from flocks.plugin_access.users import Principal, enabled, get_user, list_users
from flocks.utils.log import Log

log = Log.create(service="plugin_access.service")

MAX_GROUPS = 500
MAX_GROUP_NAME = 64


class AccessError(Exception):
    """A refused change; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str, code: str = "plugin_access"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


OFF = Decision("edit", "official", None, True, True, "off")
#: Why an admin may only look at a colleague's plugin whose share waits for a decision (reason "review").
UNDER_REVIEW = "所有者申请了共享，审批通过前只能查看"


# ---------------------------------------------------------------------------
# A suite's parts follow it
# ---------------------------------------------------------------------------

_EVERYONE = frozenset({(GrantSubject(kind="all").key(), "use")})


def _grant_set(rule: Optional[PluginRule]) -> frozenset:
    """A rule's grants compared without order; no rule is everyone's."""
    if rule is None:
        return _EVERYONE
    return frozenset((grant.subject.key(), grant.level) for grant in rule.grants)


def _follow_suite(
    draft: AccessState, suite_id: str, before: frozenset, grants: list[Grant], now: int, actor_id: str,
) -> None:
    """Give the suite's new grants to the parts installed with it that still had its old ones.

    Installing a suite gives the parts it installs the suite's choice and
    ties them to it (``suite_id``; flocks.server.routes.hub._apply_install_access),
    so whoever may use the suite may use what it is made of; a later change
    of the suite carries over the same way.  A part that was there before the
    suite has no tie, and setting a part on its own unties it: either keeps
    its setting, whatever grants it has.
    """
    for rule in draft.rules.values():
        if rule.suite_id != suite_id or rule.owner_id or rule.type == "component":
            continue
        if _grant_set(rule) != before:
            continue
        rule.grants = [grant.model_copy(deep=True) for grant in grants]
        rule.updated_at = now
        rule.updated_by = actor_id


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------


async def owner_active_fn() -> Callable[[str], bool]:
    users = await list_users()

    def active(user_id: str) -> bool:
        user = users.get(user_id)
        return user is not None and user.active

    return active


async def _reviewing_for(principal: Optional[Principal]) -> frozenset[str]:
    """The plugins whose share waits for an admin, when *principal* is one (they may look at them)."""
    if principal is None or not principal.is_admin:
        return frozenset()
    return await AccessStore.reviewing()


async def decision(
    principal: Optional[Principal],
    plugin_type: str,
    plugin_id: str,
    *,
    info: Optional[resolve.PluginInfo] = None,
    state: Optional[AccessState] = None,
) -> Decision:
    """What *principal* may do with the plugin (everything when the rules are off)."""
    if not enabled():
        return OFF
    state = state or await AccessStore.state()
    info = info or await resolve.describe(plugin_type, plugin_id)
    return decide(
        state,
        principal,
        plugin_type,
        plugin_id,
        has_code=info.has_code,
        owner_active=await owner_active_fn(),
        under_review=plugin_key(plugin_type, plugin_id) in await _reviewing_for(principal),
    )


async def runtime_decision(principal: Optional[Principal], plugin_type: str, plugin_id: str) -> Decision:
    """The decision for using a plugin (no file is read: only the rule matters for use)."""
    if not enabled() or principal is None:
        return OFF
    state = await AccessStore.state()
    return decide(
        state, principal, plugin_type, plugin_id,
        has_code=True, owner_active=await owner_active_fn(),
        under_review=plugin_key(plugin_type, plugin_id) in await _reviewing_for(principal),
    )


async def unusable(principal: Optional[Principal], *, named: bool = False) -> set[tuple[str, str]]:
    """(type, id) of the plugins *principal* may not use in conversations.

    *named*: the ones they may not use even when they name them (open a page,
    start a run): admins use there what they manage, while their own
    conversations offer a colleague's plugin only when it is shared with them.
    Only plugins with a rule can be closed; the rest stays open, as before.
    """
    if not enabled() or principal is None:
        return set()
    state = await AccessStore.state()
    owner_active = await owner_active_fn()
    closed: set[tuple[str, str]] = set()
    for rule in state.rules.values():
        verdict = decide(state, principal, rule.type, rule.id, has_code=True, owner_active=owner_active)
        if not (verdict.usable if named else verdict.runtime):
            closed.add((rule.type, rule.id))
    return closed


async def hidden(principal: Optional[Principal]) -> set[tuple[str, str]]:
    """(type, id) of the plugins *principal* may not see, by runtime id and by hub id."""
    if not enabled() or principal is None:
        return set()
    state = await AccessStore.state()
    owner_active = await owner_active_fn()
    reviewing = await _reviewing_for(principal)
    out: set[tuple[str, str]] = set()
    for rule in state.rules.values():
        verdict = decide(
            state, principal, rule.type, rule.id, has_code=True, owner_active=owner_active,
            under_review=plugin_key(rule.type, rule.id) in reviewing,
        )
        if not verdict.visible:
            out.add((rule.type, rule.id))
            if rule.hub_id:
                out.add((rule.type, rule.hub_id))
    return out


# ---------------------------------------------------------------------------
# Reading a plugin's sharing
# ---------------------------------------------------------------------------


#: The system roles as the pages name them.
ROLE_LABELS: dict[str, str] = {"admin": "管理员角色", "member": "普通成员角色"}


def _subject_label(subject: GrantSubject, state: AccessState, users: dict[str, Principal]) -> str:
    if subject.kind == "all":
        return "全员"
    if subject.kind == "role":
        return ROLE_LABELS.get(subject.id, subject.id)
    if subject.kind == "group":
        group = state.groups.get(subject.id)
        return group.name if group else "（已删除的用户组）"
    user = users.get(subject.id)
    return user.name if user else "（已删除的账号）"


def _subject_inactive(subject: GrantSubject, state: AccessState, users: dict[str, Principal]) -> bool:
    """A grant to a disabled or deleted group or account: kept, but it gives nothing for now."""
    return (
        (subject.kind == "group" and (subject.id not in state.groups or state.groups[subject.id].disabled))
        or (subject.kind == "user" and (subject.id not in users or not users[subject.id].active))
    )


def covered(subject: GrantSubject, state: AccessState, users: dict[str, Principal]) -> int:
    """How many enabled accounts a grant to *subject* reaches now (当前覆盖 N 名启用成员)."""
    active = [user for user in users.values() if user.active]
    if subject.kind == "all":
        return len(active)
    if subject.kind == "role":
        return sum(1 for user in active if user.is_admin == (subject.id == "admin"))
    if subject.kind == "group":
        group = state.groups.get(subject.id)
        if group is None or group.disabled:
            return 0
        members = set(group.members)
        return sum(1 for user in active if user.id in members)
    return 1 if subject.id in users and users[subject.id].active else 0


def _grant_view(grant: Grant, state: AccessState, users: dict[str, Principal]) -> dict[str, Any]:
    subject = grant.subject
    return {
        "subject": subject.model_dump(),
        "label": _subject_label(subject, state, users),
        "level": grant.level,
        "inactive": _subject_inactive(subject, state, users),
        "members": covered(subject, state, users),
    }


def _source_label(verdict: Decision, principal: Principal, rule: Optional[PluginRule], state: AccessState) -> str:
    """Where the user's level comes from, as the hub's 我的权限 column says it."""
    if verdict.reason == "owner":
        return "个人插件所有者（天然可用）"
    if verdict.reason == "default":
        return "角色授权：全员（全部角色）"
    if verdict.reason == "review":
        return "待审批全员共享（可审阅）"
    if verdict.reason == "discover":
        return "已开放给其他成员，可申请使用"
    if verdict.reason in {"deny", "closed", "private"}:
        return "未授权"
    groups = active_groups_of(state, principal.id)
    level = verdict.level
    if verdict.reason == "admin":
        # Admins manage what they see; a grant matching them says more when there is one.
        _denied, level = match(rule, principal.id, groups, principal.is_admin)
        if level == "none":
            return "管理员平台运维权限"
    subject = best_source(rule, principal.id, groups, principal.is_admin, level)
    if subject is None:
        return "角色授权：全员（全部角色）" if rule is None else "未授权"
    if subject.kind == "all":
        return "角色授权：全员（全部角色）"
    if subject.kind == "role":
        return f"角色授权：{ROLE_LABELS.get(subject.id, subject.id)}"
    if subject.kind == "group":
        group = state.groups.get(subject.id)
        return f"用户组：{group.name if group else subject.id}"
    return "个人直授"



async def plugin_access_view(principal: Principal, plugin_type: str, plugin_id: str) -> dict[str, Any]:
    """The sharing dialog's data: what the user may do, and (to managers) who may use it."""
    _check_type(plugin_type)
    plugin_type, plugin_id = resolve.runtime_ref(plugin_type, plugin_id)
    info = await resolve.describe(plugin_type, plugin_id)
    state = await AccessStore.state()
    verdict = await decision(principal, plugin_type, plugin_id, info=info, state=state)
    if not verdict.visible:
        raise AccessError(404, "插件不存在或没有开放给你")
    users = await list_users()
    rule = state.rules.get(plugin_key(plugin_type, plugin_id))
    owner = users.get(verdict.owner_id) if verdict.owner_id else None
    view: dict[str, Any] = {
        "type": plugin_type,
        "id": plugin_id,
        "name": info.name,
        "enabled": enabled(),
        "hasCode": info.has_code,
        "risk": info.risk,
        "ownership": verdict.ownership,
        "ownerId": verdict.owner_id if verdict.ownership == "personal" else None,
        "ownerName": owner.name if owner and verdict.ownership == "personal" else None,
        "level": verdict.level,
        "source": _source_label(verdict, principal, rule, state),
        "requested": verdict.level == "view" and plugin_key(plugin_type, plugin_id) in await my_pending_use(principal),
        "canManage": verdict.can_manage,
        "canEdit": verdict.editable,
        "isOwner": verdict.reason == "owner",
        "hasRule": rule is not None,
        "everyoneByDefault": rule is None,
    }
    if verdict.can_manage:
        view["grants"] = [_grant_view(g, state, users) for g in (rule.grants if rule else [])]
        view["pending"] = [
            request.model_dump(mode="json")
            for request in await AccessStore.list_requests()
            if request.status == "pending" and request.type == plugin_type and request.plugin_id == plugin_id
        ]
    return view


# ---------------------------------------------------------------------------
# Changing grants
# ---------------------------------------------------------------------------


def _check_type(plugin_type: str) -> None:
    if plugin_type not in PLUGIN_TYPES:
        raise AccessError(400, f"不支持的插件类型：{plugin_type}")


async def _normalize_grants(
    grants: Iterable[Grant],
    *,
    state: AccessState,
    info: resolve.PluginInfo,
    allow_deny: bool,
    owner_id: Optional[str],
) -> list[Grant]:
    users = await list_users()
    seen: dict[str, Grant] = {}
    for grant in grants:
        subject = grant.subject
        if subject.kind == "all":
            subject = GrantSubject(kind="all", id="")
        elif subject.kind == "role":
            if subject.id not in ROLE_IDS:
                raise AccessError(400, "未知的系统角色")
        elif subject.kind == "group":
            if subject.id not in state.groups:
                raise AccessError(400, "用户组不存在，刷新后再试")
        elif subject.kind == "user":
            user = users.get(subject.id)
            if user is None or not user.active:
                raise AccessError(400, "账号不存在或已停用")
            if owner_id and subject.id == owner_id:
                continue  # the owner needs no grant
        if grant.level == "deny" and not allow_deny:
            raise AccessError(403, "只有管理员能对某些人隐藏插件")
        if grant.level == "edit" and not owner_id:
            raise AccessError(400, "官方插件不能开放编辑")
        if grant.level == "edit" and (info.has_code or info.type not in EDITABLE_BY_OTHERS):
            raise AccessError(400, "会运行代码的插件（工作流、工具、带脚本的技能等）只能由所有者和管理员编辑")
        seen[subject.key()] = Grant(subject=subject, level=grant.level)
    return list(seen.values())


def _needs_approval(current: list[Grant], proposed: list[Grant], info: resolve.PluginInfo) -> bool:
    """A member's share that waits for an admin: opening to everyone, or code to anybody new."""
    before = {g.subject.key(): g.level for g in current if g.level != "deny"}
    for grant in proposed:
        if grant.level == "deny":
            continue
        previous = before.get(grant.subject.key())
        if previous is not None and LEVEL_RANK[previous] >= LEVEL_RANK[grant.level]:
            continue
        if grant.subject.kind == "all" or (grant.subject.kind == "role" and grant.subject.id == "member"):
            return True  # everyone, or every member: an admin decides
        if info.has_code and previous is None:
            return True
    return False


@dataclass
class ShareResult:
    status: str  # applied | pending
    request: Optional[AccessRequest] = None


async def set_grants(
    actor: Principal,
    plugin_type: str,
    plugin_id: str,
    grants: list[Grant],
    *,
    note: str = "",
) -> ShareResult:
    """Replace who may use the plugin (admins: everything; owners: their sharing)."""
    _check_type(plugin_type)
    if not enabled():
        raise AccessError(409, "插件权限没有启用")
    info = await resolve.describe(plugin_type, plugin_id)
    state = await AccessStore.state(fresh=True)
    verdict = await decision(actor, plugin_type, plugin_id, info=info, state=state)
    if not verdict.visible:
        raise AccessError(404, "插件不存在或没有开放给你")
    if verdict.reason == "review":
        raise AccessError(403, UNDER_REVIEW)
    if not verdict.can_manage:
        raise AccessError(403, "只有管理员和插件所有者能设置谁能用")
    key = plugin_key(plugin_type, plugin_id)
    rule = state.rules.get(key)
    owner_id = verdict.owner_id if verdict.ownership == "personal" else None
    proposed = await _normalize_grants(
        grants, state=state, info=info, allow_deny=actor.is_admin, owner_id=owner_id,
    )
    current = list(rule.grants) if rule else []
    if not actor.is_admin:
        # An owner shares; the admins' denials stay as they are.
        proposed = [g for g in proposed if g.level != "deny"] + [g for g in current if g.level == "deny"]
        if _needs_approval(current, proposed, info):
            request = await _open_request(
                actor,
                kind="share",
                plugin_type=plugin_type,
                plugin_id=plugin_id,
                plugin_name=info.name,
                proposed=proposed,
                rule=rule,
                note=note,
            )
            return ShareResult("pending", request)
    expected = rule_digest(rule)

    def change(draft: AccessState) -> None:
        existing = draft.rules.get(key)
        if rule_digest(existing) != expected:
            raise AccessError(409, "插件的授权刚被别人改过，刷新后再试")
        before = _grant_set(existing)
        now = now_ms()
        if existing is None:
            existing = draft.rules[key] = PluginRule(type=plugin_type, id=plugin_id, created_at=now)
        existing.grants = list(proposed)
        existing.suite_id = None  # set on its own: no longer follows its suite
        existing.updated_at = now
        existing.updated_by = actor.id
        if plugin_type == "component" and actor.is_admin:
            _follow_suite(draft, plugin_id, before, existing.grants, now, actor.id)

    await AccessStore.mutate(change)
    log.info("plugin_access.grants_set", {"plugin": key, "by": actor.id, "grants": len(proposed)})
    return ShareResult("applied")


async def batch_grant(
    actor: Principal,
    refs: list[tuple[str, str]],
    subject: GrantSubject,
    level: Optional[str],
    *,
    mode: str = "raise",
) -> dict[str, Any]:
    """Admins open (or hide) many plugins to one subject at once; *level* None takes the subject's grant away.

    ``raise`` (仅追加 / 提权) keeps a higher level the subject already has;
    ``replace`` (覆盖为选定档位) sets the level whatever it was.  ``deny``
    always replaces.
    """
    if not actor.is_admin:
        raise AccessError(403, "仅管理员可执行该操作")
    if not enabled():
        raise AccessError(409, "插件权限没有启用")
    if level is not None and level not in {"deny", "view", "use", "edit"}:
        raise AccessError(400, "未知的权限档位")
    if mode not in {"raise", "replace"}:
        raise AccessError(400, "未知的冲突处理模式")
    state = await AccessStore.state(fresh=True)
    if subject.kind == "role" and subject.id not in ROLE_IDS:
        raise AccessError(400, "未知的系统角色")
    if subject.kind == "group" and subject.id not in state.groups:
        raise AccessError(400, "用户组不存在，刷新后再试")
    if subject.kind == "user" and (await get_user(subject.id)) is None:
        raise AccessError(400, "账号不存在")
    if subject.kind == "all":
        subject = GrantSubject(kind="all", id="")
    owner_active = await owner_active_fn()
    infos = {}
    for plugin_type, plugin_id in refs[:500]:
        _check_type(plugin_type)
        # 一键补齐 names a workflow's tools as its nodes call them: grant the plugin a run checks.
        plugin_type, plugin_id = resolve.runtime_ref(plugin_type, plugin_id)
        infos[(plugin_type, plugin_id)] = await resolve.describe(plugin_type, plugin_id)
    skipped: list[dict[str, str]] = []
    changed = 0

    def change(draft: AccessState) -> None:
        nonlocal changed
        now = now_ms()
        # Suites last: a part picked in the same batch takes the batch's change itself.
        for (plugin_type, plugin_id), info in sorted(infos.items(), key=lambda item: item[0][0] == "component"):
            key = plugin_key(plugin_type, plugin_id)
            rule = draft.rules.get(key)
            if not decide(draft, actor, plugin_type, plugin_id, has_code=info.has_code, owner_active=owner_active).can_manage:
                # A colleague's personal plugin shared with nobody stays theirs.
                skipped.append({"type": plugin_type, "id": plugin_id, "reason": "插件不存在或没有开放给你"})
                continue
            before = _grant_set(rule)
            wanted = level
            personal = rule is not None and bool(rule.owner_id) and owner_active(rule.owner_id)
            if wanted == "edit" and (info.has_code or not personal or plugin_type not in EDITABLE_BY_OTHERS):
                wanted = "use"
            grants = list(rule.grants) if rule else []
            index = next((i for i, g in enumerate(grants) if g.subject.key() == subject.key()), None)
            if wanted is None:
                if index is None:
                    continue
                grants.pop(index)
            elif index is not None:
                previous = grants[index].level
                if previous == wanted:
                    continue
                if (
                    mode == "raise" and wanted != "deny" and previous != "deny"
                    and LEVEL_RANK[previous] >= LEVEL_RANK[wanted]
                ):
                    skipped.append({"type": plugin_type, "id": plugin_id, "reason": "已有更高档位"})
                    continue
                grants[index] = Grant(subject=subject, level=wanted)
            else:
                if rule is None and subject.kind == "all":
                    # A plugin without a rule is everyone's to use: that is the level 全员 has now.
                    if wanted == "use":
                        continue
                    if mode == "raise" and wanted != "deny" and LEVEL_RANK["use"] >= LEVEL_RANK[wanted]:
                        skipped.append({"type": plugin_type, "id": plugin_id, "reason": "已有更高档位"})
                        continue
                grants.append(Grant(subject=subject, level=wanted))
            if rule is None:
                if subject.kind != "all":
                    # Opening it to one group, or hiding it from one, must not close it to everyone
                    # else: a plugin without a rule is everyone's.
                    grants.insert(0, Grant(subject=GrantSubject(kind="all"), level="use"))
                rule = draft.rules[key] = PluginRule(type=plugin_type, id=plugin_id, created_at=now)
            rule.grants = grants
            rule.suite_id = None  # set on its own: no longer follows its suite
            rule.updated_at = now
            rule.updated_by = actor.id
            changed += 1
            if plugin_type == "component":
                _follow_suite(draft, plugin_id, before, grants, now, actor.id)

    await AccessStore.mutate(change)
    return {"changed": changed, "skipped": skipped}


async def preview(
    actor: Principal, plugin_type: str, plugin_id: str, grants: list[Grant]
) -> dict[str, Any]:
    """Who gains and who loses the plugin with these grants (members only: admins keep everything)."""
    _check_type(plugin_type)
    info = await resolve.describe(plugin_type, plugin_id)
    state = await AccessStore.state()
    verdict = await decision(actor, plugin_type, plugin_id, info=info, state=state)
    if not verdict.visible:
        raise AccessError(404, "插件不存在或没有开放给你")
    if verdict.reason == "review":
        raise AccessError(403, UNDER_REVIEW)
    if not verdict.can_manage:
        raise AccessError(403, "只有管理员和插件所有者能设置谁能用")
    owner_id = verdict.owner_id if verdict.ownership == "personal" else None
    proposed = await _normalize_grants(grants, state=state, info=info, allow_deny=actor.is_admin, owner_id=owner_id)
    key = plugin_key(plugin_type, plugin_id)
    after = state.model_copy(deep=True)
    rule = after.rules.get(key) or PluginRule(type=plugin_type, id=plugin_id)
    if not actor.is_admin:
        proposed = [g for g in proposed if g.level != "deny"] + [g for g in rule.grants if g.level == "deny"]
    rule.grants = proposed
    after.rules[key] = rule
    users = await list_users()
    owner_active = await owner_active_fn()
    gain: list[str] = []
    lose: list[str] = []
    using = 0
    for user in users.values():
        if not user.active or user.is_admin:
            continue
        before_level = decide(state, user, plugin_type, plugin_id, has_code=info.has_code, owner_active=owner_active)
        after_level = decide(after, user, plugin_type, plugin_id, has_code=info.has_code, owner_active=owner_active)
        if after_level.usable:
            using += 1
        if after_level.usable and not before_level.usable:
            gain.append(user.name)
        elif before_level.usable and not after_level.usable:
            lose.append(user.name)
    return {
        "members": sum(1 for u in users.values() if u.active and not u.is_admin),
        "usableAfter": using,
        "gain": sorted(gain),
        "lose": sorted(lose),
        "needsApproval": (not actor.is_admin) and _needs_approval(
            list(state.rules[key].grants) if key in state.rules else [], proposed, info
        ),
    }


# ---------------------------------------------------------------------------
# Ownership of new and removed plugins
# ---------------------------------------------------------------------------


async def claim(actor: Optional[Principal], plugin_type: str, plugin_id: str, *, replace: bool = False) -> bool:
    """*actor* created the plugin: it is theirs, open to nobody else yet.  Whether a rule was made.

    A rule already there is kept (the plugin existed), unless *replace*: the
    caller made sure the plugin did not exist, so the rule is left over from
    one deleted behind the pages' back and must not pass to the new one.
    """
    if not enabled() or actor is None or plugin_type not in PLUGIN_TYPES:
        return False
    key = plugin_key(plugin_type, plugin_id)

    def change(draft: AccessState) -> bool:
        if key in draft.rules and not replace:
            return False
        now = now_ms()
        draft.rules[key] = PluginRule(
            type=plugin_type, id=plugin_id, owner_id=actor.id,
            created_at=now, updated_at=now, updated_by=actor.id,
        )
        return True

    state = await AccessStore.state()
    if key in state.rules and not replace:
        return False
    made = await AccessStore.mutate(change)
    if made:
        log.info("plugin_access.claimed", {"plugin": key, "owner": actor.id})
    return made


async def forget_plugin(plugin_type: str, plugin_id: str) -> None:
    """The plugin was deleted or uninstalled: its rule goes, its pending requests lapse."""
    if not enabled():
        return
    key = plugin_key(plugin_type, plugin_id)
    state = await AccessStore.state(fresh=True)
    aliases = [k for k, rule in state.rules.items() if k == key or (rule.type == plugin_type and rule.hub_id == plugin_id)]
    if aliases:
        def change(draft: AccessState) -> None:
            for alias in aliases:
                draft.rules.pop(alias, None)

        await AccessStore.mutate(change)
    for request in await AccessStore.list_requests():
        if request.status == "pending" and request.type == plugin_type and request.plugin_id == plugin_id:
            await _close_request(request, "invalid", None, "插件已删除")


async def rename_plugin(plugin_type: str, old_id: str, new_id: str) -> None:
    """The plugin was renamed: its rule follows it, requests about the old name lapse."""
    if not enabled() or old_id == new_id:
        return
    old_key, new_key = plugin_key(plugin_type, old_id), plugin_key(plugin_type, new_id)
    state = await AccessStore.state(fresh=True)
    if old_key in state.rules or new_key in state.rules:
        def change(draft: AccessState) -> None:
            rule = draft.rules.pop(old_key, None)
            # Whatever was left under the new name belonged to another plugin.
            draft.rules.pop(new_key, None)
            if rule is not None:
                rule.id = new_id
                rule.updated_at = now_ms()
                draft.rules[new_key] = rule

        await AccessStore.mutate(change)
    for request in await AccessStore.list_requests():
        if request.status == "pending" and request.type == plugin_type and request.plugin_id == old_id:
            await _close_request(request, "invalid", None, "插件已改名")


async def on_hub_installed(
    actor: Optional[Principal],
    plugin_type: str,
    hub_id: str,
    *,
    open_to: Optional[str] = None,
    groups: Optional[list[str]] = None,
    install_path: Optional[str] = None,
    risk: Optional[str] = None,
    suite: Optional[str] = None,
) -> None:
    """An admin installed a hub plugin: who may use it, as chosen in the install dialog.

    *open_to* is ``all``, ``role_member`` (every member, the 普通成员 role),
    ``groups`` (with *groups*) or ``none``; left out, the setting's default --
    closed for a high-risk plugin.  A plugin that already
    has a rule (an update, a reinstall) keeps it.  A part installed with a
    *suite* is tied to it, with a rule even when open to everyone, so a later
    change of the suite can carry over to it (``_follow_suite``).
    """
    if not enabled():
        return
    runtime_id = hub_id
    if install_path:
        found = await resolve.resolve_path(install_path)
        if found is not None and found[0].type == plugin_type:
            runtime_id = found[0].id
    state = await AccessStore.state(fresh=True)
    if open_to is None:
        open_to = "none" if (risk == "high" or plugin_type == "device") else state.settings.new_plugin_default
    if open_to == "groups":
        grants = [Grant(subject=GrantSubject(kind="group", id=g), level="use") for g in (groups or []) if g in state.groups]
    elif open_to == "role_member":
        grants = [Grant(subject=GrantSubject(kind="role", id="member"), level="use")]
    elif open_to == "none":
        grants = []
    else:
        # Everyone: no rule needed, but for a suite's part (see above).
        grants = [Grant(subject=GrantSubject(kind="all"), level="use")] if suite else None
    key = plugin_key(plugin_type, runtime_id)

    def change(draft: AccessState) -> None:
        existing = draft.rules.get(key)
        if existing is not None:
            existing.owner_id = None  # what the hub installs is official
            if runtime_id != hub_id:
                existing.hub_id = hub_id
            return
        if grants is None:
            if runtime_id != hub_id:
                draft.rules[key] = PluginRule(
                    type=plugin_type, id=runtime_id, hub_id=hub_id,
                    grants=[Grant(subject=GrantSubject(kind="all"), level="use")],
                    created_at=now_ms(), updated_by=actor.id if actor else None,
                )
            return
        now = now_ms()
        draft.rules[key] = PluginRule(
            type=plugin_type, id=runtime_id, hub_id=hub_id if runtime_id != hub_id else None, suite_id=suite,
            grants=grants, created_at=now, updated_at=now, updated_by=actor.id if actor else None,
        )

    await AccessStore.mutate(change)
    resolve.invalidate()


# ---------------------------------------------------------------------------
# User groups and settings
# ---------------------------------------------------------------------------


def _require_admin(actor: Principal) -> None:
    if not actor.is_admin:
        raise AccessError(403, "仅管理员可执行该操作")


async def _clean_members(members: Iterable[str]) -> list[str]:
    users = await list_users(fresh=True)
    cleaned: list[str] = []
    for member in members:
        if member not in users:
            raise AccessError(400, "账号不存在，刷新后再试")
        if member not in cleaned:
            cleaned.append(member)
    return cleaned


def _clean_name(name: str, state: AccessState, exclude: Optional[str] = None) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        raise AccessError(400, "用户组名称不能为空")
    if len(cleaned) > MAX_GROUP_NAME:
        raise AccessError(400, f"用户组名称不能超过 {MAX_GROUP_NAME} 个字")
    if any(g.name == cleaned and gid != exclude for gid, g in state.groups.items()):
        raise AccessError(409, "已有同名用户组")
    return cleaned


async def create_group(actor: Principal, name: str, description: str = "", members: Iterable[str] = ()) -> UserGroup:
    _require_admin(actor)
    cleaned_members = await _clean_members(members)

    def change(draft: AccessState) -> UserGroup:
        if len(draft.groups) >= MAX_GROUPS:
            raise AccessError(400, f"用户组最多 {MAX_GROUPS} 个")
        now = now_ms()
        group = UserGroup(
            id=f"grp_{uuid.uuid4().hex[:12]}",
            name=_clean_name(name, draft),
            description=(description or "").strip()[:200],
            members=cleaned_members,
            created_at=now,
            updated_at=now,
        )
        draft.groups[group.id] = group
        return group

    return await AccessStore.mutate(change)


async def update_group(
    actor: Principal,
    group_id: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    disabled: Optional[bool] = None,
    members: Optional[Iterable[str]] = None,
) -> UserGroup:
    _require_admin(actor)
    cleaned_members = await _clean_members(members) if members is not None else None

    def change(draft: AccessState) -> UserGroup:
        group = draft.groups.get(group_id)
        if group is None:
            raise AccessError(404, "用户组不存在")
        if name is not None:
            group.name = _clean_name(name, draft, exclude=group_id)
        if description is not None:
            group.description = description.strip()[:200]
        if disabled is not None:
            group.disabled = bool(disabled)
        if cleaned_members is not None:
            group.members = cleaned_members
        group.updated_at = now_ms()
        return group

    return await AccessStore.mutate(change)


async def delete_group(actor: Principal, group_id: str) -> dict[str, int]:
    """The group goes, and every grant to it (requirement 5.1: 删除同步清理该组关联记录)."""
    _require_admin(actor)

    def change(draft: AccessState) -> dict[str, int]:
        if draft.groups.pop(group_id, None) is None:
            raise AccessError(404, "用户组不存在")
        removed = 0
        for rule in draft.rules.values():
            before = len(rule.grants)
            rule.grants = [g for g in rule.grants if not (g.subject.kind == "group" and g.subject.id == group_id)]
            removed += before - len(rule.grants)
        return {"grantsRemoved": removed}

    return await AccessStore.mutate(change)


async def group_impact(actor: Principal, group_id: str) -> dict[str, int]:
    """What disabling or deleting a group touches: its members and the plugins granted to it."""
    _require_admin(actor)
    state = await AccessStore.state()
    group = state.groups.get(group_id)
    if group is None:
        raise AccessError(404, "用户组不存在")
    plugins = sum(
        1 for rule in state.rules.values()
        if any(g.subject.kind == "group" and g.subject.id == group_id for g in rule.grants)
    )
    return {"members": len(group.members), "plugins": plugins}


async def list_groups(actor: Principal) -> list[dict[str, Any]]:
    """Admins: every group.  Members: the groups they belong to (requirement 4.1)."""
    state = await AccessStore.state()
    users = await list_users()
    out = []
    for group in sorted(state.groups.values(), key=lambda g: g.created_at):
        if not actor.is_admin and actor.id not in group.members:
            continue
        plugins = sum(
            1 for rule in state.rules.values()
            if any(g.subject.kind == "group" and g.subject.id == group.id and g.level != "deny" for g in rule.grants)
        )
        out.append({
            **group.model_dump(mode="json"),
            "memberNames": {m: users[m].name for m in group.members if m in users},
            "pluginCount": plugins,
        })
    return out


async def share_targets(actor: Principal) -> list[dict[str, Any]]:
    """The groups anyone may share a plugin with: every enabled group, by name and size only.

    A member shares with groups they are not in too (requirement 3.3); who is
    in them stays with the admins.
    """
    state = await AccessStore.state()
    return [
        {"id": group.id, "name": group.name, "description": group.description, "memberCount": len(group.members)}
        for group in sorted(state.groups.values(), key=lambda g: g.created_at)
        if not group.disabled
    ]


async def group_plugins(actor: Principal, group_id: str) -> list[dict[str, Any]]:
    """The plugins granted to a group, with the group's level (members: not the hidden ones)."""
    state = await AccessStore.state()
    group = state.groups.get(group_id)
    if group is None or (not actor.is_admin and actor.id not in group.members):
        raise AccessError(404, "用户组不存在")
    owner_active = await owner_active_fn()
    reviewing = await _reviewing_for(actor)
    out = []
    for rule in state.rules.values():
        for grant in rule.grants:
            if grant.subject.kind == "group" and grant.subject.id == group_id:
                if grant.level == "deny" and not actor.is_admin:
                    continue
                if not decide(
                    state, actor, rule.type, rule.id, has_code=True, owner_active=owner_active,
                    under_review=plugin_key(rule.type, rule.id) in reviewing,
                ).visible:
                    # Members: the group's grant is not what they get (a deny of their own wins).
                    # Admins: a colleague's plugin shared with nobody (a deny alone shares nothing).
                    continue
                info = await resolve.describe(rule.type, rule.id)
                # 官方 / 个人插件 on the account page; a plugin whose owner left is official again.
                personal = bool(rule.owner_id) and owner_active(rule.owner_id)
                out.append({"type": rule.type, "id": rule.id, "name": info.name, "level": grant.level,
                            "hasCode": info.has_code, "ownership": "personal" if personal else "official"})
    out.sort(key=lambda item: (item["type"], item["name"]))
    return out


async def get_settings() -> AccessSettings:
    return (await AccessStore.state()).settings


async def update_settings(actor: Principal, settings: AccessSettings) -> AccessSettings:
    _require_admin(actor)

    def change(draft: AccessState) -> AccessSettings:
        draft.settings = settings
        return settings

    return await AccessStore.mutate(change)


# ---------------------------------------------------------------------------
# Requests: use, share, transfer
# ---------------------------------------------------------------------------


async def _open_request(
    actor: Principal,
    *,
    kind: str,
    plugin_type: str,
    plugin_id: str,
    plugin_name: str,
    rule: Optional[PluginRule],
    proposed: Optional[list[Grant]] = None,
    target: Optional[Principal] = None,
    note: str = "",
) -> AccessRequest:
    for existing in await AccessStore.list_requests():
        if (
            existing.status == "pending"
            and existing.kind == kind
            and existing.type == plugin_type
            and existing.plugin_id == plugin_id
            and existing.requester_id == actor.id
        ):
            if kind == "use":
                # Asked already: still one request, but the approver reads the latest reason.
                reason = (note or "").strip()[:500]
                if reason and reason != existing.note:
                    existing.note = reason
                    await AccessStore.put_request(existing)
                return existing
            await _close_request(existing, "cancelled", actor, "被新的申请替换")
    request = AccessRequest(
        id=f"par_{uuid.uuid4().hex[:16]}",
        kind=kind,  # type: ignore[arg-type]
        type=plugin_type,
        plugin_id=plugin_id,
        plugin_name=plugin_name,
        requester_id=actor.id,
        requester_name=actor.name,
        target_user_id=target.id if target else None,
        target_user_name=target.name if target else None,
        proposed_grants=list(proposed or []),
        snapshot_owner_id=rule.owner_id if rule else None,
        snapshot_digest=rule_digest(rule),
        note=(note or "").strip()[:500],
        created_at=now_ms(),
    )
    await AccessStore.put_request(request)
    log.info("plugin_access.request_opened", {"id": request.id, "kind": kind, "plugin": plugin_key(plugin_type, plugin_id)})
    return request


async def _close_request(
    request: AccessRequest, status: str, actor: Optional[Principal], note: str = ""
) -> AccessRequest:
    request.status = status  # type: ignore[assignment]
    request.decided_at = now_ms()
    request.decided_by = actor.id if actor else None
    request.decided_by_name = actor.name if actor else None
    request.decision_note = (note or "")[:500]
    await AccessStore.put_request(request)
    return request


async def request_use(actor: Principal, plugin_type: str, plugin_id: str, note: str = "") -> AccessRequest:
    _check_type(plugin_type)
    if not enabled():
        raise AccessError(409, "插件权限没有启用")
    info = await resolve.describe(plugin_type, plugin_id)
    verdict = await decision(actor, plugin_type, plugin_id, info=info)
    if not verdict.visible:
        raise AccessError(404, "插件不存在或没有开放给你")
    if verdict.usable:
        raise AccessError(409, "你已经能使用这个插件")
    if verdict.reason == "review":
        raise AccessError(409, "所有者申请了共享这个插件，到审批清单里处理")
    state = await AccessStore.state()
    return await _open_request(
        actor, kind="use", plugin_type=plugin_type, plugin_id=plugin_id, plugin_name=info.name,
        rule=state.rules.get(plugin_key(plugin_type, plugin_id)), note=note,
    )


async def request_transfer(
    actor: Principal, plugin_type: str, plugin_id: str, target_user_id: str, note: str = ""
) -> AccessRequest:
    _check_type(plugin_type)
    if not enabled():
        raise AccessError(409, "插件权限没有启用")
    info = await resolve.describe(plugin_type, plugin_id)
    state = await AccessStore.state(fresh=True)
    verdict = await decision(actor, plugin_type, plugin_id, info=info, state=state)
    if not verdict.visible:
        raise AccessError(404, "插件不存在或没有开放给你")
    if verdict.reason == "review":
        raise AccessError(403, UNDER_REVIEW)
    if verdict.ownership != "personal" or not verdict.can_manage:
        raise AccessError(403, "只有个人插件的所有者和管理员能转移所有权")
    target = await get_user(target_user_id)
    if target is None or not target.active:
        raise AccessError(400, "接收人不存在或已停用")
    if target.id == verdict.owner_id:
        raise AccessError(400, "接收人已经是所有者")
    return await _open_request(
        actor, kind="transfer", plugin_type=plugin_type, plugin_id=plugin_id, plugin_name=info.name,
        rule=state.rules.get(plugin_key(plugin_type, plugin_id)), target=target, note=note,
    )


def _deciders(request: AccessRequest, actor: Principal) -> bool:
    if request.kind == "transfer":
        return actor.id == request.target_user_id
    return actor.is_admin


async def _seen_by(actor: Principal) -> Callable[[AccessRequest], bool]:
    """Which requests *actor* sees: theirs and the transfers offered to them; admins also the
    requests about the plugins they may see now (a share waiting for them included), and the
    ones they decided."""
    if not actor.is_admin:
        return lambda request: request.requester_id == actor.id or request.target_user_id == actor.id
    state = await AccessStore.state()
    owner_active = await owner_active_fn()
    reviewing = await AccessStore.reviewing()

    def seen(request: AccessRequest) -> bool:
        if actor.id in {request.requester_id, request.target_user_id, request.decided_by}:
            return True
        # About a plugin shared with nobody (a share withdrawn, a grant taken back): it stays
        # between its owner and whoever took part.
        return decide(
            state, actor, request.type, request.plugin_id, has_code=True, owner_active=owner_active,
            under_review=plugin_key(request.type, request.plugin_id) in reviewing,
        ).visible

    return seen


async def list_requests_for(actor: Principal, *, status: Optional[str] = None) -> list[dict[str, Any]]:
    """Members: theirs, and the transfers offered to them.  Admins: the requests they decide too."""
    seen = await _seen_by(actor)
    rules = (await AccessStore.state()).rules
    out = []
    for request in await AccessStore.list_requests():
        if not seen(request):
            continue
        if status == "pending" and request.status != "pending":
            continue
        if status == "done" and request.status == "pending":
            continue
        item = request.model_dump(mode="json")
        item["canDecide"] = request.status == "pending" and _deciders(request, actor)
        item["canCancel"] = request.status == "pending" and request.requester_id == actor.id
        if request.kind == "transfer":
            # The approvals list's 延续有效共享：N 条 — the shares the new owner takes over.
            rule = rules.get(plugin_key(request.type, request.plugin_id))
            item["sharesKept"] = sum(1 for grant in rule.grants if grant.level != "deny") if rule else 0
        out.append(item)
    out.sort(key=lambda item: (item["status"] != "pending", -int(item["created_at"] or 0)))
    return out


async def pending_count(actor: Principal) -> int:
    seen = await _seen_by(actor)
    return sum(
        1 for request in await AccessStore.list_requests()
        if request.status == "pending" and _deciders(request, actor) and seen(request)
    )


async def decide_request(actor: Principal, request_id: str, approve: bool, note: str = "") -> AccessRequest:
    request = await AccessStore.get_request(request_id)
    if request is None or (actor.is_admin and not (await _seen_by(actor))(request)):
        raise AccessError(404, "申请不存在")
    if request.status != "pending":
        raise AccessError(409, "申请已经处理过了")
    if not _deciders(request, actor):
        raise AccessError(403, "这条申请不由你处理")
    if not approve:
        return await _close_request(request, "rejected", actor, note)
    requester = await get_user(request.requester_id)
    if requester is None or not requester.active:
        return await _close_request(request, "invalid", actor, "申请人账号已停用或删除")
    key = plugin_key(request.type, request.plugin_id)
    stale = False

    if request.kind == "use":
        owner_active = await owner_active_fn()

        def change(draft: AccessState) -> str:
            rule = draft.rules.get(key)
            if rule_digest(rule) != request.snapshot_digest:
                return "stale"  # the owner or the grants changed since: what was asked is not what is there
            if rule is None:
                return "approved"  # everyone may use it already
            subject = GrantSubject(kind="user", id=request.requester_id)
            before = list(rule.grants)
            before_set = _grant_set(rule)
            for index, grant in enumerate(rule.grants):
                if grant.subject.key() == subject.key():
                    if grant.level == "view":
                        rule.grants[index] = Grant(subject=subject, level="use")
                    break  # a deny of the requester's own stays; the check below closes the request
            else:
                rule.grants.append(Grant(subject=subject, level="use"))
            verdict = decide(draft, requester, request.type, request.plugin_id, has_code=True, owner_active=owner_active)
            if not verdict.usable:
                # A deny (of a group the requester is in now) wins over the grant: approving would
                # say yes and change nothing.
                rule.grants = before
                return "blocked"
            now = now_ms()
            rule.suite_id = None  # set on its own: no longer follows its suite
            rule.updated_at = now
            rule.updated_by = actor.id
            if request.type == "component":
                _follow_suite(draft, request.plugin_id, before_set, rule.grants, now, actor.id)
            return "approved"

        outcome = await AccessStore.mutate(change)
        if outcome == "blocked":
            return await _close_request(
                request, "invalid", actor, "申请人仍被拒绝使用（例如所在用户组被设为不可用），批准不会生效",
            )
        stale = outcome == "stale"
    elif request.kind == "share":
        def change(draft: AccessState) -> bool:
            rule = draft.rules.get(key)
            if rule_digest(rule) != request.snapshot_digest:
                return False
            if rule is None:
                rule = draft.rules[key] = PluginRule(type=request.type, id=request.plugin_id, created_at=now_ms())
            state_groups = draft.groups
            rule.grants = [
                g for g in request.proposed_grants
                if g.subject.kind != "group" or g.subject.id in state_groups
            ]
            rule.updated_at = now_ms()
            rule.updated_by = actor.id
            return True

        stale = not await AccessStore.mutate(change)
    else:  # transfer: the colleague takes it over
        users = await list_users(fresh=True)

        def change(draft: AccessState) -> bool:
            rule = draft.rules.get(key)
            if rule is None or rule_digest(rule) != request.snapshot_digest or rule.owner_id != request.snapshot_owner_id:
                return False
            rule.owner_id = actor.id
            rule.grants = _live_grants(rule.grants, draft, users, drop_user=actor.id)
            rule.updated_at = now_ms()
            rule.updated_by = actor.id
            return True

        stale = not await AccessStore.mutate(change)
        if not stale:
            for other in await AccessStore.list_requests():
                if (
                    other.id != request.id and other.status == "pending" and other.type == request.type
                    and other.plugin_id == request.plugin_id and other.kind in {"share", "transfer"}
                ):
                    await _close_request(other, "invalid", None, "插件已转移给新的所有者")
    if stale:
        return await _close_request(request, "invalid", actor, "插件的所有者或授权在申请之后变了")
    return await _close_request(request, "approved", actor, note)


def _live_grants(
    grants: list[Grant], state: AccessState, users: dict[str, Principal], *, drop_user: Optional[str] = None
) -> list[Grant]:
    """Grants still pointing at an enabled group or an active account (requirement 4.3)."""
    live = []
    for grant in grants:
        subject = grant.subject
        if subject.kind == "group":
            group = state.groups.get(subject.id)
            if group is None or group.disabled:
                continue
        elif subject.kind == "user":
            if subject.id == drop_user:
                continue
            user = users.get(subject.id)
            if user is None or not user.active:
                continue
        live.append(grant)
    return live


async def cancel_request(actor: Principal, request_id: str) -> AccessRequest:
    request = await AccessStore.get_request(request_id)
    if request is None or (request.requester_id != actor.id and not (actor.is_admin and (await _seen_by(actor))(request))):
        raise AccessError(404, "申请不存在")
    if request.status != "pending":
        raise AccessError(409, "申请已经处理过了")
    return await _close_request(request, "cancelled", actor)


# ---------------------------------------------------------------------------
# A user leaving
# ---------------------------------------------------------------------------


async def owned_by(actor: Principal, user_id: str) -> dict[str, Any]:
    """The personal plugins a user owns: by name the ones *actor* may see, the others only counted.

    An admin handing over a leaving colleague's plugins moves them all, but a
    plugin the colleague shared with nobody stays out of the admin's sight.
    """
    state = await AccessStore.state(fresh=True)
    owner_active = await owner_active_fn()
    reviewing = await _reviewing_for(actor)
    out = []
    hidden_count = 0
    for rule in state.rules.values():
        if rule.owner_id != user_id:
            continue
        if not decide(
            state, actor, rule.type, rule.id, has_code=True, owner_active=owner_active,
            under_review=plugin_key(rule.type, rule.id) in reviewing,
        ).visible:
            hidden_count += 1
            continue
        info = await resolve.describe(rule.type, rule.id)
        out.append({"type": rule.type, "id": rule.id, "name": info.name})
    out.sort(key=lambda item: (item["type"], item["name"]))
    return {"plugins": out, "hiddenCount": hidden_count}


async def handoff(actor: Principal, user_id: str, to_user_id: str) -> dict[str, Any]:
    """Hand everything *user_id* owns to *to_user_id*, before the account is deleted or disabled.

    The plugins keep their sharing; the leaving user leaves their groups and
    loses their own grants; their pending requests lapse (requirement 4.3).
    """
    _require_admin(actor)
    if not enabled():
        return {"moved": 0}
    if user_id == to_user_id:
        raise AccessError(400, "接收人不能是要删除的账号")
    target = await get_user(to_user_id)
    if target is None or not target.active:
        raise AccessError(400, "接收人不存在或已停用")
    users = await list_users(fresh=True)
    moved: list[str] = []

    def change(draft: AccessState) -> None:
        now = now_ms()
        for key, rule in draft.rules.items():
            if rule.owner_id == user_id:
                rule.owner_id = to_user_id
                rule.grants = _live_grants(rule.grants, draft, users, drop_user=to_user_id)
                rule.updated_at = now
                rule.updated_by = actor.id
                moved.append(key)
            before = len(rule.grants)
            rule.grants = [g for g in rule.grants if not (g.subject.kind == "user" and g.subject.id == user_id)]
            if len(rule.grants) != before:
                rule.updated_at = now
        for group in draft.groups.values():
            if user_id in group.members:
                group.members = [m for m in group.members if m != user_id]
                group.updated_at = now

    await AccessStore.mutate(change)
    moved_set = set(moved)
    for request in await AccessStore.list_requests():
        if request.status != "pending":
            continue
        if (
            request.requester_id == user_id
            or request.target_user_id == user_id
            or plugin_key(request.type, request.plugin_id) in moved_set and request.kind in {"share", "transfer"}
        ):
            await _close_request(request, "invalid", actor, "账号已删除或停用，插件已移交")
    log.info("plugin_access.handoff", {"from": user_id, "to": to_user_id, "moved": len(moved), "by": actor.id})
    return {"moved": len(moved)}


# ---------------------------------------------------------------------------
# Listings
# ---------------------------------------------------------------------------


async def my_pending_use(principal: Principal) -> frozenset[str]:
    """The plugins *principal* asked to use and is waiting for (已申请)."""
    return frozenset(
        plugin_key(request.type, request.plugin_id)
        for request in await AccessStore.list_requests()
        if request.status == "pending" and request.kind == "use" and request.requester_id == principal.id
    )


async def summary(principal: Principal, plugin_type: str, plugin_id: str, *, has_code: bool,
                  state: Optional[AccessState] = None, users: Optional[dict[str, Principal]] = None,
                  owner_active: Optional[Callable[[str], bool]] = None,
                  requested: Optional[frozenset[str]] = None) -> dict[str, Any]:
    """What a list row shows: the user's level, the owner, and (to managers) who may use it.

    *requested*: the user's pending use requests (:func:`my_pending_use`), when
    a list asks for many rows at once.
    """
    state = state or await AccessStore.state()
    users = users if users is not None else await list_users()
    owner_active = owner_active or await owner_active_fn()
    verdict = decide(
        state, principal, plugin_type, plugin_id, has_code=has_code, owner_active=owner_active,
        under_review=plugin_key(plugin_type, plugin_id) in await _reviewing_for(principal),
    )
    rule = state.rules.get(plugin_key(plugin_type, plugin_id))
    owner = users.get(verdict.owner_id) if verdict.owner_id and verdict.ownership == "personal" else None
    item: dict[str, Any] = {
        "level": verdict.level,
        "ownership": verdict.ownership,
        "ownerName": owner.name if owner else None,
        "isOwner": verdict.reason == "owner",
        "canManage": verdict.can_manage,
        "canEdit": verdict.editable,
        "hasCode": has_code,
        "source": _source_label(verdict, principal, rule, state),
    }
    if verdict.level == "view" and not verdict.can_manage:
        if requested is None:
            requested = await my_pending_use(principal)
        item["requested"] = plugin_key(plugin_type, plugin_id) in requested
    if verdict.can_manage:
        if rule is None:
            item["scope"] = [{"label": "全员", "level": "use", "kind": "all"}]
        else:
            item["scope"] = [
                {"label": _subject_label(g.subject, state, users), "level": g.level, "kind": g.subject.kind,
                 "id": g.subject.id, "inactive": _subject_inactive(g.subject, state, users)}
                for g in rule.grants
            ]
    return item
