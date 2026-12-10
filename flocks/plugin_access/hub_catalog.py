"""The plugin rules in the hub's catalog (插件广场).

Each row carries what the signed-in user may do with the plugin (``access``:
the user's level, ownership, owner and, to those who manage it, who may use
it).  The catalog narrows to levels, to an ownership and (admins) to one
subject -- everyone, a group, or plugins opened to nobody -- and sorts by
state or by level.  Personal plugins (created on the pages or through Rex,
never installed from the hub) are rows too, with ``source`` ``local``.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from flocks.hub.models import HubCatalogEntry
from flocks.plugin_access import resolve, service
from flocks.plugin_access.engine import active_groups_of, match, subject_level
from flocks.plugin_access.models import ROLE_IDS, EDITABLE_BY_OTHERS, AccessState, GrantSubject, PluginRule, plugin_key
from flocks.plugin_access.store import AccessStore
from flocks.plugin_access.users import Principal, enabled, list_users

LOCAL_SOURCE = "local"
_LOCAL_TYPES = ("skill", "agent", "workflow", "tool", "device")
#: The order of the state column (requirement 3.1): installed, installable, updatable, incomplete.
_STATE_ORDER = {"installed": 0, "available": 1, "updateAvailable": 2, "partial": 3}
_LEVEL_ORDER = {"deny": 0, "none": 0, "view": 1, "use": 2, "edit": 3}


def _runtime_ids(state: AccessState) -> dict[tuple[str, str], str]:
    """Hub id -> runtime id, for the plugins whose rule is kept under another name."""
    return {(rule.type, rule.hub_id): rule.id for rule in state.rules.values() if rule.hub_id}


def parse_subject(value: Optional[str]) -> Optional[str | GrantSubject]:
    """``all``, ``role:<admin|member>``, ``group:<id>`` or ``none`` (opened to nobody); anything else: no subject filter."""
    value = (value or "").strip()
    if value == "all":
        return GrantSubject(kind="all", id="")
    if value.startswith("role:") and value[len("role:"):] in ROLE_IDS:
        return GrantSubject(kind="role", id=value[len("role:"):])
    if value.startswith("group:") and len(value) > len("group:"):
        return GrantSubject(kind="group", id=value[len("group:"):])
    if value == "none":
        return "none"
    return None


def _shown_level(item: dict[str, Any], principal: Principal, rule: Optional[PluginRule], state: AccessState) -> str:
    """The level the hub's 权限 row files a plugin under.

    A member's is their own.  An admin manages every plugin they see, so their
    own level says nothing; the row files a plugin under what the grants give
    them as a user (the v0.5 prototype): their own personal plugins are
    可编辑, an official plugin no grant reaches them on is 可使用 (no one edits
    official plugins), a colleague's shared plugin no grant reaches them on is
    可见.
    """
    if not principal.is_admin:
        return item["level"]
    if item.get("isOwner"):
        return "edit"
    denied_ignored, level = match(rule, principal.id, active_groups_of(state, principal.id), True)
    del denied_ignored  # denials never apply to admins
    if item.get("ownership") == "official":
        if level in {"none", "edit"}:
            return "use"
        return level
    return level if level != "none" else "view"


def _subject_keys(rule: Optional[PluginRule]) -> list[str]:
    """The 授权对象 a plugin counts under: each subject it names, or ``none`` when it is opened to nobody."""
    if rule is None:
        return ["all"]
    keys = [grant.subject.key() for grant in rule.grants]
    if not any(grant.level != "deny" for grant in rule.grants):
        keys.append("none")
    return keys


def _subject_filter_level(rule: Optional[PluginRule], subject: str | GrantSubject) -> Optional[str]:
    """The level the subject has on the plugin; None when the plugin is not granted to it."""
    if subject == "none":
        if rule is not None and not any(grant.level != "deny" for grant in rule.grants):
            return "none"
        return None
    assert isinstance(subject, GrantSubject)
    if subject.kind == "all" and rule is None:
        return "use"  # a plugin without a rule is everyone's
    return subject_level(rule, subject)


async def _has_code(entry: HubCatalogEntry, runtime_id: str) -> bool:
    if entry.type not in EDITABLE_BY_OTHERS and entry.type != "workflow":
        return True
    if entry.state == "available":
        return False  # nothing on disk yet; nobody edits it before it is installed
    return (await resolve.describe(entry.type, runtime_id)).has_code


async def _exists(rule: PluginRule) -> Optional[resolve.PluginInfo]:
    info = await resolve.describe(rule.type, rule.id)
    if rule.type == "skill":
        return info if rule.id in await resolve.skill_index() else None
    if rule.type == "agent":
        if rule.id in resolve.agent_index() or rule.id in await resolve.storage_agent_names():
            return info
        return None
    return info if info.path else None


async def _description(plugin_type: str, plugin_id: str) -> str:
    try:
        if plugin_type == "skill":
            from flocks.skill.skill import Skill

            skill = await Skill.get(plugin_id)
            return str(getattr(skill, "description", "") or "")
        if plugin_type == "agent":
            from flocks.agent.registry import Agent

            agent = await Agent.get(plugin_id)
            return str(getattr(agent, "description_cn", None) or getattr(agent, "description", "") or "")
    except Exception:
        return ""
    return ""


async def local_entries(principal: Optional[Principal], catalog: Iterable[HubCatalogEntry]) -> list[HubCatalogEntry]:
    """The personal plugins *principal* may see that the catalog does not list already."""
    if not enabled() or principal is None:
        return []
    state = await AccessStore.state()
    owner_active = await service.owner_active_fn()
    users = await list_users()
    listed = {(entry.type, entry.id) for entry in catalog}
    hidden = await service.hidden(principal)
    out: list[HubCatalogEntry] = []
    for rule in state.rules.values():
        if rule.type not in _LOCAL_TYPES or not rule.owner_id or not owner_active(rule.owner_id):
            continue
        if (rule.type, rule.id) in listed or (rule.hub_id and (rule.type, rule.hub_id) in listed):
            continue
        if (rule.type, rule.id) in hidden:
            continue
        info = await _exists(rule)
        if info is None:
            continue  # deleted behind the pages' back: nothing to show
        out.append(HubCatalogEntry(
            id=rule.id,
            type=rule.type,
            name=info.name,
            description=await _description(rule.type, rule.id),
            # Its owner is its author: a colleague's name finds what they made.
            author=owner.name if (owner := users.get(rule.owner_id)) else None,
            category="personal",
            trust="local",
            riskLevel=info.risk,
            state="installed",
            source=LOCAL_SOURCE,
            manifestPath="",
            installPath=info.path,
        ))
    out.sort(key=lambda entry: (entry.type, entry.name.lower()))
    return out


async def annotate(
    entries: list[HubCatalogEntry],
    principal: Optional[Principal],
    *,
    levels: Optional[list[str]] = None,
    ownership: Optional[list[str]] = None,
    subject: Optional[str] = None,
    level_counts: Optional[dict[str, int]] = None,
    subject_counts: Optional[dict[str, int]] = None,
    ownership_counts: Optional[dict[str, int]] = None,
) -> list[HubCatalogEntry]:
    """*entries* with each one's ``access``, narrowed to the levels, ownership and subject asked for.

    Levels match the user's own level (an admin's as :func:`_shown_level`
    files it); an admin who picked a subject matches that subject's level
    instead (requirement 3.1). The counts, when asked for, are each the hub's
    row counts under every access filter but that row's own (the v0.5
    prototype): *level_counts* how many entries sit at each level (the 权限
    row), *subject_counts* (admins) how many name each subject (授权对象),
    *ownership_counts* how many are official or personal (归属).
    """
    if not enabled() or principal is None:
        return entries
    state = await AccessStore.state()
    users = await list_users()
    owner_active = await service.owner_active_fn()
    runtime = _runtime_ids(state)
    wanted_subject = parse_subject(subject) if principal.is_admin else None
    requested = await service.my_pending_use(principal)
    out: list[HubCatalogEntry] = []
    for entry in entries:
        runtime_id = entry.id if entry.source == LOCAL_SOURCE else runtime.get((entry.type, entry.id), entry.id)
        item: dict[str, Any] = await service.summary(
            principal, entry.type, runtime_id, has_code=await _has_code(entry, runtime_id),
            state=state, users=users, owner_active=owner_active, requested=requested,
        )
        if runtime_id != entry.id:
            item["runtimeId"] = runtime_id
        rule = state.rules.get(plugin_key(entry.type, runtime_id))
        level = _shown_level(item, principal, rule, state)
        if principal.is_admin:
            item["shownLevel"] = level
            item["grantRank"] = _grant_rank(rule, state)
        owned_ok = not ownership or item["ownership"] in ownership
        subject_ok = True
        if wanted_subject is not None:
            subject_lvl = _subject_filter_level(rule, wanted_subject)
            subject_ok = subject_lvl is not None
            if subject_ok:
                item["subjectLevel"] = subject_lvl
            level = subject_lvl or "none"
        level_ok = not levels or level in levels
        if ownership_counts is not None and subject_ok and level_ok:
            ownership_counts[item["ownership"]] = ownership_counts.get(item["ownership"], 0) + 1
        if subject_counts is not None and principal.is_admin and owned_ok and level_ok:
            for key in dict.fromkeys(_subject_keys(rule)):
                subject_counts[key] = subject_counts.get(key, 0) + 1
        if level_counts is not None and owned_ok and subject_ok:
            level_counts[level] = level_counts.get(level, 0) + 1
        if owned_ok and subject_ok and level_ok:
            out.append(entry.model_copy(update={"access": item}))
    return out


def _grant_rank(rule: Optional[PluginRule], state: AccessState) -> int:
    """An admin's 授权范围 sort key: the highest level the plugin is opened at, then how many grants open it.

    Grants to disabled groups give nothing and do not count.
    """
    if rule is None:
        return _LEVEL_ORDER["use"] * 10 + 1  # everyone's, as every plugin without a rule
    best = 0
    positive = 0
    for grant in rule.grants:
        if grant.level == "deny":
            continue
        if grant.subject.kind == "group":
            group = state.groups.get(grant.subject.id)
            if group is None or group.disabled:
                continue
        best = max(best, _LEVEL_ORDER[grant.level])
        positive += 1
    return best * 10 + min(positive, 9)


def sort_entries(entries: list[HubCatalogEntry], sort: Optional[str], order: Optional[str]) -> list[HubCatalogEntry]:
    """By state (installed, installable, updatable, incomplete) or by level; stable, so ties keep their order."""
    if sort not in {"state", "level"}:
        return entries
    reverse = order == "desc"

    def key(entry: HubCatalogEntry) -> int:
        if sort == "state":
            return _STATE_ORDER.get(entry.state, len(_STATE_ORDER))
        access = entry.access or {}
        if access.get("subjectLevel"):
            return _LEVEL_ORDER.get(str(access["subjectLevel"]), 0)
        if "grantRank" in access:
            return int(access["grantRank"])  # an admin sorts 授权范围 by how open each plugin is
        return _LEVEL_ORDER.get(str(access.get("level") or "none"), 0)

    return sorted(entries, key=key, reverse=reverse)
