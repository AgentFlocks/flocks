"""The plugin rules as a hub access policy (flocks.hub.access).

The hub, the device templates, the WebUI page listing and the scene manager
ask the registered policies which plugins a user may not see; this one
answers with the plugins the rules hide from them.  Using a scene (立即使用)
and opening a page -- its bundle, assets and server API -- need ``use``;
the page listing leaves out the pages a user may not open.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from flocks.plugin_access import resolve, service
from flocks.plugin_access.engine import Decision
from flocks.plugin_access.store import AccessStore
from flocks.plugin_access.users import Principal, enabled, principal_of


async def _user_decision(user: Any, plugin_type: str, plugin_id: str) -> Optional[Decision]:
    """The user's decision on the plugin; None for work no user started and the rules off."""
    principal: Optional[Principal] = principal_of(user) if user is not None and enabled() else None
    if principal is None:
        return None
    return await service.runtime_decision(principal, plugin_type, plugin_id)


def _page_plugin_id(page_id: str, store: Any) -> str:
    """The webui plugin a page belongs to (a scene's workspace holds several pages)."""
    try:
        found = resolve.plugin_for_path(store.page_dir(page_id))
    except Exception:
        found = None
    return found.dir_id if found is not None and found.type == "webui" else page_id


def _current_user() -> Any:
    from flocks.auth.context import get_current_auth_user

    return get_current_auth_user()


class PluginAccessHubPolicy:
    async def hidden_plugins(self, user: Any) -> set[tuple[str, str]]:
        if user is None or not enabled():
            return set()
        return await service.hidden(principal_of(user))

    async def use_refusal(self, plugin_type: str, plugin_id: str, user: Any) -> Optional[str]:
        verdict = await _user_decision(user, plugin_type, plugin_id)
        if verdict is None or verdict.usable:
            return None
        if verdict.reason == "review":
            return service.UNDER_REVIEW
        if verdict.visible:
            return "还没有开放给你使用，可以在插件广场申请使用"
        return "插件不存在或没有开放给你"

    async def manage_refusal(self, plugin_type: str, plugin_id: str, user: Any) -> Optional[str]:
        verdict = await _user_decision(user, plugin_type, plugin_id)
        if verdict is None or verdict.can_manage:
            return None
        if verdict.reason == "review":
            return service.UNDER_REVIEW
        if verdict.visible:
            return "只有所有者和管理员能安装、更新、删除或停用这个插件"
        return "插件不存在或没有开放给你"

    async def page_refusal(self, page_id: str, store: Any) -> Optional[tuple[int, str]]:
        user = _current_user()
        if user is None or not enabled():
            return None
        plugin_id = await asyncio.to_thread(_page_plugin_id, page_id, store)
        verdict = await _user_decision(user, "webui", plugin_id)
        if verdict is None or verdict.usable:
            return None
        if not verdict.visible:
            return 404, f"page not found: {page_id}"
        if verdict.reason == "review":
            return 403, f"页面的{service.UNDER_REVIEW}"
        return 403, "页面还没有开放给你使用，可以在插件广场申请使用"

    async def hidden_pages(self, pages: list[Any], store: Any) -> set[str]:
        user = _current_user()
        if user is None or not enabled():
            return set()
        principal = principal_of(user)
        if principal is None:
            return set()
        closed = await service.unusable(principal, named=True)
        if not closed:
            return set()
        ids = [str(getattr(page, "id", "") or "") for page in pages]
        owners = await asyncio.to_thread(lambda: {page_id: _page_plugin_id(page_id, store) for page_id in ids if page_id})
        return {page_id for page_id, plugin_id in owners.items() if ("webui", plugin_id) in closed}

    async def generation(self) -> Any:
        if not enabled():
            return 0
        return (await AccessStore.state()).version


_POLICY = PluginAccessHubPolicy()


def register() -> None:
    from flocks.hub import access as hub_access

    if _POLICY not in hub_access.registered_policies():
        hub_access.register_policy(_POLICY)
