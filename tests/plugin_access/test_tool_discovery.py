"""What tool discovery tells a user about device plugins they may not use, or not even see."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from flocks.agent.agent import AgentInfo
from flocks.agent.toolset import DEVICE_QUERY_TOOLS
from flocks.plugin_access import resolve, runtime, service
from flocks.plugin_access.models import Grant, GrantSubject
from flocks.session.callable_schema import (
    list_session_callable_tool_infos,
    register_callable_tool_resolver,
    unregister_callable_tool_resolver,
)
from flocks.session.session import Session
from flocks.tool.device.manage_tool import device_manage
from flocks.tool.registry import ToolCategory, ToolContext, ToolInfo, ToolRegistry
from flocks.tool.system.tool_search import tool_search


@pytest.fixture
async def ask(access_env, account, set_user, monkeypatch):
    """Ask, in bob's session, as the inspector and as Rex, with the firewall plugin at *level* for bob."""
    tools = [
        ToolInfo(name="tool_search", description="search", category=ToolCategory.SYSTEM),
        ToolInfo(name="device_manage", description="devices", category=ToolCategory.SYSTEM),
        ToolInfo(name="fw_status", description="firewall status", category=ToolCategory.CUSTOM,
                 source="device", provider="fw_v1", side_effect="none"),
    ]
    monkeypatch.setattr(ToolRegistry, "list_tools", lambda: tools)
    monkeypatch.setattr(resolve, "tool_plugins", lambda: {"fw_status": resolve.PluginRef("device", "fw_v1")})
    monkeypatch.setattr("flocks.tool.device.prompt.list_groups", AsyncMock(return_value=[]))
    monkeypatch.setattr("flocks.tool.device.prompt.list_devices", AsyncMock(return_value=[
        SimpleNamespace(id="dev-1", name="FW-A", group_id="g1", storage_key="fw_v1", enabled=True),
    ]))
    agents = {
        "inspector": AgentInfo(name="inspector", tools=["tool_search", "device_manage", DEVICE_QUERY_TOOLS]),
        "rex": AgentInfo(name="rex"),
    }
    monkeypatch.setattr("flocks.agent.registry.Agent.get", AsyncMock(side_effect=agents.get))
    set_user("bob")
    session = await Session.create(project_id="p", directory=str(access_env.project), title="s", agent="rex")
    register_callable_tool_resolver("plugin_access", runtime.callable_tools_resolver)

    async def run(level: str, agent: str) -> SimpleNamespace:
        await service.set_grants(account("admin"), "device", "fw_v1", [
            Grant(subject=GrantSubject(kind="user", id="u-bob"), level=level),
        ])
        ctx = ToolContext(session.id, "m1", agent=agent)
        events = []

        async def publish(event, payload):
            events.append((event, payload))

        turn = await list_session_callable_tool_infos(
            session.id, agents[agent].tools or [], strict_declared_tools=agent != "rex", agent=agent,
            event_publish_callback=publish,
        )
        return SimpleNamespace(
            turn={info.name for info in turn.tool_infos}, events=str(events),
            search=(await tool_search(ctx, query="firewall status")).output,
            devices=(await device_manage(ctx, action="list")).output,
        )

    yield run
    unregister_callable_tool_resolver("plugin_access")


async def test_a_denied_device_plugin_is_not_named_anywhere(ask):
    for agent in ("inspector", "rex"):
        seen = await ask("deny", agent)
        assert "fw_status" not in seen.turn
        assert "fw_status" not in seen.events
        assert "fw_status" not in str(seen.search)
        assert "FW-A" in seen.devices and "fw_status" not in seen.devices


async def test_a_visible_device_plugin_without_use_is_named_as_unavailable(ask):
    seen = await ask("view", "inspector")
    assert "fw_status" not in seen.turn
    assert seen.search["callableToolNames"] == []
    assert seen.search["unavailableToolNames"] == ["fw_status"]


async def test_a_granted_device_plugin_is_callable(ask):
    seen = await ask("use", "inspector")
    assert "fw_status" in seen.turn and "fw_status" in seen.events
    assert seen.search["callableToolNames"] == ["fw_status"]
    assert "fw_status" in seen.devices
