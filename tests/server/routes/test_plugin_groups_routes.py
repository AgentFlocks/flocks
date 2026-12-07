"""Plugin page groups are kept as a list of names, so a group can be empty.

Before (BUG-1b1a6dc37b955db0) a page's groups were only the ones its items
named: a new group needed an item put in it at once, and a group whose last
item was moved out disappeared.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from flocks.auth.context import AuthUser
from flocks.plugin import groups as plugin_groups
from flocks.server.routes import plugin_groups as routes


def _request(user: AuthUser | None) -> Request:
    request = Request({
        "type": "http", "method": "POST", "path": "/api/plugin-groups/x", "headers": [],
        "query_string": b"", "client": ("127.0.0.1", 1), "state": {},
    })
    if user is not None:
        request.state.auth_user = user
    return request


MEMBER = AuthUser(id="u-member", username="member1", role="member")


@pytest.mark.asyncio
async def test_an_empty_group_can_be_made_and_stays(client) -> None:
    fresh = await client.get("/api/plugin-groups/workflow")
    assert fresh.status_code == 200
    assert fresh.json() == {"scope": "workflow", "groups": [], "stored": False, "editable": True}

    # The page shows two groups its items name; the new one goes after them.
    made = await client.post("/api/plugin-groups/workflow/groups", json={"name": "  Ops  ", "layout": ["A", "B"]})
    assert made.status_code == 200, made.text
    assert made.json()["groups"] == ["A", "B", "Ops"]

    again = await client.get("/api/plugin-groups/workflow")
    assert again.json() == {"scope": "workflow", "groups": ["A", "B", "Ops"], "stored": True, "editable": True}
    # Each page keeps its own list.
    assert (await client.get("/api/plugin-groups/skill")).json()["groups"] == []


@pytest.mark.asyncio
async def test_a_group_the_page_showed_is_kept_once_it_is_empty(client) -> None:
    # Before moving an item out, the page has the groups it shows kept.
    kept = await client.post("/api/plugin-groups/device/keep", json={"layout": ["机房 A", "机房 B"]})
    assert kept.json()["groups"] == ["机房 A", "机房 B"]
    # Its items no longer name 机房 A; the list still has it.
    assert (await client.get("/api/plugin-groups/device")).json()["groups"] == ["机房 A", "机房 B"]


@pytest.mark.asyncio
async def test_duplicates_and_bad_names_are_refused(client) -> None:
    await client.post("/api/plugin-groups/agent/groups", json={"name": "Ops"})

    duplicate = await client.post("/api/plugin-groups/agent/groups", json={"name": "Ops "})
    assert duplicate.status_code == 409
    assert duplicate.json()["message"]["code"] == "plugin_group_exists"
    # A name the items already use counts too.
    shown = await client.post("/api/plugin-groups/agent/groups", json={"name": "Shown", "layout": ["Shown"]})
    assert shown.status_code == 409

    for name, code in (("", "plugin_group_name_required"), ("x" * 33, "plugin_group_name_too_long"),
                       ("a\tb", "plugin_group_name_control_chars")):
        refused = await client.post("/api/plugin-groups/agent/groups", json={"name": name})
        assert refused.status_code == 422, name
        assert refused.json()["message"]["code"] == code
    bad_layout = await client.post("/api/plugin-groups/agent/keep", json={"layout": ["ok", "x" * 33]})
    assert bad_layout.status_code == 422
    # Nothing refused was written.
    assert (await client.get("/api/plugin-groups/agent")).json()["groups"] == ["Ops"]

    unknown = await client.get("/api/plugin-groups/nope")
    assert unknown.status_code == 404


@pytest.mark.asyncio
async def test_rename_delete_and_order(client) -> None:
    await client.post("/api/plugin-groups/tool/keep", json={"layout": ["A", "B", "C"]})

    renamed = await client.post("/api/plugin-groups/tool/rename", json={"from": "B", "to": "Bee", "layout": ["A", "B", "C"]})
    assert renamed.json()["groups"] == ["A", "Bee", "C"]
    taken = await client.post("/api/plugin-groups/tool/rename", json={"from": "A", "to": "C"})
    assert taken.status_code == 409

    deleted = await client.post("/api/plugin-groups/tool/delete", json={"name": "Bee"})
    assert deleted.json()["groups"] == ["A", "C"]
    # Deleting what is not there is no error.
    assert (await client.post("/api/plugin-groups/tool/delete", json={"name": "Bee"})).json()["groups"] == ["A", "C"]

    ordered = await client.put("/api/plugin-groups/tool/order", json={"groups": ["C", "A"]})
    assert ordered.json()["groups"] == ["C", "A"]


def test_groups_the_items_show_are_taken_in_after_the_list() -> None:
    assert plugin_groups.take_in([], ["A", "B"]) == ["A", "B"]
    # A page shows the list's groups first and the others after them, in its order: so they are taken in.
    assert plugin_groups.take_in(["C"], ["B", "C", "D"]) == ["C", "B", "D"]
    # A page showing an older order neither drops nor moves what the list has.
    assert plugin_groups.take_in(["C", "A"], ["A", "B", "C"]) == ["C", "A", "B"]
    assert plugin_groups.take_in(["A", "X"], ["A"]) == ["A", "X"]


@pytest.mark.asyncio
async def test_an_order_does_not_bring_back_a_group_removed_meanwhile(client) -> None:
    await client.post("/api/plugin-groups/workflow/keep", json={"layout": ["A", "Ops", "B"]})
    # Another page deletes Ops, which nothing is in.
    await client.post("/api/plugin-groups/workflow/delete", json={"name": "Ops", "layout": ["A", "B"]})
    # A page still showing it orders by it: a name neither in the list nor among the items' groups is left out.
    ordered = await client.put("/api/plugin-groups/workflow/order", json={"groups": ["B", "Ops", "A"], "layout": ["A", "B"]})
    assert ordered.status_code == 200, ordered.text
    assert ordered.json()["groups"] == ["B", "A"]
    # A group only the items show is taken in by an order, where it was put.
    ordered = await client.put("/api/plugin-groups/workflow/order", json={"groups": ["New", "B", "A"], "layout": ["New", "A", "B"]})
    assert ordered.json()["groups"] == ["New", "B", "A"]


@pytest.mark.asyncio
async def test_who_may_change_a_page_s_groups(client) -> None:
    # Only admins set agents' (and tools', MCP and API services') groups ...
    with pytest.raises(HTTPException) as refused:
        await routes.create_plugin_group("agent", routes.CreateRequest(name="Ops"), _request(MEMBER))
    assert refused.value.status_code == 403
    answer = await routes.get_plugin_groups("agent", _request(MEMBER))
    assert answer.editable is False
    # ... anyone signed in sets skills', workflows' and devices'.
    made = await routes.create_plugin_group("device", routes.CreateRequest(name="Ops"), _request(MEMBER))
    assert made.groups == ["Ops"] and made.editable is True

    with pytest.raises(HTTPException) as anonymous:
        await routes.get_plugin_groups("device", _request(None))
    assert anonymous.value.status_code == 401
    assert (await client.get("/api/plugin-groups/agent")).json()["groups"] == []


@pytest.mark.asyncio
async def test_the_list_is_kept_in_storage(client) -> None:
    from flocks.storage.storage import Storage

    await client.post("/api/plugin-groups/skill/groups", json={"name": "Ops"})

    assert await Storage.get("plugin_groups/skill") == {"groups": ["Ops"]}
    # A damaged stored list loses only what cannot be read.
    await Storage.set("plugin_groups/skill", {"groups": ["Ops", 3, "", "x" * 40, "Ops", "Dev"]})
    assert (await client.get("/api/plugin-groups/skill")).json()["groups"] == ["Ops", "Dev"]
