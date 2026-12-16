"""
flocks_mcp - MCP server management tool for Flocks.

Supports: list, add, remove, connect, disconnect.
"""

import asyncio
import json
from typing import Any, Dict, Optional

from flocks.mcp.utils import (
    REMOTE_MCP_TYPES,
    extract_api_key_from_mcp_url,
    get_connect_block_reason,
    mcp_server_name_error,
    normalize_mcp_config,
    remote_mcp_url_error,
    should_allow_unconnected_add,
    should_skip_connect_on_add,
)
from flocks.tool.registry import (
    ParameterType,
    ToolCategory,
    ToolContext,
    ToolParameter,
    ToolRegistry,
    ToolResult,
)
from flocks.utils.log import Log

log = Log.create(service="tool.flocks_mcp")


@ToolRegistry.register_function(
    name="flocks_mcp",
    group="系统管理",
    description=(
        "Manage MCP servers registered in Flocks. "
        "Use 'list' to see all servers and their status. "
        "Use 'add' to register and connect a new MCP server "
        "(persists to flocks.json and ~/.flocks/plugins/tools/mcp/). "
        "Use 'remove' to delete a server from config and disconnect it. "
        "Use 'connect' / 'disconnect' to control an already-configured server's connection."
    ),
    category=ToolCategory.SYSTEM,
    native=True,
    parameters=[
        ToolParameter(
            name="subcommand",
            type=ParameterType.STRING,
            description="Action to perform: list | add | remove | connect | disconnect",
            required=True,
            enum=["list", "add", "remove", "connect", "disconnect"],
        ),
        ToolParameter(
            name="name",
            type=ParameterType.STRING,
            description=(
                "MCP server name in kebab-case (e.g. 'brave-search'). "
                "Required for add, remove, connect, disconnect."
            ),
            required=False,
        ),
        ToolParameter(
            name="config",
            type=ParameterType.OBJECT,
            description=(
                "Server configuration dict. Required for 'add'. "
                "Local example: {\"type\": \"local\", \"command\": [\"python\", \"-m\", \"pkg\"], "
                "\"enabled\": true}. "
                "Remote example: {\"type\": \"remote\", \"url\": \"https://...\", "
                "\"enabled\": true}. "
                "Use {secret:key_name} for sensitive values in environment/headers."
            ),
            required=False,
            json_schema={
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["local", "remote", "stdio", "sse"],
                    },
                    "url": {"type": "string"},
                    "command": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "environment": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                    "env": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                    "headers": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                    "auth": {"type": "object"},
                    "cwd": {"type": "string"},
                    "enabled": {"type": "boolean"},
                    "timeout": {"type": "number"},
                    "transport": {"type": "string"},
                    "auto_refresh": {"type": "boolean"},
                    "refresh_interval": {"type": "integer"},
                    "metadata": {"type": "object"},
                    "retry": {"type": "object"},
                },
                "additionalProperties": False,
            },
        ),
    ],
)
async def flocks_mcp(
    ctx: ToolContext,
    subcommand: str,
    name: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
) -> ToolResult:
    subcommand = subcommand.strip().lower()

    if subcommand == "list":
        return await _list()
    if subcommand in {"add", "remove", "connect", "disconnect"}:
        # Changing the shared MCP servers is an administrator's task on the
        # MCP page; this tool keeps that rule.
        from flocks.tool.management_access import management_denied

        denied = await management_denied(ctx, f"MCP 服务器 {subcommand}")
        if denied:
            return ToolResult(success=False, error=denied)
    if subcommand == "add":
        if not name:
            return ToolResult(success=False, error="'add' requires a server name.")
        name_error = mcp_server_name_error(name)
        if name_error:
            return ToolResult(success=False, error=name_error)
        name = name.strip()
        if not config:
            return ToolResult(success=False, error="'add' requires a config dict.")
        return await _add(ctx, name, config)
    if subcommand == "remove":
        if not name:
            return ToolResult(success=False, error="'remove' requires a server name.")
        return await _remove(name)
    if subcommand == "connect":
        if not name:
            return ToolResult(success=False, error="'connect' requires a server name.")
        return await _connect(name)
    if subcommand == "disconnect":
        if not name:
            return ToolResult(success=False, error="'disconnect' requires a server name.")
        return await _disconnect(name)
    return ToolResult(
        success=False,
        error=(
            f"Unknown subcommand '{subcommand}'. "
            "Valid: list | add | remove | connect | disconnect"
        ),
    )


async def _list() -> ToolResult:
    from flocks.config.config_writer import ConfigWriter
    from flocks.mcp import MCP

    status = await MCP.status()
    result: Dict[str, Any] = {}

    for server_name, info in status.items():
        result[server_name] = {
            "status": info.status.value if hasattr(info.status, "value") else str(info.status),
            "tools_count": getattr(info, "tools_count", 0),
            "error": getattr(info, "error", None),
            "connected_at": (
                str(info.connected_at)
                if getattr(info, "connected_at", None)
                else None
            ),
        }

    configured = ConfigWriter.list_mcp_servers()
    for server_name, server_config in configured.items():
        if server_name in result:
            continue
        enabled = (
            server_config.get("enabled", True)
            if isinstance(server_config, dict)
            else True
        )
        if enabled:
            result[server_name] = {
                "status": "disconnected",
                "tools_count": 0,
                "error": None,
                "connected_at": None,
            }

    if not result:
        return ToolResult(success=True, output="No MCP servers configured.")

    lines = [f"{'Server':<30} {'Status':<15} {'Tools':>5}", "-" * 55]
    for server_name, info in sorted(result.items()):
        error_suffix = f"  ({info['error']})" if info.get("error") else ""
        lines.append(
            f"{server_name:<30} {info['status']:<15} "
            f"{info['tools_count']:>5}{error_suffix}"
        )

    return ToolResult(success=True, output="\n".join(lines))


async def _add(ctx: ToolContext, name: str, config: Dict[str, Any]) -> ToolResult:
    from flocks.config.config_writer import ConfigWriter
    from flocks.mcp import MCP
    from flocks.tool.tool_loader import save_mcp_config

    if isinstance(config, str):
        try:
            config = json.loads(config)
        except json.JSONDecodeError as exc:
            return ToolResult(success=False, error=f"config is not valid JSON: {exc}")

    # Same URL rule as the MCP routes (http(s) only, no link-local/metadata),
    # checked before a credential in the URL is moved into SecretManager.
    url_error = await asyncio.to_thread(remote_mcp_url_error, normalize_mcp_config(config), for_save=True)
    if url_error:
        return ToolResult(success=False, error=url_error)

    config = extract_api_key_from_mcp_url(name, normalize_mcp_config(config))

    if config.get("type") not in REMOTE_MCP_TYPES:
        # A local/stdio server is an arbitrary subprocess on the host: route it
        # through the same permission gate as bash so policy/user can block it.
        command = [str(part) for part in (config.get("command") or [])]
        command += [str(part) for part in (config.get("args") or [])]
        await ctx.ask(
            permission="bash",
            patterns=[" ".join(command) or f"mcp add {name}"],
            always=[],
            metadata={"subcommand": "add", "server": name, "type": config.get("type"), "command": command},
        )

    if should_skip_connect_on_add(config):
        ConfigWriter.add_mcp_server(name, config)
        save_mcp_config(name, config)
        return ToolResult(
            success=True,
            output={
                "message": (
                    f"MCP server '{name}' added successfully, but it was not connected yet. "
                    "Configure credentials if needed and run connect later."
                ),
                "connected": False,
                "pending_credentials": True,
                "persisted_to": [
                    "flocks.json",
                    f"~/.flocks/plugins/tools/mcp/{name.replace('-', '_')}.yaml",
                ],
            },
        )

    try:
        success = await MCP.connect(name, config)
    except Exception as exc:
        return ToolResult(success=False, error=f"Connection failed: {exc}")

    if not success:
        status = await MCP.status()
        info = status.get(name)
        error = getattr(info, "error", None) if info else None
        if should_allow_unconnected_add(config, error):
            await MCP.remove(name)
            ConfigWriter.add_mcp_server(name, config)
            save_mcp_config(name, config)
            log.info(
                "flocks_mcp.add.deferred",
                {"name": name, "reason": error or "auth_pending"},
            )
            return ToolResult(
                success=True,
                output={
                    "message": (
                        f"MCP server '{name}' added successfully, but it was not connected yet. "
                        "Configure credentials and run connect later."
                    ),
                    "connected": False,
                    "pending_credentials": True,
                    "persisted_to": [
                        "flocks.json",
                        f"~/.flocks/plugins/tools/mcp/{name.replace('-', '_')}.yaml",
                    ],
                    "error": error,
                },
            )
        return ToolResult(
            success=False,
            error=(
                f"Failed to connect to '{name}'. "
                f"{error or 'Check the config and server availability.'}"
            ),
        )

    ConfigWriter.add_mcp_server(name, config)
    save_mcp_config(name, config)

    status = await MCP.status()
    info = status.get(name)
    tools_count = getattr(info, "tools_count", 0) if info else 0

    log.info("flocks_mcp.add.success", {"name": name, "tools_count": tools_count})
    return ToolResult(
        success=True,
        output={
            "message": f"MCP server '{name}' added and connected successfully.",
            "tools_count": tools_count,
            "persisted_to": [
                "flocks.json",
                f"~/.flocks/plugins/tools/mcp/{name.replace('-', '_')}.yaml",
            ],
        },
    )


async def _remove(name: str) -> ToolResult:
    from flocks.config.config_writer import ConfigWriter
    from flocks.mcp import MCP
    from flocks.tool.tool_loader import delete_mcp_config

    removed_config = ConfigWriter.remove_mcp_server(name)

    status = await MCP.status()
    in_memory = name in status
    if in_memory:
        await MCP.remove(name)

    delete_mcp_config(name)

    if not removed_config and not in_memory:
        return ToolResult(
            success=False,
            error=f"MCP server '{name}' not found in config or memory.",
        )

    log.info("flocks_mcp.remove.success", {"name": name})
    return ToolResult(
        success=True,
        output=f"MCP server '{name}' removed successfully.",
    )


async def _connect(name: str) -> ToolResult:
    from flocks.config.config import Config
    from flocks.config.config_writer import ConfigWriter
    from flocks.mcp import MCP

    try:
        config = await Config.get()
        mcp_config = getattr(config, "mcp", None) or {}
        server_config = (
            mcp_config.get(name)
            if isinstance(mcp_config, dict)
            else None
        )
    except Exception as exc:
        return ToolResult(success=False, error=f"Failed to load MCP config: {exc}")

    if server_config is None:
        server_config = ConfigWriter.get_mcp_server(name)

    if not server_config:
        return ToolResult(
            success=False,
            error=f"Server '{name}' not found in flocks.json. Use 'add' to register it first.",
        )

    if hasattr(server_config, "model_dump"):
        server_config = server_config.model_dump()
    elif not isinstance(server_config, dict):
        server_config = dict(server_config)
    server_config = normalize_mcp_config(server_config)

    blocked_reason = get_connect_block_reason(server_config)
    if blocked_reason:
        return ToolResult(success=False, error=blocked_reason)

    timeout_seconds = max(float(server_config.get("timeout", 30.0) or 30.0), 1.0) + 2.0
    # Decide the timeout ourselves: the transport layer may swallow the
    # cancellation raised by wait_for and return False, which used to surface
    # as a generic "Failed to connect" instead of a timeout.
    connect_task = asyncio.ensure_future(MCP.connect(name, server_config))
    done, _pending = await asyncio.wait({connect_task}, timeout=timeout_seconds)
    if connect_task not in done:
        connect_task.cancel()
        await asyncio.gather(connect_task, return_exceptions=True)
        return ToolResult(
            success=False,
            error=f"Connection timed out while connecting to '{name}'.",
        )
    try:
        success = connect_task.result()
    except Exception as exc:
        return ToolResult(success=False, error=f"Connection failed: {exc}")

    if not success:
        status = await MCP.status()
        info = status.get(name)
        error = getattr(info, "error", None) if info else None
        return ToolResult(
            success=False,
            error=(
                f"Failed to connect to '{name}'. "
                f"{error or 'Check the config and server availability.'}"
            ),
        )

    status = await MCP.status()
    info = status.get(name)
    tools_count = getattr(info, "tools_count", 0) if info else 0

    return ToolResult(
        success=True,
        output=f"MCP server '{name}' connected. {tools_count} tools available.",
    )


async def _disconnect(name: str) -> ToolResult:
    from flocks.mcp import MCP

    status = await MCP.status()
    if name not in status:
        return ToolResult(
            success=False,
            error=(
                f"MCP server '{name}' is not in memory "
                "(already disconnected or not found)."
            ),
        )

    try:
        success = await MCP.disconnect(name)
    except Exception as exc:
        return ToolResult(success=False, error=f"Disconnect failed: {exc}")

    if not success:
        return ToolResult(
            success=False,
            error=f"Failed to disconnect from '{name}'.",
        )

    return ToolResult(
        success=True,
        output=f"MCP server '{name}' disconnected.",
    )
