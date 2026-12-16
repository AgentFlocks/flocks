"""Sharing, requests, groups and hand-overs (flocks.plugin_access.service), on a real store.

Case list (编号 | 场景):
  S1 an owner shares with a group at once; sharing with everyone waits for an
     admin, who approves it; a share decided after the rule changed lapses
  S2 a member asks to use a plugin they can see (the row then says 已申请);
     the admin's approval opens it to them; one cannot ask for what one may
     use already
  S3 a transfer is accepted by the colleague it is offered to: they own it,
     the old owner keeps nothing, pending shares lapse; the list says how
     many shares go with it (延续有效共享)
  S4 batch grants only raise; deny overrides; a group grant on a plugin with
     no rule keeps it open to everyone else; members may not batch
  S5 deleting an account hands its plugins over and takes it out of groups
  S6 a plugin created on a page replaces a leftover rule under its name; a
     rename carries the rule; a deleted plugin's requests lapse
  S7 members never share with deny, nor open edit on workflows or official
     plugins; an admin installing from the hub may start a plugin closed
  S8 admins and a colleague's plugin shared with nobody: not listed, not
     found when asked for (sharing dialog, 谁能用, preview, transfer), skipped
     by a batch, left out of a group's list when only a deny is left; while
     its owner's share waits the admin looks (view) and decides it, without
     asking to use it; a hand-over names only what the admin may see; a
     transfer between two colleagues stays theirs
  S9 requests about a colleague's plugin an admin may not see stay out of
     the admin's list and cannot be decided by them
  S10 a row's 谁能用 marks a grant to a disabled group as paused
  S11 system roles: an admin opens a plugin to the member role; an unknown
     role is refused; a member sharing their plugin with the member role
     waits for an admin like sharing with everyone; the sharing view counts
     the enabled accounts each grant reaches
  S12 我的权限 names where a member's level comes from: their own plugin, the
     default 全员, a role, a group, a direct grant
  S13 a batch in 覆盖 mode sets the level even when it lowers it; 仅追加 keeps
     the higher one
"""

from __future__ import annotations

import pytest

from flocks.plugin_access import service
from flocks.plugin_access.models import Grant, GrantSubject
from flocks.plugin_access.service import AccessError
from flocks.plugin_access.store import AccessStore

from .conftest import write_skill


def _grant(kind: str, level: str, subject_id: str = "") -> Grant:
    return Grant(subject=GrantSubject(kind=kind, id=subject_id), level=level)


async def _level(who, plugin_type: str, plugin_id: str) -> str:
    return (await service.decision(who, plugin_type, plugin_id)).level


async def test_s1_share_group_now_everyone_after_approval(access_env, account):
    write_skill(access_env.root, "notes")
    alice, bob, admin = account("alice"), account("bob"), account("admin")
    await service.claim(alice, "skill", "notes")
    group = await service.create_group(admin, "soc", members=["u-bob"])
    assert await _level(bob, "skill", "notes") == "none"

    applied = await service.set_grants(alice, "skill", "notes", [_grant("group", "use", group.id)])
    assert applied.status == "applied"
    assert await _level(bob, "skill", "notes") == "use"
    assert await _level(account("carol"), "skill", "notes") == "none"

    pending = await service.set_grants(alice, "skill", "notes", [_grant("all", "use")])
    assert pending.status == "pending"
    assert await _level(account("carol"), "skill", "notes") == "none"  # unchanged while it waits
    assert await service.pending_count(admin) == 1
    with pytest.raises(AccessError) as refused:
        await service.decide_request(bob, pending.request.id, True)
    assert refused.value.status == 403
    approved = await service.decide_request(admin, pending.request.id, True)
    assert approved.status == "approved"
    assert await _level(account("carol"), "skill", "notes") == "use"

    again = await service.set_grants(alice, "skill", "notes", [_grant("all", "use"), _grant("user", "edit", "u-bob")])
    assert again.status == "applied"  # nothing new for everyone, edit for one colleague
    late = await service.set_grants(alice, "skill", "notes", [])
    assert late.status == "applied"
    share = await service.set_grants(alice, "skill", "notes", [_grant("all", "use")])
    await service.set_grants(alice, "skill", "notes", [_grant("user", "use", "u-carol")])
    lapsed = await service.decide_request(admin, share.request.id, True)
    assert lapsed.status == "invalid"


async def test_s2_request_use(access_env, account):
    admin, alice, bob = account("admin"), account("alice"), account("bob")
    group = await service.create_group(admin, "soc", members=["u-alice"])
    await service.batch_grant(admin, [("tool", "edr")], GrantSubject(kind="group", id=group.id), "use")
    state = await AccessStore.state(fresh=True)
    state_rule = state.rules["tool:edr"]
    # The group grant on a plugin without a rule kept it open to everyone; close it to the rest.
    await service.set_grants(admin, "tool", "edr", [g for g in state_rule.grants if g.subject.kind != "all"])
    assert await _level(bob, "tool", "edr") == "view"
    assert (await service.summary(bob, "tool", "edr", has_code=True))["requested"] is False
    request = await service.request_use(bob, "tool", "edr", "need it for triage")
    assert (await service.summary(bob, "tool", "edr", has_code=True))["requested"] is True  # 已申请
    assert (await service.request_use(bob, "tool", "edr")).id == request.id  # asked already
    # Asking again with a new reason keeps the one request and its newest reason.
    again = await service.request_use(bob, "tool", "edr", "on call this week")
    assert again.id == request.id
    pending = [r for r in await AccessStore.list_requests() if r.status == "pending" and r.kind == "use"]
    assert [(r.id, r.note) for r in pending] == [(request.id, "on call this week")]
    with pytest.raises(AccessError):
        await service.request_use(alice, "tool", "edr")
    await service.decide_request(admin, request.id, True)
    assert await _level(bob, "tool", "edr") == "use"


async def test_s3_transfer(access_env, account):
    write_skill(access_env.root, "notes")
    alice, bob, admin = account("alice"), account("bob"), account("admin")
    await service.claim(alice, "skill", "notes")
    await service.set_grants(alice, "skill", "notes", [_grant("user", "use", "u-carol")])
    share = await service.set_grants(alice, "skill", "notes", [_grant("user", "use", "u-carol"), _grant("all", "use")])
    offer = await service.request_transfer(alice, "skill", "notes", "u-bob")
    offered = next(item for item in await service.list_requests_for(bob) if item["id"] == offer.id)
    assert offered["sharesKept"] == 1  # carol's; the share with everyone still waits
    assert "sharesKept" not in next(item for item in await service.list_requests_for(admin) if item["id"] == share.request.id)
    with pytest.raises(AccessError):
        await service.decide_request(admin, offer.id, True)  # only the receiver accepts
    accepted = await service.decide_request(bob, offer.id, True)
    assert accepted.status == "approved"
    verdict = await service.decision(bob, "skill", "notes")
    assert (verdict.ownership, verdict.owner_id) == ("personal", "u-bob")
    assert await _level(alice, "skill", "notes") == "none"
    assert await _level(account("carol"), "skill", "notes") == "use"
    assert (await AccessStore.get_request(share.request.id)).status == "invalid"


async def test_s4_batch_grant(access_env, account):
    admin, bob = account("admin"), account("bob")
    group = await service.create_group(admin, "soc", members=["u-bob"])
    subject = GrantSubject(kind="group", id=group.id)
    result = await service.batch_grant(admin, [("skill", "a"), ("skill", "b")], subject, "view")
    assert result["changed"] == 2
    state = await AccessStore.state(fresh=True)
    assert [g.subject.kind for g in state.rules["skill:a"].grants] == ["all", "group"]
    assert await _level(bob, "skill", "a") == "use"  # everyone keeps using it

    await service.batch_grant(admin, [("skill", "a")], subject, "use")
    lowered = await service.batch_grant(admin, [("skill", "a")], subject, "view")
    assert lowered["changed"] == 0 and lowered["skipped"]
    await service.batch_grant(admin, [("skill", "a")], subject, "deny")
    assert await _level(bob, "skill", "a") == "none"
    await service.batch_grant(admin, [("skill", "a")], subject, None)
    assert await _level(bob, "skill", "a") == "use"
    with pytest.raises(AccessError):
        await service.batch_grant(bob, [("skill", "a")], subject, "use")


async def test_s5_handoff(access_env, account):
    write_skill(access_env.root, "notes")
    alice, admin = account("alice"), account("admin")
    await service.claim(alice, "skill", "notes")
    group = await service.create_group(admin, "soc", members=["u-alice", "u-bob"])
    await service.set_grants(admin, "tool", "edr", [_grant("user", "use", "u-alice")])
    owned = await service.owned_by(alice, "u-alice")
    assert [item["id"] for item in owned["plugins"]] == ["notes"] and owned["hiddenCount"] == 0
    with pytest.raises(AccessError):
        await service.handoff(alice, "u-alice", "u-admin")
    moved = await service.handoff(admin, "u-alice", "u-admin")
    assert moved == {"moved": 1}  # which plugins is not the admin's to learn
    state = await AccessStore.state(fresh=True)
    assert state.rules["skill:notes"].owner_id == "u-admin"
    assert state.rules["tool:edr"].grants == []
    assert state.groups[group.id].members == ["u-bob"]
    with pytest.raises(AccessError):
        await service.handoff(admin, "u-bob", "u-dave")  # disabled account cannot take it


async def test_s6_claim_rename_forget(access_env, account):
    alice, bob, admin = account("alice"), account("bob"), account("admin")
    await service.claim(alice, "skill", "old")
    assert await service.claim(bob, "skill", "old") is False  # it existed: not bob's
    assert await service.claim(bob, "skill", "old", replace=True) is True  # a new plugin under a leftover name
    assert (await service.decision(bob, "skill", "old")).owner_id == "u-bob"

    write_skill(access_env.root, "old")
    await service.set_grants(bob, "skill", "old", [_grant("user", "view", "u-alice")])
    request = await service.request_use(alice, "skill", "old")
    await service.rename_plugin("skill", "old", "new")
    state = await AccessStore.state(fresh=True)
    assert "skill:old" not in state.rules and state.rules["skill:new"].owner_id == "u-bob"
    assert (await AccessStore.get_request(request.id)).status == "invalid"

    request = await service.request_use(alice, "skill", "new")
    await service.forget_plugin("skill", "new")
    assert "skill:new" not in (await AccessStore.state(fresh=True)).rules
    assert (await AccessStore.get_request(request.id)).status == "invalid"


async def test_s7_share_limits_and_install_policy(access_env, account):
    alice, admin = account("alice"), account("admin")
    write_skill(access_env.root, "notes")
    await service.claim(alice, "skill", "notes")
    with pytest.raises(AccessError) as denied:
        await service.set_grants(alice, "skill", "notes", [_grant("user", "deny", "u-bob")])
    assert denied.value.status == 403
    await service.claim(alice, "workflow", "flow")
    with pytest.raises(AccessError):
        await service.set_grants(alice, "workflow", "flow", [_grant("user", "edit", "u-bob")])
    with pytest.raises(AccessError):
        await service.set_grants(admin, "skill", "shipped", [_grant("user", "edit", "u-bob")])  # official
    write_skill(access_env.root, "coded", script=True)
    await service.claim(alice, "skill", "coded")
    pending = await service.set_grants(alice, "skill", "coded", [_grant("user", "use", "u-bob")])
    assert pending.status == "pending"  # code goes to anybody new only with an admin's approval

    await service.on_hub_installed(admin, "device", "edr-device")
    assert await _level(account("bob"), "device", "edr-device") == "none"  # high risk: closed
    await service.on_hub_installed(admin, "skill", "triage", open_to="none")
    assert await _level(account("bob"), "skill", "triage") == "none"
    await service.on_hub_installed(admin, "skill", "triage2")
    assert await _level(account("bob"), "skill", "triage2") == "use"  # the collaborative default
    await service.on_hub_installed(admin, "skill", "triage3", open_to="role_member")
    rule = (await AccessStore.state(fresh=True)).rules["skill:triage3"]
    assert [(g.subject.kind, g.subject.id, g.level) for g in rule.grants] == [("role", "member", "use")]
    assert await _level(account("bob"), "skill", "triage3") == "use"  # every member, by the role


async def test_s8_admins_and_a_colleagues_plugin_shared_with_nobody(access_env, account):
    admin, alice, bob, carol = account("admin"), account("alice"), account("bob"), account("carol")
    for name in ("notes", "shared", "team"):
        write_skill(access_env.root, name)
        await service.claim(bob, "skill", name)
    write_skill(access_env.root, "coded", script=True)
    await service.claim(bob, "skill", "coded")
    await service.set_grants(bob, "skill", "shared", [_grant("user", "use", "u-carol")])

    hidden = await service.hidden(admin)
    assert {("skill", "notes"), ("skill", "coded"), ("skill", "team")} <= hidden
    assert ("skill", "shared") not in hidden
    for call in (
        lambda: service.plugin_access_view(admin, "skill", "notes"),
        lambda: service.set_grants(admin, "skill", "notes", [_grant("all", "use")]),
        lambda: service.preview(admin, "skill", "notes", [_grant("all", "use")]),
        lambda: service.request_transfer(admin, "skill", "notes", "u-carol"),
    ):
        with pytest.raises(AccessError) as refused:
            await call()
        assert refused.value.status == 404
    result = await service.batch_grant(admin, [("skill", "notes"), ("skill", "shared")], GrantSubject(kind="all"), "use")
    assert result["changed"] == 1 and [item["id"] for item in result["skipped"]] == ["notes"]
    assert (await AccessStore.state(fresh=True)).rules["skill:notes"].grants == []
    assert (await service.plugin_access_view(admin, "skill", "shared"))["canManage"] is True

    # bob shares his script with alice: it waits for an admin, who may look at it first.
    pending = await service.set_grants(bob, "skill", "coded", [_grant("user", "use", "u-alice")])
    assert pending.status == "pending"
    view = await service.plugin_access_view(admin, "skill", "coded")
    assert (view["level"], view["canManage"]) == ("view", False)
    assert ("skill", "coded") not in await service.hidden(admin)
    with pytest.raises(AccessError) as asked:
        await service.request_use(admin, "skill", "coded")
    assert asked.value.status == 409
    assert pending.request.id in {item["id"] for item in await service.list_requests_for(admin)}
    await service.decide_request(admin, pending.request.id, False)
    assert ("skill", "coded") in await service.hidden(admin)  # rejected: bob's own again

    # An admin's deny is all that is left once bob takes his share back: the group's list leaves it out.
    group = await service.create_group(admin, "soc", members=["u-alice"])
    await service.set_grants(bob, "skill", "team", [_grant("user", "use", "u-carol")])
    await service.set_grants(admin, "skill", "team", [_grant("user", "use", "u-carol"), _grant("group", "deny", group.id)])
    # The account page says whose it is: bob's, so 个人插件.
    assert [(item["id"], item["ownership"]) for item in await service.group_plugins(admin, group.id)] == [("team", "personal")]
    await service.set_grants(bob, "skill", "team", [])
    assert await service.group_plugins(admin, group.id) == []

    # Handing bob's plugins over names only what the admin may see; all of them move.
    owned = await service.owned_by(admin, "u-bob")
    assert [item["id"] for item in owned["plugins"]] == ["shared"] and owned["hiddenCount"] == 3
    assert (await service.owned_by(bob, "u-bob"))["hiddenCount"] == 0

    # A transfer of a plugin shared with nobody stays between bob and carol.
    transfer = await service.request_transfer(bob, "skill", "notes", "u-carol")
    assert transfer.id not in {item["id"] for item in await service.list_requests_for(admin)}
    assert transfer.id in {item["id"] for item in await service.list_requests_for(carol)}
    with pytest.raises(AccessError) as cancelled:
        await service.cancel_request(admin, transfer.id)
    assert cancelled.value.status == 404
    assert await service.handoff(admin, "u-bob", "u-carol") == {"moved": 4}


async def test_s9_requests_about_a_plugin_an_admin_may_not_see(access_env, account):
    """A share withdrawn before anyone decided it, and a use request whose plugin went private
    again, stay between the owner and whoever took part."""
    admin, bob, carol = account("admin"), account("bob"), account("carol")
    await service.claim(bob, "skill", "notes")
    asked = (await service.set_grants(bob, "skill", "notes", [_grant("all", "use")])).request
    assert asked.id in {r["id"] for r in await service.list_requests_for(admin)}  # waiting: seen to decide it
    await service.cancel_request(bob, asked.id)
    assert asked.id not in {r["id"] for r in await service.list_requests_for(admin)}
    assert asked.id in {r["id"] for r in await service.list_requests_for(bob)}

    await service.set_grants(bob, "skill", "notes", [_grant("user", "view", "u-carol")])
    use = await service.request_use(carol, "skill", "notes", "please")
    assert use.id in {r["id"] for r in await service.list_requests_for(admin)}
    await service.set_grants(bob, "skill", "notes", [])  # private again
    assert use.id not in {r["id"] for r in await service.list_requests_for(admin)}
    with pytest.raises(service.AccessError) as hidden:
        await service.decide_request(admin, use.id, True)
    assert hidden.value.status == 404
    assert use.id in {r["id"] for r in await service.list_requests_for(carol)}


async def test_s10_scope_marks_a_disabled_group(access_env, account):
    admin = account("admin")
    group = await service.create_group(admin, "soc", members=["u-bob"])
    await service.batch_grant(admin, [("skill", "a")], GrantSubject(kind="group", id=group.id), "use")

    async def scope() -> dict[str, bool]:
        row = await service.summary(admin, "skill", "a", has_code=False, state=await AccessStore.state(fresh=True))
        return {item["label"]: item["inactive"] for item in row["scope"]}

    assert await scope() == {"全员": False, "soc": False}
    await service.update_group(admin, group.id, disabled=True)
    assert await scope() == {"全员": False, "soc": True}


async def test_s11_system_roles(access_env, account):
    write_skill(access_env.root, "notes")
    write_skill(access_env.root, "mine")
    admin, alice, bob = account("admin"), account("alice"), account("bob")
    result = await service.set_grants(admin, "skill", "notes", [_grant("role", "use", "member")])
    assert result.status == "applied"
    assert await _level(alice, "skill", "notes") == "use"
    with pytest.raises(AccessError) as refused:
        await service.set_grants(admin, "skill", "notes", [_grant("role", "use", "owner")])
    assert refused.value.status == 400

    await service.claim(alice, "skill", "mine")
    pending = await service.set_grants(alice, "skill", "mine", [_grant("role", "use", "member")])
    assert pending.status == "pending"
    assert await _level(bob, "skill", "mine") == "none"

    group = await service.create_group(admin, "soc", members=["u-bob", "u-dave"])
    await service.set_grants(admin, "skill", "notes", [
        _grant("all", "view"), _grant("role", "use", "member"), _grant("role", "use", "admin"),
        _grant("group", "use", group.id), _grant("user", "use", "u-carol"),
    ])
    view = await service.plugin_access_view(admin, "skill", "notes")
    covered = {(g["subject"]["kind"], g["subject"]["id"]): g["members"] for g in view["grants"]}
    # Five accounts, dave disabled: 4 enabled; one admin, three members; the group's dave does not count.
    assert covered == {("all", ""): 4, ("role", "member"): 3, ("role", "admin"): 1, ("group", group.id): 1, ("user", "u-carol"): 1}


async def test_s12_my_access_names_its_source(access_env, account):
    for name in ("plain", "byrole", "bygroup", "direct", "mine"):
        write_skill(access_env.root, name)
    admin, alice = account("admin"), account("alice")
    group = await service.create_group(admin, "soc", members=["u-alice"])
    await service.set_grants(admin, "skill", "byrole", [_grant("role", "use", "member")])
    await service.set_grants(admin, "skill", "bygroup", [_grant("all", "view"), _grant("group", "use", group.id)])
    await service.set_grants(admin, "skill", "direct", [_grant("user", "use", "u-alice")])
    await service.claim(alice, "skill", "mine")

    async def source(plugin_id: str, who=alice) -> str:
        return (await service.summary(who, "skill", plugin_id, has_code=False))["source"]

    assert await source("plain") == "角色授权：全员（全部角色）"
    assert await source("byrole") == "角色授权：普通成员角色"
    assert await source("bygroup") == "用户组：soc"
    assert await source("direct") == "个人直授"
    assert await source("mine") == "个人插件所有者（天然可用）"
    assert await source("plain", admin) == "管理员平台运维权限"


async def test_s13_batch_replace_mode_lowers(access_env, account):
    write_skill(access_env.root, "notes")
    admin = account("admin")
    group = await service.create_group(admin, "soc", members=["u-bob"])
    await service.set_grants(admin, "skill", "notes", [_grant("all", "use"), _grant("group", "use", group.id)])
    subject = GrantSubject(kind="group", id=group.id)
    kept = await service.batch_grant(admin, [("skill", "notes")], subject, "view")
    assert kept["changed"] == 0 and kept["skipped"][0]["reason"] == "已有更高档位"
    lowered = await service.batch_grant(admin, [("skill", "notes")], subject, "view", mode="replace")
    assert lowered["changed"] == 1
    view = await service.plugin_access_view(admin, "skill", "notes")
    assert {g["subject"]["id"]: g["level"] for g in view["grants"]}[group.id] == "view"
    with pytest.raises(AccessError):
        await service.batch_grant(admin, [("skill", "notes")], GrantSubject(kind="role", id="nobody"), "use")


async def test_s14_batch_raise_keeps_everyones_default_use(access_env, account):
    """A plugin without a rule is everyone's to use: 仅追加 / 提权 to 全员 · 可见 leaves that, 覆盖 lowers it."""
    write_skill(access_env.root, "notes")
    admin, bob = account("admin"), account("bob")
    everyone = GrantSubject(kind="all")
    kept = await service.batch_grant(admin, [("skill", "notes")], everyone, "view")
    assert kept["changed"] == 0 and kept["skipped"][0]["reason"] == "已有更高档位"
    assert await _level(bob, "skill", "notes") == "use"
    lowered = await service.batch_grant(admin, [("skill", "notes")], everyone, "view", mode="replace")
    assert lowered["changed"] == 1
    assert await _level(bob, "skill", "notes") == "view"


async def test_s15_a_dependency_named_by_its_tool_is_read_and_granted_on_its_plugin(access_env, account, monkeypatch):
    """A workflow node names the tool it calls (virustotal_ip_query); a run checks the plugin that provides it
    (tool:virustotal).  The grant dialog reads that plugin's rule and 一键补齐 writes it there."""
    from flocks.plugin_access import resolve

    monkeypatch.setattr(resolve, "tool_plugins", lambda: {
        "virustotal_ip_query": resolve.PluginRef("tool", "virustotal"),
        "virustotal_url_query": resolve.PluginRef("tool", "virustotal"),
    })
    admin, bob = account("admin"), account("bob")
    await service.set_grants(admin, "tool", "virustotal", [])  # only admins may use it
    group = await service.create_group(admin, "SecOps", members=["u-bob"])

    view = await service.plugin_access_view(admin, "tool", "virustotal_ip_query")
    assert (view["type"], view["id"], view["hasRule"]) == ("tool", "virustotal", True)

    subject = GrantSubject(kind="group", id=group.id)
    result = await service.batch_grant(
        admin, [("tool", "virustotal_ip_query"), ("tool", "virustotal_url_query")], subject, "use",
    )
    assert result == {"changed": 1, "skipped": []}
    assert (await service.runtime_decision(bob, "tool", "virustotal")).level == "use"
    state = await AccessStore.state(fresh=True)
    assert "tool:virustotal_ip_query" not in state.rules and "tool:virustotal_url_query" not in state.rules
