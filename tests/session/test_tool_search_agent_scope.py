"""tool_search offers an agent only what its next turn can call (INC-C0FCE589)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from flocks.agent.agent import AgentInfo
from flocks.agent.toolset import (
    DEVICE_QUERY_TOOLS,
    expand_device_query_tools,
    normalize_declared_tool_names,
)
from flocks.session.callable_schema import (
    register_callable_tool_resolver,
    unregister_callable_tool_resolver,
)
from flocks.session.runner import SessionRunner
from flocks.tool.registry import ToolCategory, ToolContext, ToolInfo, ToolRegistry
from flocks.tool.system.tool_search import tool_search

INSPECTOR_YAML = Path(__file__).resolve().parents[2] / ".flocks/plugins/agents/device-inspector/agent.yaml"


def _device_tool(name: str, *, read_only: bool = True, enabled: bool = True, confirm: bool = False) -> ToolInfo:
    return ToolInfo(
        name=name, description=f"{name} version", category=ToolCategory.CUSTOM, source="device",
        provider="fw_v1", side_effect="none" if read_only else None, enabled=enabled, requires_confirmation=confirm,
    )


def _inspector() -> AgentInfo:
    raw = yaml.safe_load(INSPECTOR_YAML.read_text(encoding="utf-8"))
    tools = normalize_declared_tool_names(raw["tools"], [tool.name for tool in ToolRegistry.list_tools()])
    return AgentInfo(name=raw["name"], tools=tools)


async def _next_turn_tools(agent: AgentInfo, session_id: str) -> set[str]:
    runner = object.__new__(SessionRunner)
    runner.session = SimpleNamespace(id=session_id)
    runner._step = 1
    runner.callbacks = SimpleNamespace(event_publish_callback=None)
    runner._turn_permission_ruleset = []
    infos, _metadata = await runner._list_callable_tool_infos_for_turn(
        agent, [SimpleNamespace(role="user", executionMode="build")],
    )
    return {info.name for info in infos}


@pytest.fixture
def registry(monkeypatch):
    tools = [
        ToolInfo(name=name, description=name, category=ToolCategory.SYSTEM)
        for name in ("read", "glob", "grep", "bash", "todo", "tool_search", "device_manage",
                     "run_slash_command", "skill_load", "version_notes")
    ] + [
        _device_tool("fw_status"),
        _device_tool("fw_ops", read_only=False),
        _device_tool("fw_credentials", confirm=True),  # reads, but only when a person agrees
        _device_tool("fw_disconnected", enabled=False),
    ]
    monkeypatch.setattr(ToolRegistry, "list_tools", lambda: tools)
    monkeypatch.setattr("flocks.tool.device.store.list_groups", AsyncMock(return_value=[]))
    monkeypatch.setattr("flocks.tool.device.store.list_devices", AsyncMock(return_value=[
        SimpleNamespace(id="dev-1", name="FW-A", group_id="g1", storage_key="fw_v1", enabled=True),
    ]))
    return tools


async def _search(agent: AgentInfo, monkeypatch, query: str, session_id: str) -> dict:
    monkeypatch.setattr("flocks.agent.registry.Agent.get", AsyncMock(return_value=agent))
    result = await tool_search(ToolContext(session_id, "message", agent=agent.name), query=query)
    assert result.success is True
    return result.output


async def test_search_by_category_alone_names_what_it_cannot_call(registry, monkeypatch) -> None:
    agent = AgentInfo(name="narrow", tools=["read", "tool_search"])
    monkeypatch.setattr("flocks.agent.registry.Agent.get", AsyncMock(return_value=agent))

    result = await tool_search(ToolContext("narrow-category", "message", agent="narrow"), category="custom")

    assert result.output["matches"] == []
    assert result.output["unavailableToolNames"] == ["fw_credentials", "fw_ops", "fw_status"]


@pytest.mark.parametrize("query", ["version", "select:device_manage,fw_status", ""])
async def test_subagent_search_only_offers_tools_its_next_turn_can_call(registry, monkeypatch, query) -> None:
    agent = AgentInfo(name="narrow", tools=["read", "tool_search"])

    output = await _search(agent, monkeypatch, query, "narrow-search")

    assert set(output["callableToolNames"]) <= await _next_turn_tools(agent, "narrow-search")
    assert {match["name"] for match in output["matches"]} == set(output["callableToolNames"])


async def test_subagent_search_names_the_matches_it_cannot_call(registry, monkeypatch) -> None:
    agent = AgentInfo(name="narrow", tools=["read", "tool_search"])

    output = await _search(agent, monkeypatch, "select:device_manage,read", "narrow-unavailable")

    assert output["callableToolNames"] == ["read"]
    assert output["unavailableToolNames"] == ["device_manage"]
    assert "cannot call" in output["notice"]


async def test_device_inspector_can_call_the_inventory_and_query_tools_it_finds(registry, monkeypatch) -> None:
    agent = _inspector()
    turn = await _next_turn_tools(agent, "inspector")
    assert {"device_manage", "fw_status"} <= turn
    assert not {"fw_ops", "fw_credentials", "fw_disconnected", "version_notes"} & turn

    output = await _search(agent, monkeypatch, "version", "inspector")

    assert output["callableToolNames"] == ["fw_status"]
    assert output["matches"][0]["candidateDevices"][0]["device_id"] == "dev-1"
    assert output["unavailableToolNames"] == ["fw_credentials", "fw_ops", "version_notes"]


async def test_device_query_tools_follow_the_users_tool_permissions(registry, monkeypatch) -> None:
    # The entry must not count as naming the device tools: an official agent's
    # named tools may be used without a grant (plugin_access, S3).
    agent = _inspector()
    assert DEVICE_QUERY_TOOLS in agent.tools
    assert "fw_status" not in agent.tools

    register_callable_tool_resolver(
        "scope-test", lambda infos, _context: [info for info in infos if info.name != "fw_status"],
    )
    try:
        assert "fw_status" not in await _next_turn_tools(agent, "inspector-denied")
        output = await _search(agent, monkeypatch, "select:fw_status", "inspector-denied")
    finally:
        unregister_callable_tool_resolver("scope-test")
    assert output["callableToolNames"] == []
    assert output["unavailableToolNames"] == ["fw_status"]


async def test_isolated_agent_does_not_learn_of_tools_outside_its_scope(registry, monkeypatch) -> None:
    agent = AgentInfo(name="reviewer", prompt_profile="isolated", tools=["read", "tool_search"])

    output = await _search(agent, monkeypatch, "select:device_manage,read", "isolated-unavailable")

    assert output["callableToolNames"] == ["read"]
    assert "unavailableToolNames" not in output


def test_shipped_tools_that_can_change_a_device_are_not_query_tools() -> None:
    """None of these asks for confirmation, yet each has an action that writes, or returns a token."""
    ToolRegistry.init()
    expanded = expand_device_query_tools([DEVICE_QUERY_TOOLS])

    assert {"onesig_strategy_api_query", "sangfor_af_v106_status", "tdp_system_status"} <= expanded
    assert not {
        "ngsoc_alarms", "ngsoc_workorders", "sangfor_af_v106_auth", "sangfor_af_v106_monitor", "sangfor_edr_auth",
        "sangfor_xdr_alerts", "sangfor_xdr_assets", "sangfor_xdr_incidents", "sangfor_xdr_vulns",
        "onesig_strategy_api_ops", "tdp_policy_settings",
    } & expanded


def test_device_inspector_declares_only_existing_builtin_tools() -> None:
    raw = yaml.safe_load(INSPECTOR_YAML.read_text(encoding="utf-8"))
    ToolRegistry.init()
    registered = {tool.name for tool in ToolRegistry.list_tools()}

    assert [name for name in raw["tools"] if name != DEVICE_QUERY_TOOLS and name not in registered] == []
    prompt = (INSPECTOR_YAML.parent / "prompt.md").read_text(encoding="utf-8")
    assert "device_context" not in prompt
