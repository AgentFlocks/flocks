"""
The groups each plugin page sorts its items into: their names, in order.

An item says which group it is in through its own definition (an agent's,
skill's or workflow's ``group``, a tool's or service's settings, a device's
record), and a page shows the groups its items name.  Those alone cannot hold a
group nothing is in: it could not be made before something was put in it, and
it disappeared when its last item was moved out.  This keeps each page's
groups as one list of names in the order the page shows them, so a group stays
until it is deleted, whether or not anything is in it.

A group the items name that the list does not have yet is taken in by any
change to the list: with each change the page sends the groups its items show
(``layout``), in its order, and the ones the list lacks go after the list's
own, where the page shows them.  The page sends only those, never a name it has
only from the list, and taking names in never drops a name the list has or
moves one it placed: so a page showing an older list cannot bring back a group
deleted or renamed elsewhere, nor undo another page's change.

The list is kept in the runtime's ``Storage`` under ``plugin_groups/<scope>``:
the runtime's SQLite database on its own backend, the shared database on
another (``flocks.db_backend`` replaces ``Storage`` as a whole).  Changes are
made one at a time per page in this process; two processes changing one
page's list at the same moment can lose one of the changes, never an item.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Iterable, Literal

from flocks.storage.storage import Storage

#: The pages that keep a group list, and who may change it: whoever may set
#: the group of the page's items (the route that writes that field).
SCOPES: dict[str, Literal["admin", "user"]] = {
    "agent": "admin",  # routes/agent.py: agent configuration
    "tool": "admin",  # PATCH /api/tools/{name}
    "mcp": "admin",  # PATCH /api/mcp/{name}
    "api": "admin",  # PATCH /api/provider/api-services/{id}
    "skill": "user",  # PATCH /api/skills/{name}
    "workflow": "user",  # PUT /api/workflow/{id}
    "device": "user",  # PUT /api/devices/{id}
}

#: Names in one page's list; the page sends no more than this either.
MAX_GROUPS = 500
#: As each item's own group allows (normalize_agent_group and the others).
MAX_NAME_LENGTH = 32


class GroupListError(ValueError):
    """A change the list cannot take; ``status_code`` and ``code`` for the route."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def normalize_group_name(value: Any) -> str:
    """A group name as items carry it: trimmed, 1-32 characters, no control characters."""
    if not isinstance(value, str):
        raise GroupListError(422, "plugin_group_name_invalid", "分组名称必须是文本。")
    name = value.strip()
    if not name:
        raise GroupListError(422, "plugin_group_name_required", "请输入分组名称。")
    if len(name) > MAX_NAME_LENGTH:
        raise GroupListError(422, "plugin_group_name_too_long", f"分组名称不能超过 {MAX_NAME_LENGTH} 个字符。")
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise GroupListError(422, "plugin_group_name_control_chars", "分组名称不能包含控制字符。")
    return name


def normalize_layout(names: Iterable[Any]) -> list[str]:
    """The names a page shows, in its order, each once."""
    layout: list[str] = []
    for value in names:
        name = normalize_group_name(value)
        if name not in layout:
            layout.append(name)
    if len(layout) > MAX_GROUPS:
        raise GroupListError(422, "plugin_group_too_many", f"一个页面最多 {MAX_GROUPS} 个分组。")
    return layout


def check_scope(scope: str) -> str:
    if scope not in SCOPES:
        raise GroupListError(404, "plugin_group_scope_unknown", f"没有这一类插件的分组：{scope}")
    return scope


def can_change(scope: str, role: str | None) -> bool:
    """Whether a user with ``role`` may change ``scope``'s list."""
    return role is not None and (SCOPES[check_scope(scope)] == "user" or role == "admin")


def _key(scope: str) -> str:
    return f"plugin_groups/{scope}"


def _stored_names(value: Any) -> list[str]:
    """The names of a stored list; a damaged entry or name is left out, not fatal."""
    raw = value.get("groups") if isinstance(value, dict) else None
    names: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        try:
            name = normalize_group_name(item)
        except GroupListError:
            continue
        if name not in names:
            names.append(name)
    return names


async def get_groups(scope: str) -> tuple[list[str], bool]:
    """``scope``'s list, and whether one was stored (a page that never changed it has none)."""
    value = await Storage.get(_key(check_scope(scope)))
    return _stored_names(value), value is not None


def take_in(groups: list[str], layout: list[str]) -> list[str]:
    """``groups`` with the names of ``layout`` it lacks after them, in the
    page's order: a page shows the list's groups first and the others after."""
    return [*groups, *(name for name in layout if name not in groups)]


_locks: dict[str, asyncio.Lock] = {}


async def _change(scope: str, change: Callable[[list[str]], list[str]]) -> list[str]:
    lock = _locks.setdefault(check_scope(scope), asyncio.Lock())
    async with lock:
        groups, _stored = await get_groups(scope)
        result = change(groups)
        if len(result) > MAX_GROUPS:
            raise GroupListError(422, "plugin_group_too_many", f"一个页面最多 {MAX_GROUPS} 个分组。")
        await Storage.set(_key(scope), {"groups": result})
        return result


async def keep(scope: str, layout: list[str]) -> list[str]:
    """Take in the groups the page shows, so none goes when its last item is moved out."""
    return await _change(scope, lambda groups: take_in(groups, layout))


async def create(scope: str, name: str, layout: list[str]) -> list[str]:
    """Add an (empty) group at the end."""

    def change(groups: list[str]) -> list[str]:
        groups = take_in(groups, layout)
        if name in groups:
            raise GroupListError(409, "plugin_group_exists", "已有同名分组，请使用其他名称。")
        return [*groups, name]

    return await _change(scope, change)


async def rename(scope: str, old: str, new: str, layout: list[str]) -> list[str]:
    """Rename a group in place; the page moves the items in it itself."""

    def change(groups: list[str]) -> list[str]:
        groups = take_in(groups, layout)
        if new != old and new in groups:
            raise GroupListError(409, "plugin_group_exists", "已有同名分组，请使用其他名称。")
        if old in groups:
            groups[groups.index(old)] = new
        elif new not in groups:
            groups.append(new)
        return groups

    return await _change(scope, change)


async def delete(scope: str, name: str, layout: list[str]) -> list[str]:
    """Drop a group from the list; the page moves the items in it out itself."""
    return await _change(scope, lambda groups: [group for group in take_in(groups, layout) if group != name])


async def reorder(scope: str, order: list[str], layout: list[str]) -> list[str]:
    """Put the groups in ``order``; any the page did not show stay after them.

    A name in ``order`` that is neither in the list nor one of the groups the
    items show (``layout``) was deleted or renamed meanwhile: it is left out.
    """

    def change(groups: list[str]) -> list[str]:
        groups = take_in(groups, layout)
        placed = [group for group in order if group in groups]
        return [*placed, *(group for group in groups if group not in placed)]

    return await _change(scope, change)
