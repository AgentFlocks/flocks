"""What one user may do with one plugin.

The order (requirement 5.1):

1. the plugin's owner may do everything with it;
2. admins see and manage every official plugin and every personal plugin its
   owner shared with anyone, and are never denied there; a colleague's
   personal plugin shared with nobody stays the colleague's own (an admin
   only looks at it while its owner's request to share it waits for them);
   admins use a colleague's personal plugin in their own conversations only
   when it is shared with them (those would otherwise fill up with everyone's
   plugins);
3. a ``deny`` grant matching the user hides the plugin and stops its use,
   whatever else matches;
4. otherwise the highest matching grant counts; a plugin without a rule may
   be used by everyone (what every plugin allowed before rules existed);
5. members never edit official plugins, nor content that runs code unless
   it is theirs (workflows, tools, devices, pages, suites, skills with
   scripts): ``edit`` counts as ``use`` there;
6. with discovery on, a member sees (greyed out) an official plugin opened
   to others but not to them, and may ask to use it.

A plugin is personal while it has an active owner (whoever created it on a
page or through Rex, or received it); every other plugin is official:
installed from the hub, shipped, or older than the rules.  A personal plugin
whose owner was disabled is official (admins manage it) until handed over.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Callable, Optional

from flocks.plugin_access.models import EDITABLE_BY_OTHERS, LEVEL_RANK, AccessState, GrantSubject, PluginRule, plugin_key
from flocks.plugin_access.users import UNATTENDED_ID, Principal


@dataclass(frozen=True)
class Decision:
    level: str  # none | view | use | edit
    ownership: str  # official | personal
    owner_id: Optional[str]
    #: May change who can use it, hand it over, delete it.
    can_manage: bool
    #: Offered in the user's own conversations (Rex prompt, tools, delegation).
    runtime: bool
    reason: str

    @property
    def visible(self) -> bool:
        return self.level != "none"

    @property
    def usable(self) -> bool:
        return LEVEL_RANK[self.level] >= LEVEL_RANK["use"]

    @property
    def editable(self) -> bool:
        return self.level == "edit"


def active_groups_of(state: AccessState, user_id: str) -> set[str]:
    return {gid for gid, group in state.groups.items() if not group.disabled and user_id in group.members}


def subject_matches(subject: GrantSubject, user_id: str, groups: set[str], is_admin: bool = False) -> bool:
    if subject.kind == "all":
        return True
    if subject.kind == "role":
        return subject.id == ("admin" if is_admin else "member")
    if subject.kind == "group":
        return subject.id in groups
    return subject.kind == "user" and subject.id == user_id


def ownership_of(rule: Optional[PluginRule], *, owner_active: Callable[[str], bool]) -> tuple[str, Optional[str]]:
    owner = rule.owner_id if rule is not None else None
    if owner and owner_active(owner):
        # A user's own plugin, wherever it was saved (the project's plugins
        # directory holds shipped content and what users save there).
        return "personal", owner
    return "official", None


def has_positive_grant(rule: Optional[PluginRule]) -> bool:
    return rule is not None and any(grant.level != "deny" for grant in rule.grants)


def shared_by_owner(rule: Optional[PluginRule]) -> bool:
    """The owner opened their plugin to someone (everyone, a group, a colleague) --
    whether or not that group or colleague is still active."""
    return rule is not None and any(
        grant.level != "deny" and not (grant.subject.kind == "user" and grant.subject.id == rule.owner_id)
        for grant in rule.grants
    )


def match(rule: Optional[PluginRule], user_id: str, groups: set[str], is_admin: bool = False) -> tuple[bool, str]:
    """(denied, best positive level) of the grants matching the user.

    A scheduled task's run nobody is recorded for (UNATTENDED_ID) is no
    account: of the positive grants only 全员's reach it, while one hiding the
    plugin from members (a 「不可见」 for the member role) hides it from the run too.
    """
    if rule is None:
        return False, "none"
    nobody = user_id == UNATTENDED_ID
    denied = False
    best = "none"
    for grant in rule.grants:
        if not subject_matches(grant.subject, user_id, groups, is_admin):
            continue
        if grant.level == "deny":
            denied = True
        elif nobody and grant.subject.kind != "all":
            continue
        elif LEVEL_RANK[grant.level] > LEVEL_RANK[best]:
            best = grant.level
    return denied, best


def best_source(rule: Optional[PluginRule], user_id: str, groups: set[str], is_admin: bool, level: str) -> Optional[GrantSubject]:
    """The first grant (in the rule's order) giving the user *level*: where their level comes from."""
    if rule is None:
        return None
    for grant in rule.grants:
        if grant.level == level and subject_matches(grant.subject, user_id, groups, is_admin):
            return grant.subject
    return None


def decide(
    state: AccessState,
    principal: Optional[Principal],
    plugin_type: str,
    plugin_id: str,
    *,
    has_code: bool,
    owner_active: Callable[[str], bool],
    under_review: bool = False,
) -> Decision:
    """*under_review*: the owner asked to share the plugin and an admin has yet to decide."""
    rule = state.rules.get(plugin_key(plugin_type, plugin_id))
    ownership, owner = ownership_of(rule, owner_active=owner_active)
    if principal is None:
        # Work no user started (start-up, the system's own jobs).
        return Decision("edit", ownership, owner, True, True, "system")
    if ownership == "personal" and principal.id == owner:
        return Decision("edit", ownership, owner, True, True, "owner")
    groups = active_groups_of(state, principal.id)
    denied, best = match(rule, principal.id, groups, principal.is_admin)
    if principal.is_admin:
        if ownership == "personal":
            if not shared_by_owner(rule):
                if under_review:
                    # The owner asked to share it: the admin deciding may look first.
                    return Decision("view", ownership, owner, False, False, "review")
                return Decision("none", ownership, owner, False, False, "private")
            granted = not denied and LEVEL_RANK[best] >= LEVEL_RANK["use"]
            return Decision("edit", ownership, owner, True, granted, "admin")
        return Decision("edit", ownership, owner, True, True, "admin")
    if denied:
        return Decision("none", ownership, owner, False, False, "deny")
    if rule is None:
        level, reason = "use", "default"
    else:
        level, reason = best, ("grant" if best != "none" else "closed")
    if level == "edit" and (ownership == "official" or has_code or plugin_type not in EDITABLE_BY_OTHERS):
        level = "use"
    if (
        level == "none"
        and ownership != "personal"
        and state.settings.members_can_discover
        and has_positive_grant(rule)
    ):
        level, reason = "view", "discover"
    return Decision(level, ownership, owner, False, LEVEL_RANK[level] >= LEVEL_RANK["use"], reason)


def subject_level(rule: Optional[PluginRule], subject: GrantSubject) -> Optional[str]:
    """The level a rule gives exactly this subject (None: no grant for it)."""
    if rule is None:
        return None
    key = subject.key()
    for grant in rule.grants:
        if grant.subject.key() == key:
            return grant.level
    return None


def rule_digest(rule: Optional[PluginRule]) -> str:
    """What a request was asked against: the owner and the grants."""
    if rule is None:
        payload: dict = {"owner": None, "grants": None}
    else:
        payload = {
            "owner": rule.owner_id,
            "grants": sorted((g.subject.key(), g.level) for g in rule.grants),
        }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
