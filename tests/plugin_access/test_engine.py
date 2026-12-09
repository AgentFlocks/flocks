"""What one user may do with one plugin (flocks.plugin_access.engine.decide).

Case list (编号 | 场景):
  E1 a plugin without a rule: members use it, admins manage it
  E2 a personal plugin: the owner edits it, others see nothing, admins
     included while it is shared with nobody; shared, an admin manages it but
     has it in conversations only when it is shared with them
  E3 deny over every positive grant; admins and the owner are never denied
  E4 edit for members only on skills and agents without code, never official
  E5 discovery: a member sees an official plugin opened to others (view);
     never someone else's personal plugin; off with the setting
  E6 a personal plugin whose owner was disabled is official (admins manage it)
  E7 groups: a disabled group grants nothing
  E8 admins and a colleague's personal plugin: shared with nobody (another
     admin's own too, or kept only by a deny) it stays out of their sight;
     shared with anyone (a group, even a disabled one; a colleague; everyone)
     they manage it; while its owner's share waits they may look, nothing more
  E9 system roles: 普通成员角色 reaches every member and no admin, 管理员角色
     only the admins; a deny on the member role hides it from members, never
     from admins; a personal plugin shared with the admin role is in the
     admins' conversations; best_source names the grant a level comes from
"""

from __future__ import annotations

from flocks.plugin_access.engine import active_groups_of, best_source, decide
from flocks.plugin_access.models import AccessSettings, AccessState, Grant, GrantSubject, PluginRule, UserGroup
from flocks.plugin_access.users import Principal

ADMIN = Principal("u-admin", "admin", "admin")
ADMIN2 = Principal("u-admin2", "admin2", "admin")
ALICE = Principal("u-alice", "alice", "member")
BOB = Principal("u-bob", "bob", "member")
ACTIVE = {"u-admin", "u-admin2", "u-alice", "u-bob"}


def _active(user_id: str) -> bool:
    return user_id in ACTIVE


def _grant(kind: str, level: str, subject_id: str = "") -> Grant:
    return Grant(subject=GrantSubject(kind=kind, id=subject_id), level=level)


def _state(*rules: PluginRule, groups: dict | None = None, settings: AccessSettings | None = None) -> AccessState:
    return AccessState(
        rules={f"{r.type}:{r.id}": r for r in rules},
        groups=groups or {},
        settings=settings or AccessSettings(),
    )


def _decide(state, who, plugin_type="skill", plugin_id="s", *, has_code=False):
    return decide(state, who, plugin_type, plugin_id, has_code=has_code, owner_active=_active)


def test_e1_no_rule_members_use_admins_manage():
    state = _state()
    member = _decide(state, ALICE)
    assert (member.level, member.runtime, member.can_manage, member.ownership) == ("use", True, False, "official")
    admin = _decide(state, ADMIN)
    assert (admin.level, admin.can_manage, admin.runtime) == ("edit", True, True)
    assert _decide(state, None).level == "edit"  # work no user started


def test_e2_personal_plugin():
    state = _state(PluginRule(type="skill", id="s", owner_id="u-alice"))
    owner = _decide(state, ALICE)
    assert (owner.level, owner.ownership, owner.reason, owner.can_manage) == ("edit", "personal", "owner", True)
    other = _decide(state, BOB)
    assert other.level == "none" and not other.visible
    admin = _decide(state, ADMIN)
    assert (admin.level, admin.can_manage, admin.runtime, admin.reason) == ("none", False, False, "private")
    to_bob = _state(PluginRule(type="skill", id="s", owner_id="u-alice", grants=[_grant("user", "use", "u-bob")]))
    assert (_decide(to_bob, ADMIN).level, _decide(to_bob, ADMIN).can_manage, _decide(to_bob, ADMIN).runtime) == (
        "edit", True, False,
    )
    shared = _state(PluginRule(type="skill", id="s", owner_id="u-alice", grants=[_grant("all", "use")]))
    assert _decide(shared, ADMIN).runtime is True
    assert _decide(shared, BOB).level == "use"


def test_e3_deny_wins_but_not_over_admins_or_owner():
    rule = PluginRule(type="skill", id="s", owner_id="u-alice", grants=[
        _grant("all", "use"), _grant("user", "deny", "u-bob"), _grant("user", "deny", "u-alice"),
    ])
    state = _state(rule)
    assert _decide(state, BOB).level == "none"
    assert _decide(state, ALICE).level == "edit"
    official = _state(PluginRule(type="tool", id="t", grants=[_grant("all", "use"), _grant("user", "deny", "u-admin")]))
    assert _decide(official, ADMIN, "tool", "t").level == "edit"


def test_e4_edit_only_on_skills_and_agents_without_code():
    def personal(plugin_type):
        return _state(PluginRule(type=plugin_type, id="p", owner_id="u-alice", grants=[_grant("user", "edit", "u-bob")]))

    assert _decide(personal("skill"), BOB, "skill", "p").level == "edit"
    assert _decide(personal("agent"), BOB, "agent", "p").level == "edit"
    assert _decide(personal("skill"), BOB, "skill", "p", has_code=True).level == "use"
    for plugin_type in ("workflow", "tool", "device", "webui", "component"):
        assert _decide(personal(plugin_type), BOB, plugin_type, "p").level == "use", plugin_type
    official = _state(PluginRule(type="skill", id="p", grants=[_grant("user", "edit", "u-bob")]))
    assert _decide(official, BOB, "skill", "p").level == "use"


def test_e5_discovery():
    groups = {"g1": UserGroup(id="g1", name="soc", members=["u-alice"])}
    rule = PluginRule(type="device", id="edr", grants=[_grant("group", "use", "g1")])
    state = _state(rule, groups=groups)
    assert _decide(state, ALICE, "device", "edr").level == "use"
    seen = _decide(state, BOB, "device", "edr")
    assert (seen.level, seen.reason, seen.runtime) == ("view", "discover", False)
    hidden = _state(rule, groups=groups, settings=AccessSettings(members_can_discover=False))
    assert _decide(hidden, BOB, "device", "edr").level == "none"
    personal = _state(PluginRule(type="skill", id="s", owner_id="u-alice", grants=[_grant("user", "use", "u-admin")]))
    assert _decide(personal, BOB).level == "none"
    closed = _state(PluginRule(type="tool", id="t"))
    assert _decide(closed, BOB, "tool", "t").level == "none"  # opened to nobody: nothing to discover


def test_e6_owner_disabled_makes_it_official():
    state = _state(PluginRule(type="skill", id="s", owner_id="u-gone", grants=[_grant("user", "use", "u-bob")]))
    verdict = _decide(state, BOB)
    assert (verdict.ownership, verdict.owner_id, verdict.level) == ("official", None, "use")
    assert _decide(state, ADMIN).can_manage is True
    # Official now: discoverable like any official plugin opened to someone.
    assert _decide(state, ALICE).level == "view"


def test_e7_disabled_group_grants_nothing():
    groups = {"g1": UserGroup(id="g1", name="soc", members=["u-bob"], disabled=True)}
    state = _state(PluginRule(type="tool", id="t", grants=[_grant("group", "use", "g1")]), groups=groups,
                   settings=AccessSettings(members_can_discover=False))
    assert _decide(state, BOB, "tool", "t").level == "none"


def test_e8_admins_see_a_colleagues_plugin_once_it_is_shared():
    private = _state(PluginRule(type="skill", id="s", owner_id="u-alice"))
    assert _decide(private, ADMIN).level == "none"
    mine = _state(PluginRule(type="tool", id="t", owner_id="u-admin"))
    assert _decide(mine, ADMIN, "tool", "t").reason == "owner"
    assert _decide(mine, ADMIN2, "tool", "t").level == "none"  # another admin's own plugin too
    # A deny an admin set while it was shared opens it to nobody.
    deny_only = _state(PluginRule(type="skill", id="s", owner_id="u-alice", grants=[_grant("user", "deny", "u-bob")]))
    assert _decide(deny_only, ADMIN).level == "none"
    groups = {"g1": UserGroup(id="g1", name="soc", members=["u-bob"], disabled=True)}
    for grants, runtime in (
        ([_grant("group", "use", "g1")], False),  # a disabled group: shared all the same
        ([_grant("user", "view", "u-bob")], False),
        ([_grant("all", "use")], True),
        ([_grant("user", "use", "u-admin")], True),
    ):
        state = _state(PluginRule(type="skill", id="s", owner_id="u-alice", grants=grants), groups=groups)
        verdict = _decide(state, ADMIN)
        assert (verdict.level, verdict.can_manage, verdict.runtime) == ("edit", True, runtime), grants
    # The owner asked to share it: the admin deciding may look at it, not change, run or hand it out.
    review = decide(private, ADMIN, "skill", "s", has_code=False, owner_active=_active, under_review=True)
    assert (review.level, review.can_manage, review.runtime, review.reason) == ("view", False, False, "review")
    assert decide(private, BOB, "skill", "s", has_code=False, owner_active=_active, under_review=True).level == "none"
    # Its owner disabled, it is official: admins take it over.
    gone = _state(PluginRule(type="skill", id="s", owner_id="u-gone"))
    assert (_decide(gone, ADMIN).level, _decide(gone, ADMIN).can_manage) == ("edit", True)


def test_e9_system_roles():
    members = _state(PluginRule(type="skill", id="s", grants=[_grant("role", "use", "member")]))
    assert _decide(members, ALICE).level == "use"
    assert _decide(members, BOB).usable
    # Admins manage it whatever the grants say; the member role is not theirs.
    admin = _decide(members, ADMIN)
    assert (admin.level, admin.can_manage) == ("edit", True)

    hidden = _state(PluginRule(type="skill", id="s", grants=[_grant("all", "use"), _grant("role", "deny", "member")]))
    assert _decide(hidden, ALICE).level == "none"
    assert _decide(hidden, ADMIN).visible

    # A colleague's plugin shared with the admin role: the admins have it in their conversations.
    to_admins = _state(PluginRule(type="skill", id="s", owner_id="u-alice", grants=[_grant("role", "use", "admin")]))
    shared = _decide(to_admins, ADMIN)
    assert (shared.can_manage, shared.runtime) == (True, True)
    assert _decide(to_admins, BOB).level == "none"

    groups = {"g1": UserGroup(id="g1", name="soc", members=["u-bob"])}
    rule = PluginRule(type="skill", id="s", grants=[
        _grant("all", "view"), _grant("group", "use", "g1"), _grant("role", "use", "member"),
    ])
    state = _state(rule, groups=groups)
    # The first grant giving the level, in the rule's order.
    assert best_source(rule, "u-bob", active_groups_of(state, "u-bob"), False, "use").kind == "group"
    assert best_source(rule, "u-alice", active_groups_of(state, "u-alice"), False, "use").kind == "role"
    assert best_source(rule, "u-alice", set(), False, "edit") is None
