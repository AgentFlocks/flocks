"""
Agent toolset resolution helpers.

This module owns the static layer of the tool-loading model:
- normalize tools declared in `agent.yaml`
- expand legacy `permission` config into concrete tool names
- answer whether an agent statically declares a tool
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional, Set, Tuple

from flocks.permission import from_config as permission_from_config
from flocks.utils.log import Log

log = Log.create(service="agent.toolset")

# Stands in an agent's ``tools`` for the read-only tools of the connected
# devices, which depend on the installation and cannot be listed by name. It is
# kept as written, not expanded into ``agent.tools``: a tool an official agent
# names there may be used by users who were not granted it (plugin_access, S3).
DEVICE_QUERY_TOOLS = "device:query:*"


def get_all_enabled_tool_names() -> List[str]:
    from flocks.tool.registry import ToolRegistry

    return [
        tool.name
        for tool in ToolRegistry.list_tools()
        if getattr(tool, "enabled", True) and tool.name not in {"invalid", "_noop"}
    ]


def get_all_enabled_builtin_tool_names() -> List[str]:
    """Return enabled built-in tool names, excluding plugins and dynamic tools."""
    from flocks.tool.registry import ToolRegistry

    builtin_tool_names: List[str] = []
    for tool in ToolRegistry.list_tools():
        if tool.name in {"invalid", "_noop"} or not getattr(tool, "enabled", True):
            continue
        if not getattr(tool, "native", False):
            continue
        source = getattr(tool, "source", None)
        if source not in {None, "builtin"}:
            continue
        builtin_tool_names.append(tool.name)
    return builtin_tool_names


def normalize_declared_tool_names(
    tool_names: Iterable[str],
    available_tool_names: Optional[Iterable[str]] = None,
) -> List[str]:
    available = set(available_tool_names or get_all_enabled_tool_names())
    resolved: List[str] = []
    seen: Set[str] = set()

    for tool_name in tool_names:
        raw_name = str(tool_name).strip()
        if not raw_name:
            continue
        if raw_name == DEVICE_QUERY_TOOLS:
            matches = [raw_name]
        elif raw_name.startswith("__mcp_"):
            suffix = raw_name[len("__mcp_"):]
            matches = sorted(name for name in available if name.endswith(f"_{suffix}"))
        else:
            matches = [raw_name] if raw_name in available else []

        if not matches:
            # Built-in agent definitions (librarian, prometheus, …) declare optional
            # tools such as ``lsp_*`` / ``ast_grep_search`` that ship in separate
            # binaries; they are gracefully skipped when not installed.  Treat
            # this as informational only to avoid flooding operational logs.
            log.debug("agent.toolset.tool_missing", {"tool": raw_name})
            continue

        for match in matches:
            if match in seen:
                continue
            seen.add(match)
            resolved.append(match)

    return resolved


def expand_legacy_permission_to_tool_names(
    permission_config: dict[str, Any],
    available_tool_names: Optional[Iterable[str]] = None,
) -> Tuple[List[str], Any]:
    from flocks.permission.next import PermissionNext

    available = list(available_tool_names or get_all_enabled_tool_names())
    permission_rules = permission_from_config(permission_config)
    resolved = [
        tool_name
        for tool_name in available
        if PermissionNext.evaluate(tool_name, "*", permission_rules) == "allow"
    ]
    return resolved, permission_rules


def resolve_agent_initial_tools(
    raw_tools: Optional[List[str]],
    legacy_permission_config: Any,
    agent_name: Optional[str] = None,
    available_tool_names: Optional[Iterable[str]] = None,
) -> Tuple[List[str], Any]:
    available = list(available_tool_names or get_all_enabled_tool_names())
    if raw_tools is not None:
        if agent_name == "rex" and not raw_tools:
            return get_all_enabled_builtin_tool_names(), []
        tools = normalize_declared_tool_names(raw_tools, available)
        permission_rules = []
        if isinstance(legacy_permission_config, dict):
            permission_rules = permission_from_config(legacy_permission_config)
        return tools, permission_rules
    if isinstance(legacy_permission_config, dict):
        return expand_legacy_permission_to_tool_names(legacy_permission_config, available)
    # Stricter default: agents without an explicit tools list only receive
    # always-load tools at session/schema time instead of inheriting all tools.
    return [], []


def expand_device_query_tools(tool_names: Iterable[str]) -> Set[str]:
    """Replace ``DEVICE_QUERY_TOOLS`` with the names it stands for right now.

    Only device tools whose definition states ``side_effect: none`` count, and
    not those that ask for confirmation. A missing ``requires_confirmation``
    alone does not make a tool read-only: several grouped ones also change the
    device without asking for it.
    """
    names = set(tool_names)
    if DEVICE_QUERY_TOOLS not in names:
        return names
    from flocks.tool.registry import ToolRegistry

    names.discard(DEVICE_QUERY_TOOLS)
    names.update(
        tool.name
        for tool in ToolRegistry.list_tools()
        if getattr(tool, "source", None) == "device"
        and getattr(tool, "side_effect", None) == "none"
        and not getattr(tool, "requires_confirmation", False)
    )
    return names


def uses_declared_tool_scope(agent: Any) -> bool:
    """Whether a turn of *agent* is offered only the tools it declares.

    True for every agent except the standard Rex, which may load more tools
    through ``tool_search``.
    """
    return agent.name != "rex" or getattr(agent, "prompt_profile", "standard") == "isolated"


def agent_declares_tool(agent: Any, tool_name: str) -> bool:
    declared_tools = getattr(agent, "tools", None)
    if not isinstance(declared_tools, (list, tuple, set)):
        return False
    return tool_name in set(declared_tools)
