"""What an extension may decide about hub content and the pages it ships.

A registered policy may refuse to install a hub plugin, add what it knows
about each scene suite to the suite listing, refuse to serve a WebUI page,
leave pages out of the page listing, lock workspaces and delete the scene
suites it added.  With no policy registered everything installs, opens and
is listed as it is, and no scene suite is deleted.

A policy implements any of these (all optional):

* ``async install_refusal(plugin_type, plugin_id) -> str | None``: why the
  plugin may not be installed or updated now;
* ``async decorate_scene_suites(suites) -> list``: the suite listing as the
  policy sees it -- copies with ``locked``, ``lockReason`` or
  ``annotations`` filled in (and ``origin``, ``deletable`` and the like for
  the suites it added);
* ``async page_refusal(page_id, store) -> PageRefusal | None``: why a page,
  its assets, data contracts and server code may not be served now (*store*
  is the page store the routes serve from);
* ``async hidden_pages(pages, store) -> set[str]``: page ids to leave out of a listing;
* ``async locked_workspaces(workspaces) -> dict[str, str]``: workspace ids to
  show locked (and leave out of the navigation), each with a reason of the
  policy's own for its part of the page;
* ``async use_refusal(plugin_type, plugin_id, user) -> str | None``: why the
  user may not use an installed plugin now (a scene's 立即使用);
* ``async manage_refusal(plugin_type, plugin_id, user) -> str | None``: why
  the user, who may see the plugin, may not install, update, remove or
  configure it now (a colleague's plugin waiting for its share to be decided);
* ``async hidden_plugins(user) -> set[tuple[str, str]]``: ``(type, id)`` of
  plugins the user must not see at all (a scene another user added for
  themselves only, and its parts); the hub and the scene manager answer as if
  they did not exist;
* ``async generation() -> Hashable``: where what ``hidden_plugins`` answers
  stands: a value that differs whenever that answer may have changed (who
  owns what was registered or revoked).  A policy that hides nothing it ever
  stops hiding need not tell it;
* ``async delete_scene(suite_id, user) -> bool``: delete a scene suite the
  policy added to the catalog (卸载并删除: its package and the parts it
  brought), False when the suite is none of its own; a refusal raises
  :class:`SceneDeletionRefused`.  The scene manager asks only for a suite
  the user may see and maintain, that has no installed copy, with the
  suite's operation claimed (nothing installs it meanwhile).  A policy that
  lists suites as ``deletable`` implements it;
* ``contents_changed()``: hub content was installed, updated, removed or
  imported, for policies that keep caches.

What a policy hides is owned before it is listed and stays owned until it is
no longer listed.  A read that asks ``hidden_plugins`` after reading hub
content therefore never misses what it read while it was being published;
one that overlaps a withdrawal (listed when read, no longer owned when asked)
is caught by :func:`consistent`, which reads again while ``generation`` moved.

Several policies may be registered: the first refusal wins, listings are
narrowed by all of them, and suite decorations are applied in turn.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Awaitable, Callable, NamedTuple, Optional, TypeVar

from flocks.utils.log import Log

log = Log.create(service="hub.access")


T = TypeVar("T")


class PageRefusal(NamedTuple):
    status_code: int
    detail: str


_POLICIES: list[Any] = []
_LOCK = threading.Lock()


def register_policy(policy: Any) -> None:
    with _LOCK:
        if policy not in _POLICIES:
            _POLICIES.append(policy)


def unregister_policy(policy: Any) -> None:
    with _LOCK:
        if policy in _POLICIES:
            _POLICIES.remove(policy)


def registered_policies() -> tuple[Any, ...]:
    with _LOCK:
        return tuple(_POLICIES)


def _methods(name: str) -> list[Any]:
    return [method for policy in registered_policies() if callable(method := getattr(policy, name, None))]


async def install_refusal(plugin_type: str, plugin_id: str) -> Optional[str]:
    """Why a policy refuses to install or update this plugin now; None when none does."""
    for method in _methods("install_refusal"):
        refusal = await method(plugin_type, plugin_id)
        if refusal:
            return str(refusal)
    return None


async def decorate_scene_suites(suites: list[Any]) -> list[Any]:
    for method in _methods("decorate_scene_suites"):
        suites = list(await method(suites))
    return suites


async def page_refusal(page_id: str, store: Any) -> Optional[PageRefusal]:
    """Why a policy refuses to serve this page now; None when none does."""
    for method in _methods("page_refusal"):
        refusal = await method(page_id, store)
        if refusal is not None:
            return PageRefusal(int(refusal[0]), str(refusal[1]))
    return None


async def use_refusal(plugin_type: str, plugin_id: str, user: Any) -> Optional[str]:
    """Why a policy refuses *user* the use of this plugin now; None when none does."""
    for method in _methods("use_refusal"):
        refusal = await method(plugin_type, plugin_id, user)
        if refusal:
            return str(refusal)
    return None


async def manage_refusal(plugin_type: str, plugin_id: str, user: Any) -> Optional[str]:
    """Why a policy refuses *user* the installing, updating, removing or configuring of this plugin now."""
    for method in _methods("manage_refusal"):
        refusal = await method(plugin_type, plugin_id, user)
        if refusal:
            return str(refusal)
    return None


async def hidden_pages(pages: list[Any], store: Any) -> set[str]:
    hidden: set[str] = set()
    for method in _methods("hidden_pages"):
        hidden |= set(await method(pages, store))
    return hidden


async def locked_workspaces(workspaces: list[Any]) -> dict[str, str]:
    locked: dict[str, str] = {}
    for method in _methods("locked_workspaces"):
        for workspace_id, reason in dict(await method(workspaces)).items():
            locked.setdefault(workspace_id, str(reason))
    return locked


async def hidden_plugins(user: Any) -> set[tuple[str, str]]:
    """``(type, id)`` of the plugins *user* may not see; empty with no policy."""
    hidden: set[tuple[str, str]] = set()
    for method in _methods("hidden_plugins"):
        hidden |= {(str(kind), str(plugin_id)) for kind, plugin_id in await method(user)}
    return hidden


class SceneDeletionRefused(Exception):
    """A policy refuses to delete a scene suite it added; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str, code: str = "scene_delete_refused"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


async def delete_scene(suite_id: str, user: Any) -> bool:
    """Have the policy that added *suite_id* delete it; False when no policy holds it."""
    for method in _methods("delete_scene"):
        if await method(suite_id, user):
            return True
    return False


class VisibilityChanging(Exception):
    """What the policies hide kept changing while hub content was read: nothing read is answered."""


async def generation() -> tuple[Any, ...]:
    """Where each policy that tells it stands (see ``generation`` in the module docstring)."""
    return tuple([await method() for method in _methods("generation")])


async def consistent(read: Callable[[], Awaitable[T]], *, attempts: int = 3) -> T:
    """*read* answered only when what the policies hide did not change while it ran.

    *read* reads hub content and asks ``hidden_plugins`` (in either order): with every
    policy's generation the same before and after it, what it read and what it was told
    to hide belong to one state of ownership.  Otherwise it runs again; after *attempts*
    runs that each overlapped a change, :class:`VisibilityChanging`.  An exception of
    *read* is raised as it is (a refusal is never less than what the state allows).
    """
    if not _methods("generation"):
        return await read()
    for attempt in range(attempts):
        before = await generation()
        result = await read()
        if await generation() == before:
            return result
        log.info("hub.access.visibility_changed_during_read", {"attempt": attempt + 1})
        if attempt + 1 < attempts:
            await asyncio.sleep(0.02 * (attempt + 1))
    raise VisibilityChanging()


def contents_changed() -> None:
    """Tell the policies hub content changed; one that fails is logged, not raised.

    The scene gate's clock moves too: which suites are complete may differ now.
    """
    from flocks.hub.scenes import clock as scene_clock

    scene_clock.changed()
    for method in _methods("contents_changed"):
        try:
            method()
        except Exception as exc:
            log.warning("hub.access.contents_changed_failed", {"error": str(exc)})


__all__ = [
    "PageRefusal",
    "SceneDeletionRefused",
    "VisibilityChanging",
    "consistent",
    "contents_changed",
    "decorate_scene_suites",
    "delete_scene",
    "generation",
    "hidden_pages",
    "hidden_plugins",
    "install_refusal",
    "locked_workspaces",
    "page_refusal",
    "register_policy",
    "registered_policies",
    "unregister_policy",
]
