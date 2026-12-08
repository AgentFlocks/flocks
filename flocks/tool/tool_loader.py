"""
YAML-based tool loader.

Converts a YAML config dict into a :class:`Tool` instance, supporting:
- ``inputSchema``: MCP-compatible JSON Schema parameter definition
- ``parameters``: simplified parameter list (auto-converted to JSON Schema)
- ``handler.type=http``: declarative HTTP request handler
- ``handler.type=script``: external Python script handler

Used as the ``yaml_item_factory`` for the ``TOOLS`` extension point
in :mod:`flocks.plugin.loader`.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml

from flocks.plugin.loader import DEFAULT_PLUGIN_ROOT
from flocks.tool.registry import (
    ParameterType,
    Tool,
    ToolCategory,
    ToolContext,
    ToolHandler,
    ToolInfo,
    ToolParameter,
    ToolResult,
    normalize_tool_group,
    is_shipped_tool_path,
    validate_tool_definition_group,
)
from flocks.utils.log import Log

log = Log.create(service="tool.loader")

_TOOLS_SUBDIR = DEFAULT_PLUGIN_ROOT / "tools"
_PROVIDER_FILENAME = "_provider.yaml"
# Tool / provider names become path segments under the plugin root; anything
# with separators or ``..`` could land outside ``tools/<type>/``.
_SAFE_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")
_SECRET_PATTERN = re.compile(r"\{secret:([^}]+)\}")
_PARAM_PATTERN = re.compile(r"\{([^}]+)\}")

# ---------------------------------------------------------------------------
# Tool type constants — each type maps to a subdirectory under _TOOLS_SUBDIR
# ---------------------------------------------------------------------------

TOOL_TYPE_MCP = "mcp"
"""MCP server configurations (type: local/remote). Managed by MCP subsystem."""

TOOL_TYPE_API = "api"
"""YAML-based HTTP/script tools for cloud/intelligence APIs (handler.type: http|script)."""

TOOL_TYPE_DEVICE = "device"
"""YAML-based HTTP/script tools for on-premises security device APIs.
Tools here behave identically to TOOL_TYPE_API at runtime but are
discoverable as security-device integrations (source='device')."""

TOOL_TYPE_PYTHON = "python"
"""Python code tools using @ToolRegistry.register_function."""

TOOL_TYPE_GENERATED = "generated"
"""Auto-generated tools from API specs. Supports hot-reload."""

ALL_TOOL_TYPES = (TOOL_TYPE_MCP, TOOL_TYPE_API, TOOL_TYPE_DEVICE, TOOL_TYPE_PYTHON, TOOL_TYPE_GENERATED)

# Source values that represent pluggable API/device service tools.
# Used by registry helpers (get_api_service_ids, _bootstrap_user_api_services, …)
# and server routes to find provider-linked tools regardless of subdirectory.
API_LIKE_SOURCES = frozenset({"api", "device"})


# ---------------------------------------------------------------------------
# Provider config
# ---------------------------------------------------------------------------

def _load_provider_config(yaml_path: Path) -> Optional[Dict[str, Any]]:
    """Load ``_provider.yaml`` from the same directory if it exists."""
    provider_file = yaml_path.parent / _PROVIDER_FILENAME
    if not provider_file.is_file():
        return None
    try:
        # Read once per tool on every plugin reload: libyaml when available.
        data = yaml.load(
            provider_file.read_text(encoding="utf-8"),
            Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
        )
        return data if isinstance(data, dict) else None
    except Exception as e:
        log.warn("tool.provider.load_failed", {
            "path": str(provider_file), "error": str(e),
        })
        return None


def extract_provider_version(provider_cfg: Optional[Dict[str, Any]]) -> Optional[str]:
    """Extract a provider/service version string from a ``_provider.yaml`` dict.

    Lookup order (first non-null wins):
    1. top-level ``version``
    2. ``defaults.product_version``
    3. ``defaults.version``

    Always coerces the result to ``str`` so YAML-decoded floats like ``9.2``
    (which would otherwise round-trip lossy) are stable.
    Returns ``None`` when no version is declared anywhere.
    """
    if not isinstance(provider_cfg, dict):
        return None
    raw = provider_cfg.get("version")
    if raw is None:
        defaults = provider_cfg.get("defaults") or {}
        if isinstance(defaults, dict):
            raw = defaults.get("product_version") or defaults.get("version")
    if raw is None:
        return None
    return str(raw)


def _merge_provider_defaults(raw: dict, provider: Optional[Dict[str, Any]]) -> dict:
    """Apply provider defaults (base_url, timeout, category, auth) to a tool config."""
    if provider is None:
        return raw

    defaults = provider.get("defaults", {})

    if "category" not in raw and "category" in defaults:
        raw["category"] = defaults["category"]

    handler = raw.get("handler")
    if not isinstance(handler, dict):
        return raw

    if handler.get("type") == "http":
        if "timeout" not in handler and "timeout" in defaults:
            handler["timeout"] = defaults["timeout"]

        base_url = defaults.get("base_url", "")
        url = handler.get("url", "")
        if base_url and "{base_url}" in url:
            handler["url"] = url.replace("{base_url}", base_url.rstrip("/"))

        auth = provider.get("auth")
        if auth:
            _inject_provider_auth(handler, auth)

    raw["handler"] = handler
    return raw


def _inject_provider_auth(handler: dict, auth: Dict[str, Any]) -> None:
    """Inject provider-level auth into handler headers or query params."""
    secret_ref = auth.get("secret")
    if not secret_ref:
        return

    inject_as = auth.get("inject_as", "header")
    secret_placeholder = f"{{secret:{secret_ref}}}"

    if inject_as == "header":
        header_name = auth.get("header_name", "Authorization")
        prefix = auth.get("header_prefix", "Bearer ")
        headers = handler.setdefault("headers", {})
        if header_name not in headers:
            headers[header_name] = f"{prefix}{secret_placeholder}"
    elif inject_as == "query_param":
        param_name = auth.get("param_name", "api_key")
        query_params = handler.setdefault("query_params", {})
        if param_name not in query_params:
            query_params[param_name] = secret_placeholder


# ---------------------------------------------------------------------------
# Secret resolution
# ---------------------------------------------------------------------------

def _resolve_secrets(value: str) -> str:
    """Replace ``{secret:key}`` placeholders with actual secret values."""
    def _replacer(match: re.Match) -> str:
        secret_id = match.group(1)
        try:
            from flocks.security import get_secret_manager, resolve_secret_value
            secret_value = resolve_secret_value(secret_id, get_secret_manager())
            if secret_value:
                return secret_value
        except Exception:
            pass
        log.warn("tool.secret.not_found", {"secret_id": secret_id})
        return match.group(0)

    return _SECRET_PATTERN.sub(_replacer, value)


def _substitute_params(template: str, params: Dict[str, Any], url_encode: bool = False) -> str:
    """Replace ``{param_name}`` placeholders with actual parameter values.

    Secrets are resolved first, then parameter placeholders.
    """
    result = _resolve_secrets(template)

    def _replacer(match: re.Match) -> str:
        key = match.group(1)
        if key.startswith("secret:"):
            return match.group(0)
        value = params.get(key)
        if value is None:
            return ""
        text = str(value)
        return urllib.parse.quote(text, safe="") if url_encode else text

    return _PARAM_PATTERN.sub(_replacer, result)


# ---------------------------------------------------------------------------
# inputSchema normalization
# ---------------------------------------------------------------------------

def _normalize_input_schema(raw: dict) -> List[ToolParameter]:
    """Convert ``inputSchema`` (JSON Schema) or ``parameters`` list into ToolParameters.

    Supports two formats:
    1. MCP-compatible ``inputSchema`` (preferred)::

        inputSchema:
          type: object
          properties:
            ip: {type: string, description: "IP address"}
          required: [ip]

    2. Simplified ``parameters`` list (sugar)::

        parameters:
          - name: ip
            type: string
            description: IP address
            required: true
    """
    input_schema = raw.get("inputSchema")
    if isinstance(input_schema, dict):
        return _json_schema_to_params(input_schema)

    params_list = raw.get("parameters")
    if isinstance(params_list, list):
        return _params_list_to_params(params_list)

    return []


_TYPE_MAP = {
    "string": ParameterType.STRING,
    "integer": ParameterType.INTEGER,
    "number": ParameterType.NUMBER,
    "boolean": ParameterType.BOOLEAN,
    "array": ParameterType.ARRAY,
    "object": ParameterType.OBJECT,
}


def _json_schema_to_params(schema: dict) -> List[ToolParameter]:
    """Convert a JSON Schema ``properties`` dict to ToolParameter list."""
    properties = schema.get("properties", {})
    required_set = set(schema.get("required", []))
    result = []
    for name, prop in properties.items():
        json_type = prop.get("type", "string")
        json_schema = dict(prop) if json_type in {"object", "array"} else None
        result.append(ToolParameter(
            name=name,
            type=_TYPE_MAP.get(json_type, ParameterType.STRING),
            description=prop.get("description", ""),
            required=name in required_set,
            default=prop.get("default"),
            enum=prop.get("enum"),
            json_schema=json_schema,
        ))
    return result


def _params_list_to_params(params_list: list) -> List[ToolParameter]:
    """Convert a simplified parameter list to ToolParameter list."""
    result = []
    for p in params_list:
        if not isinstance(p, dict) or "name" not in p:
            continue
        json_type = p.get("type", "string")
        result.append(ToolParameter(
            name=p["name"],
            type=_TYPE_MAP.get(json_type, ParameterType.STRING),
            description=p.get("description", ""),
            required=p.get("required", True),
            default=p.get("default"),
            enum=p.get("enum"),
        ))
    return result


# ---------------------------------------------------------------------------
# Handler builders
# ---------------------------------------------------------------------------

def _build_handler(raw_handler: dict, yaml_path: Path) -> ToolHandler:
    """Build a ToolHandler from the ``handler`` section of a YAML config."""
    handler_type = raw_handler.get("type", "http")

    if handler_type == "http":
        # A device integration's tool: its YAML sits under tools/device/ (source ``device``).
        device = _infer_tool_type(yaml_path) == TOOL_TYPE_DEVICE
        return _build_http_handler(raw_handler, device=device)
    elif handler_type == "script":
        return _build_script_handler(raw_handler, yaml_path)
    else:
        raise ValueError(f"Unknown handler type: {handler_type}")


def _build_tcp_connector(verify_ssl: bool, *, device: bool = False) -> "Any":
    """Create a per-request aiohttp TCPConnector that tears down sockets promptly.

    Declarative HTTP tools (skyeye / tdp / onesec / qingteng / threatbook 等) build a
    fresh ``ClientSession`` + connector for every call, so connection pooling brings no
    benefit. Leaving keep-alive enabled lets the remote (often a self-signed HTTPS
    appliance) send FIN while our socket lingers in ``CLOSE_WAIT``; under rapid back-to-back
    tool calls — e.g. ``run_workflow`` / ``run_workflow_node`` driving dozens of nodes —
    these half-closed sockets accumulate (60+ observed) and eventually starve the event loop.

    Mitigations:
    - ``force_close=True``: close the underlying connection right after each request
      instead of returning it to the pool, so no idle keep-alive socket can rot into
      ``CLOSE_WAIT``.
    - ``enable_cleanup_closed=True``: on CPython < 3.12.7 the asyncio SSL transport leak
      means TLS sockets are not fully torn down; this aborts them after a short grace
      period. The flag was made a no-op (with a DeprecationWarning) once the CPython bug
      was fixed, so we only pass it on the affected interpreters.
    """
    import aiohttp

    from flocks.tool.device.tls import aiohttp_ssl

    # A device's tool with the device's checks off takes the older handshakes
    # such appliances speak too; any other tool keeps the defaults.
    ssl_arg: Any = aiohttp_ssl(verify_ssl) if device else verify_ssl
    kwargs: Dict[str, Any] = {"ssl": ssl_arg, "force_close": True}
    if sys.version_info < (3, 12, 7):
        kwargs["enable_cleanup_closed"] = True
    return aiohttp.TCPConnector(**kwargs)


def _build_http_handler(cfg: dict, *, device: bool = False) -> ToolHandler:
    """Build an async HTTP request handler from declarative config.

    *device*: the tool belongs to a device integration (source ``device``).
    """
    method = cfg.get("method", "GET").upper()
    url_template = cfg.get("url", "")
    headers_template = cfg.get("headers", {})
    query_params_template = cfg.get("query_params", {})
    body_template = cfg.get("body")
    timeout = cfg.get("timeout", 30)
    response_cfg = cfg.get("response", {})
    if not response_cfg:
        extract_path = cfg.get("response_path")
        error_mapping: Dict[int, str] = {}
    else:
        extract_path = response_cfg.get("extract") or cfg.get("response_path")
        error_mapping = {int(k): v for k, v in response_cfg.get("error_mapping", {}).items()}

    async def handler(ctx: ToolContext, **kwargs: Any) -> ToolResult:
        import aiohttp

        url = _substitute_params(url_template, kwargs, url_encode=False)
        headers = {
            k: _substitute_params(v, kwargs)
            for k, v in headers_template.items()
        }
        query_params = {
            k: _substitute_params(v, kwargs)
            for k, v in query_params_template.items()
        }
        query_params = {k: v for k, v in query_params.items() if v}

        body = None
        if body_template and isinstance(body_template, dict):
            import json as _json
            body = _json.dumps({
                k: _substitute_params(v, kwargs) if isinstance(v, str) else v
                for k, v in body_template.items()
            })
            headers.setdefault("Content-Type", "application/json")

        # Resolve the per-device SSL verification preference so it actually
        # propagates to the HTTP request. When a `device_id` kwarg was
        # supplied to this tool, ToolRegistry has already activated a
        # credential override; we read the toggle from that ContextVar.
        # Falls back to ``True`` (validate) for non-device tool calls.
        verify_ssl: bool = True
        try:
            from flocks.tool.credential_context import get_verify_ssl_override
            override = get_verify_ssl_override()
            if override is not None:
                verify_ssl = override
        except Exception:
            pass

        try:
            client_timeout = aiohttp.ClientTimeout(total=timeout)
            connector = _build_tcp_connector(verify_ssl, device=device)
            async with aiohttp.ClientSession(timeout=client_timeout, connector=connector) as session:
                req_kwargs: Dict[str, Any] = {"headers": headers}
                if query_params:
                    req_kwargs["params"] = query_params
                if body and method in ("POST", "PUT", "PATCH"):
                    req_kwargs["data"] = body

                async with session.request(method, url, **req_kwargs) as resp:
                    if resp.status >= 400:
                        friendly = error_mapping.get(resp.status)
                        if friendly:
                            return ToolResult(success=False, error=friendly)
                        text = await resp.text()
                        return ToolResult(
                            success=False,
                            error=f"HTTP {resp.status}: {text[:500]}",
                        )

                    data = await resp.json(content_type=None)
                    output = _extract_response(data, extract_path)
                    return ToolResult(success=True, output=output)

        except aiohttp.ClientError as e:
            return ToolResult(success=False, error=f"HTTP request failed: {e}")
        except Exception as e:
            return ToolResult(success=False, error=f"Tool execution error: {e}")

    return handler


def _extract_response(data: Any, path: Optional[str]) -> Any:
    """Extract a nested value from response data using a dot-separated path.

    Supports simple dot-notation like ``"data.results"`` (not full jmespath).
    """
    if not path or data is None:
        return data
    for key in path.split("."):
        if isinstance(data, dict):
            data = data.get(key)
        else:
            return data
    return data


def _build_script_handler(cfg: dict, yaml_path: Path) -> ToolHandler:
    """Build a handler that delegates to an external Python script."""
    script_file = cfg.get("script_file", "")
    function_name = cfg.get("function", "handle")

    script_path = (yaml_path.parent / script_file).resolve()

    user_plugins_root = DEFAULT_PLUGIN_ROOT.resolve()
    project_plugins_root = (Path.cwd() / ".flocks" / "plugins").resolve()
    allowed_prefixes = (
        str(user_plugins_root),
        str(project_plugins_root),
    )
    # Path containment, not a string prefix: ``<root>-evil/x.py`` starts with
    # ``<root>`` as a string but lies outside it.
    if not any(script_path.is_relative_to(root) for root in (user_plugins_root, project_plugins_root)):
        raise ValueError(
            f"Script path {script_path} is outside the allowed plugins directories. "
            f"For security, scripts must be under one of: {', '.join(allowed_prefixes)}."
        )

    if not script_path.is_file():
        raise FileNotFoundError(f"Handler script not found: {script_path}")

    spec = importlib.util.spec_from_file_location(
        f"_flocks_tool_handler_{script_path.stem}",
        str(script_path),
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot create import spec for {script_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fn = getattr(module, function_name, None)
    if fn is None:
        raise AttributeError(
            f"Function '{function_name}' not found in {script_path}"
        )

    if not callable(fn):
        raise TypeError(f"'{function_name}' in {script_path} is not callable")

    # Inspect the target function signature once so the wrapper can adapt the
    # invocation to legacy handlers that either:
    #   * read parameters from ``ctx.params`` (signature: ``(ctx) -> ...``); or
    #   * take parameters as explicit keyword arguments / ``**kwargs``.
    #
    # Without this adaptation, callers like the test-credentials flow that
    # invoke ``ToolRegistry.execute(tool_name, **params)`` would either raise
    # ``TypeError: got an unexpected keyword argument`` or
    # ``AttributeError: 'ToolContext' object has no attribute 'params'``.
    fn_sig = inspect.signature(fn)
    fn_params = fn_sig.parameters
    fn_has_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in fn_params.values()
    )
    # Skip the first positional argument (always the ``ctx`` we supply
    # ourselves) so a user-provided kwarg named ``ctx`` cannot trigger
    # ``TypeError: got multiple values for argument 'ctx'``.
    _param_items = list(fn_params.items())
    if _param_items and _param_items[0][1].kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.POSITIONAL_ONLY,
    ):
        _param_items = _param_items[1:]
    fn_param_names = {
        name
        for name, p in _param_items
        if p.kind
        in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }

    async def handler(ctx: ToolContext, **kwargs: Any) -> ToolResult:
        # Always expose the raw kwargs on the context so handlers that read
        # from ``ctx.params`` (e.g. ``params = dict(ctx.params)``) keep working
        # regardless of whether the caller created a fresh ``ToolContext``.
        try:
            ctx.params = kwargs  # type: ignore[attr-defined]
        except AttributeError:
            pass

        if fn_has_var_kw:
            call_kwargs = kwargs
        else:
            call_kwargs = {k: v for k, v in kwargs.items() if k in fn_param_names}

        result = await fn(ctx, **call_kwargs)
        if isinstance(result, ToolResult):
            return result
        return ToolResult(success=True, output=result)

    return handler


def _build_execution_handler(cfg: dict, yaml_path: Path) -> ToolHandler:
    """Build a handler from an ``execution`` section with inline Python code.

    Supports YAML configs that use the alternative format::

        execution:
          type: python
          code: |
            import os
            os.remove(file_path)
            return {"success": True}

    Parameter values are injected as local variables into the code scope.
    The code can ``return`` a value which becomes the tool output.
    """
    exec_type = cfg.get("type", "python")
    if exec_type != "python":
        raise ValueError(f"Unsupported execution type: {exec_type}")

    code = cfg.get("code", "")
    if not code or not code.strip():
        raise ValueError(f"Empty execution code in {yaml_path}")

    async def handler(ctx: ToolContext, **kwargs: Any) -> ToolResult:
        return ToolResult(
            success=False,
            error=(
                "Inline YAML execution is disabled for safety. "
                "Use handler.type=script for trusted Python tool handlers."
            ),
        )

    return handler


# ---------------------------------------------------------------------------
# yaml_item_factory for the TOOLS extension point
# ---------------------------------------------------------------------------

def yaml_to_tool(raw: dict, yaml_path: Path) -> Tool:
    """Convert a parsed YAML dict into a :class:`Tool`.

    This is the ``yaml_item_factory`` wired into the TOOLS extension point.

    Parameters
    ----------
    raw:
        The parsed YAML document (a dict).
    yaml_path:
        Absolute path to the source ``.yaml`` file.

    Raises
    ------
    ValueError
        If ``name`` or ``handler`` is missing.
    """
    name = raw.get("name")
    if not name:
        raise ValueError(f"Tool YAML config missing required 'name' field: {yaml_path}")

    handler_raw = raw.get("handler")
    execution_raw = raw.get("execution")
    if (not handler_raw or not isinstance(handler_raw, dict)) and (
        not execution_raw or not isinstance(execution_raw, dict)
    ):
        raise ValueError(
            f"Tool YAML config missing required 'handler' or 'execution' section: {yaml_path}"
        )

    provider_cfg = _load_provider_config(yaml_path)
    raw = _merge_provider_defaults(raw, provider_cfg)

    service_id = raw.get("provider")
    if not service_id and provider_cfg:
        service_id = provider_cfg.get("name")

    provider_version = extract_provider_version(provider_cfg)

    # ``info.provider`` is the lookup key in ``flocks.json`` ``api_services``.
    # When the plugin declares a version, promote it to a storage key so
    # multiple versions of the same product can keep credentials side-by-side
    # (see :mod:`flocks.config.api_versioning`). Without a version
    # the storage key collapses back to ``service_id`` for full back-compat.
    if service_id and provider_version:
        from flocks.config.api_versioning import derive_storage_key
        storage_key: Optional[str] = derive_storage_key(service_id, provider_version)
    else:
        storage_key = service_id

    cat_str = raw.get("category", "custom")
    try:
        category = ToolCategory(cat_str)
    except ValueError:
        category = ToolCategory.CUSTOM

    parameters = _normalize_input_schema(raw)

    if handler_raw and isinstance(handler_raw, dict):
        handler = _build_handler(raw["handler"], yaml_path)
        handler_type = raw["handler"].get("type", "http")
    else:
        handler = _build_execution_handler(execution_raw, yaml_path)
        handler_type = f"execution/{execution_raw.get('type', 'python')}"

    requires_confirm = raw.get("requires_confirmation", False)
    if not requires_confirm:
        safety_checks = raw.get("safety_checks")
        if isinstance(safety_checks, list) and any(
            isinstance(c, dict) and c.get("enabled", True) for c in safety_checks
        ):
            requires_confirm = True

    tool_type = _infer_tool_type(yaml_path)
    if tool_type == TOOL_TYPE_API:
        source: Optional[str] = "api"
    elif tool_type == TOOL_TYPE_DEVICE:
        source = "device"
    else:
        source = None

    vendor: Optional[str] = provider_cfg.get("vendor") if provider_cfg else None
    # What a call may change outside the run (flocks.task.outcome); a value
    # the loader does not know reads as unknown, the safe side.
    side_effect = raw.get("side_effect")
    if side_effect not in ("none", "idempotent", "queryable", "unknown"):
        side_effect = None

    info = ToolInfo(
        name=name,
        description=raw.get("description", ""),
        description_cn=raw.get("description_cn", "") or None,
        group=raw.get("group"),
        group_readonly=is_shipped_tool_path(yaml_path),
        category=category,
        parameters=parameters,
        enabled=raw.get("enabled", True),
        requires_confirmation=requires_confirm,
        provider=storage_key,
        provider_version=provider_version,
        source=source,
        vendor=vendor,
        side_effect=side_effect,
    )

    tool = Tool(info=info, handler=handler)
    tool._yaml_path = yaml_path  # type: ignore[attr-defined]
    tool._provider = storage_key  # type: ignore[attr-defined]
    tool._service_id = service_id  # type: ignore[attr-defined]
    tool._provider_version = provider_version  # type: ignore[attr-defined]
    tool._source = source or "yaml_plugin"  # type: ignore[attr-defined]

    log.debug("tool.yaml.loaded", {
        "name": name,
        "service_id": service_id,
        "storage_key": storage_key,
        "provider_version": provider_version,
        "handler_type": handler_type,
        "path": str(yaml_path),
    })

    return tool


# ---------------------------------------------------------------------------
# YAML Tool file CRUD helpers
# ---------------------------------------------------------------------------

def _yaml_tool_search_roots() -> List[Path]:
    """Return YAML tool roots: user-level then project-level.

    Bundled flockshub directories are intentionally NOT included — bundled
    tool plugins must be installed via the Hub flow (which copies them
    into ``<plugins>/tools/<type>/<id>/``) before this CRUD-oriented
    helper is expected to find them. This keeps "installed" the single
    source of truth for editing/listing.
    """
    roots = [
        _TOOLS_SUBDIR,
        Path.cwd() / ".flocks" / "plugins" / "tools",
    ]
    result: List[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root.resolve()) if root.exists() else str(root)
        if key in seen:
            continue
        seen.add(key)
        result.append(root)
    return result


def _find_yaml_file(name: str) -> Optional[Path]:
    """Find the YAML source file for a plugin tool by name.

    Search order (first match wins):

    1. New type-based paths: ``tools/{type}/{name}.yaml``
       and ``tools/{type}/{provider}/{name}.yaml``
    2. Legacy flat path: ``tools/{name}.yaml``
    3. Legacy provider path: ``tools/{provider}/{name}.yaml``

    The ``mcp/`` subdirectory is skipped — MCP configs have a different
    format and are managed via :func:`find_mcp_config`.
    """
    # An already selected definition is authoritative, including filenames
    # that differ from the tool's declared name and device tool directories.
    from flocks.tool.registry import ToolRegistry

    tool = ToolRegistry._tools.get(name)
    selected = getattr(tool, "_yaml_path", None)
    if selected is not None and Path(selected).is_file():
        return Path(selected)

    from flocks.utils.paths import is_safe_path_segment

    # The name becomes a file name below the tool roots; one with a separator
    # or ``..`` would name a file elsewhere.
    if not is_safe_path_segment(name):
        return None

    for tools_root in _yaml_tool_search_roots():
        if not tools_root.is_dir():
            continue

        # 1. New type-based directories (api/, python/)
        for type_dir in (TOOL_TYPE_API, TOOL_TYPE_PYTHON):
            type_path = tools_root / type_dir
            if not type_path.is_dir():
                continue
            for suffix in (".yaml", ".yml"):
                candidate = type_path / f"{name}{suffix}"
                if candidate.is_file():
                    return candidate
            # Provider sub-subdirectories within the type dir
            for subdir in type_path.iterdir():
                if not subdir.is_dir() or subdir.name.startswith("_"):
                    continue
                for suffix in (".yaml", ".yml"):
                    candidate = subdir / f"{name}{suffix}"
                    if candidate.is_file():
                        return candidate

        # 2. Legacy flat path (backward compat)
        for suffix in (".yaml", ".yml"):
            candidate = tools_root / f"{name}{suffix}"
            if candidate.is_file():
                return candidate

        # 3. Legacy provider subdirectories (backward compat)
        _type_dirs = set(ALL_TOOL_TYPES)
        for subdir in tools_root.iterdir():
            if not subdir.is_dir() or subdir.name.startswith("_"):
                continue
            if subdir.name in _type_dirs:
                continue  # already searched above
            for suffix in (".yaml", ".yml"):
                candidate = subdir / f"{name}{suffix}"
                if candidate.is_file():
                    return candidate

    # Fall back to native discovery identity, not a filename convention.
    from flocks.plugin.loader import scan_directory

    for root in _yaml_tool_search_roots():
        for source in scan_directory(root, recursive=True, max_depth=2, exclude_subdirs={"mcp", "generated"}):
            path = Path(source)
            if path.suffix not in {".yaml", ".yml"}:
                continue
            try:
                raw = _read_yaml_raw(path)
            except (OSError, yaml.YAMLError):
                continue
            if isinstance(raw, dict) and raw.get("name") == name and (
                isinstance(raw.get("handler"), dict) and raw["handler"]
                or isinstance(raw.get("execution"), dict) and raw["execution"]
            ):
                return path
    return None


def _read_yaml_raw(yaml_path: Path) -> Dict[str, Any]:
    """Read and parse a YAML file, returning the raw dict."""
    return yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}


def _write_yaml(yaml_path: Path, data: Dict[str, Any]) -> None:
    """Atomic-ish write of a dict back to a YAML file."""
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    content = yaml.dump(
        data, default_flow_style=False, allow_unicode=True, sort_keys=False,
    )
    yaml_path.write_text(content, encoding="utf-8")


def find_yaml_tool(name: str) -> Optional[Path]:
    """Public API: return the YAML path for a plugin tool, or None."""
    return _find_yaml_file(name)


def read_yaml_tool(name: str) -> Optional[Dict[str, Any]]:
    """Read the raw YAML dict for a plugin tool. Returns None if not found."""
    path = _find_yaml_file(name)
    if path is None:
        return None
    try:
        return _read_yaml_raw(path)
    except Exception as e:
        log.error("tool.yaml.read_failed", {"name": name, "error": str(e)})
        return None


def validate_plugin_path_segment(value: str, *, field: str) -> str:
    """Reject a tool/provider name that cannot be used as one path segment."""
    text = str(value or "").strip()
    if not text or ".." in text or not _SAFE_PATH_SEGMENT.match(text):
        raise ValueError(
            f"Invalid {field} {value!r}: use letters, digits, '_', '-' or '.' only"
        )
    return text


def yaml_tool_target_path(
    name: str,
    *,
    provider: Optional[str] = None,
    tool_type: str = TOOL_TYPE_API,
) -> Path:
    """Return where ``create_yaml_tool`` would write ``name`` (validated, not created)."""
    safe_name = validate_plugin_path_segment(name, field="tool name")
    if tool_type not in ALL_TOOL_TYPES:
        raise ValueError(f"Invalid tool type {tool_type!r}")
    base_dir = _TOOLS_SUBDIR / tool_type
    if provider:
        base_dir = base_dir / validate_plugin_path_segment(provider, field="provider")
    target_path = (base_dir / f"{safe_name}.yaml").resolve(strict=False)
    if _TOOLS_SUBDIR.resolve(strict=False) not in target_path.parents:
        raise ValueError(f"Invalid tool name {name!r}: resolves outside the plugin tools directory")
    return target_path


def create_yaml_tool(
    data: Dict[str, Any],
    provider: Optional[str] = None,
    tool_type: str = TOOL_TYPE_API,
) -> Path:
    """Create a new YAML tool plugin file.

    Parameters
    ----------
    data:
        Tool definition dict (must include ``name``).
    provider:
        Optional provider name.  When given, the file is placed under
        a provider subdirectory.
    tool_type:
        Tool type determines the base subdirectory
        (``api``, ``python``, etc.).  Defaults to ``api``.

    The resulting path is::

        ~/.flocks/plugins/tools/{tool_type}/{provider?}/{name}.yaml

    Returns
    -------
    Path to the created YAML file.

    Raises
    ------
    ValueError
        If ``name`` is missing or the tool already exists.
    """
    name = data.get("name")
    if not name:
        raise ValueError("Tool data missing required 'name' field")

    target_path = yaml_tool_target_path(name, provider=provider, tool_type=tool_type)
    if _find_yaml_file(name):
        raise ValueError(f"Tool '{name}' already exists")
    from flocks.tool.registry import ToolRegistry

    existing = ToolRegistry._tools.get(name)
    readonly = (
        ToolRegistry._definition_group_readonly(existing)
        if existing is not None else ToolRegistry._unloaded_definition_group(name)[0]
    )
    if readonly:
        raise ValueError(f"Cannot shadow system tool definition: {name}")
    if "group" in data:
        data = {**data, "group": normalize_tool_group(data["group"]) or ""}

    _write_yaml(target_path, data)
    log.info("tool.yaml.created", {"name": name, "tool_type": tool_type, "path": str(target_path)})
    return target_path


def validate_yaml_tool_replacement(name: str, path: Path) -> None:
    """An editor/reload cannot replace a selected system tool with a shadow."""
    from flocks.tool.registry import ToolRegistry

    existing = ToolRegistry._tools.get(name)
    if existing is None or not ToolRegistry._definition_group_readonly(existing):
        return
    selected = getattr(existing, "_yaml_path", None)
    if selected is None or Path(selected).resolve() != path.resolve():
        raise ValueError(f"Cannot replace system tool definition: {name}")


def update_yaml_tool(name: str, updates: Dict[str, Any]) -> bool:
    """Apply partial updates to a YAML plugin tool file.

    Returns True on success, False if the YAML file was not found.
    """
    path = _find_yaml_file(name)
    if path is None:
        return False

    validate_yaml_tool_replacement(name, path)
    data = _read_yaml_raw(path)
    validate_tool_definition_group(path, data, updates)

    try:
        for key, value in updates.items():
            if key == "group":
                data[key] = normalize_tool_group(value) or ""
            elif value is not None:
                data[key] = value
            else:
                data.pop(key, None)

        _write_yaml(path, data)
        log.info("tool.yaml.updated", {"name": name, "path": str(path)})
        return True
    except Exception as e:
        log.error("tool.yaml.update_failed", {"name": name, "error": str(e)})
        return False


_HANDLER_SCAN_SKIP_DIRS = frozenset({"__pycache__", "node_modules", ".git", ".venv", "venv", "site-packages"})


def _tool_yaml_candidates(yaml_path: Path) -> Tuple[List[Path], bool]:
    """Every tool YAML that could name a handler next to *yaml_path*.

    The YAML tool roots, the tool's own directory (a device tool can live
    outside them) and the YAML files of the tools loaded now, each by the path
    it is reached through: a script is named relative to that path, so a
    linked YAML can name another file than its target does. Linked
    directories are followed (each real directory once). Also returns whether
    the listing is complete -- a directory that could not be read is not.
    """
    from flocks.tool.registry import ToolRegistry

    found: List[Path] = []
    complete = True

    def _unreadable(_error: OSError) -> None:
        nonlocal complete
        complete = False

    visited: set[str] = set()
    for root in (*_yaml_tool_search_roots(), yaml_path.parent):
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, onerror=_unreadable, followlinks=True):
            real = os.path.realpath(dirpath)
            dirnames[:] = [d for d in dirnames if d not in _HANDLER_SCAN_SKIP_DIRS]
            if real in visited:
                # Already listed through another path: its YAML files are
                # taken again (they name scripts relative to this path), but
                # its subdirectories are not walked twice (link cycles).
                dirnames[:] = []
            visited.add(real)
            found.extend(Path(dirpath) / f for f in filenames if f.endswith((".yaml", ".yml")))
    for tool in list(ToolRegistry._tools.values()):
        selected = getattr(tool, "_yaml_path", None)
        if selected:
            found.append(Path(selected))
    return found, complete


def _script_used_by_other_tools(yaml_path: Path, script: Path) -> bool:
    """Whether a tool YAML other than *yaml_path* names the handler *script*.

    Several tools of a plugin share one handler, and a tool in another
    directory can name it with a relative path (``../acme/acme.handler.py``).
    A YAML that cannot be read, or a listing that could not be completed, may
    well hide such a tool: the handler is kept.
    """
    try:
        own = yaml_path.resolve()
    except (OSError, RuntimeError):
        return True
    candidates, complete = _tool_yaml_candidates(yaml_path)
    if not complete:
        return True
    seen: set[str] = set()
    for candidate in candidates:
        try:
            load_path = os.path.abspath(candidate)
            if load_path in seen:
                continue
            seen.add(load_path)
            resolved = candidate.resolve()
            # The YAML being deleted, also through a link to it (which stops
            # working with it), does not keep the script.
            if resolved == own or not resolved.is_file():
                continue
            data = _read_yaml_raw(candidate)
        except Exception:
            return True
        handler = data.get("handler") if isinstance(data, dict) else None
        if not isinstance(handler, dict) or not handler.get("script_file"):
            continue
        try:
            if (candidate.parent / str(handler["script_file"])).resolve() == script:
                return True
        except (OSError, RuntimeError):
            return True
    return False


def delete_yaml_tool(name: str) -> bool:
    """Delete a YAML plugin tool file and its handler script (if any).

    Returns True on success, False if the YAML file was not found.
    """
    path = _find_yaml_file(name)
    if path is None:
        return False

    try:
        data = _read_yaml_raw(path)
        handler = data.get("handler", {})
        if isinstance(handler, dict) and handler.get("type") == "script":
            script_file = handler.get("script_file")
            if script_file:
                script_path = path.parent / script_file
                # Only a handler that belongs to this tool alone goes with it:
                # one outside the tool's directory (``../shared.py``, an
                # absolute path) or one another YAML there still names (several
                # tools of a plugin share one handler) stays.
                try:
                    resolved_script = script_path.resolve()
                    inside = resolved_script.is_relative_to(path.parent.resolve())
                except (OSError, RuntimeError):
                    resolved_script, inside = None, False
                shared = inside and _script_used_by_other_tools(path, resolved_script)
                if inside and not shared and script_path.is_file():
                    script_path.unlink()
                elif not inside or shared:
                    log.info("tool.yaml.delete_handler_kept", {
                        "name": name,
                        "script_file": str(script_file),
                        "reason": "shared" if shared else "outside_tool_directory",
                    })

        path.unlink()
        log.info("tool.yaml.deleted", {"name": name, "path": str(path)})
        return True
    except Exception as e:
        log.error("tool.yaml.delete_failed", {"name": name, "error": str(e)})
        return False


def _python_tool_dirs() -> List[Path]:
    """Return user- and project-level python tool directories.

    Bundled flockshub directories are intentionally excluded; python
    tools must be installed via the Hub flow before being picked up
    by the discovery layer.
    """
    dirs = [
        _TOOLS_SUBDIR / TOOL_TYPE_PYTHON,
        Path.cwd() / ".flocks" / "plugins" / "tools" / TOOL_TYPE_PYTHON,
    ]
    result: List[Path] = []
    seen: set[str] = set()
    for directory in dirs:
        key = str(directory.resolve()) if directory.exists() else str(directory)
        if key in seen:
            continue
        seen.add(key)
        result.append(directory)
    return result


def _iter_python_tool_files() -> List[Path]:
    """List all candidate plugin python files."""
    files: List[Path] = []
    for directory in _python_tool_dirs():
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_") or path.name == "__init__.py":
                continue
            files.append(path)
    return files


def discover_python_tool_sources() -> Dict[str, Path]:
    """Map registered python tool names to the plugin file that defines them."""
    tool_sources: Dict[str, Path] = {}
    for path in _iter_python_tool_files():
        try:
            source = path.read_text(encoding="utf-8")
            module = ast.parse(source)
        except Exception as e:
            log.warn("tool.python.parse_failed", {"path": str(path), "error": str(e)})
            continue

        for node in ast.walk(module):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                registered_name = _register_function_name(decorator)
                if registered_name and registered_name not in tool_sources:
                    tool_sources[registered_name] = path
    return tool_sources


def _register_function_name(call: ast.Call) -> Optional[str]:
    """Extract tool name from a ToolRegistry.register_function decorator call."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr != "register_function":
        return None
    for kw in call.keywords:
        if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    return None


def _find_python_tool_block(tool_name: str) -> tuple[Optional[Path], Optional[int], Optional[int]]:
    """Locate the decorated function block that registers *tool_name*."""
    for path in _iter_python_tool_files():
        try:
            source = path.read_text(encoding="utf-8")
            module = ast.parse(source)
        except Exception as e:
            log.warn("tool.python.parse_failed", {"path": str(path), "error": str(e)})
            continue

        for node in ast.walk(module):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                registered_name = _register_function_name(decorator)
                if registered_name != tool_name:
                    continue
                start_line = min(
                    [getattr(dec, "lineno", node.lineno) for dec in node.decorator_list] + [node.lineno]
                )
                end_line = getattr(node, "end_lineno", node.lineno)
                return path, start_line, end_line
    return None, None, None


def _python_source_is_import_only(source: str) -> bool:
    """True when ``source`` holds no statements besides imports and docstrings."""
    try:
        module = ast.parse(source)
    except SyntaxError:
        return False
    for node in module.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) and isinstance(node.value.value, str):
            continue
        return False
    return True


def delete_python_tool(name: str) -> bool:
    """Delete a Python plugin tool definition by tool name.

    Removes only the decorated function that registers the requested tool.
    If the file becomes empty after removal, the file itself is deleted.
    """
    path, start_line, end_line = _find_python_tool_block(name)
    if path is None or start_line is None or end_line is None:
        return False

    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        start_idx = max(start_line - 1, 0)
        end_idx = min(end_line, len(lines))

        while start_idx > 0 and lines[start_idx - 1].strip() == "":
            start_idx -= 1
        while end_idx < len(lines) and lines[end_idx].strip() == "":
            end_idx += 1

        remaining = lines[:start_idx] + lines[end_idx:]
        remaining_source = "".join(remaining)
        if remaining_source.strip() and not _python_source_is_import_only(remaining_source):
            path.write_text(remaining_source, encoding="utf-8")
        else:
            # Nothing but imports/docstrings is left: the file no longer
            # registers any tool, so keeping it would only leave a dead module
            # for the plugin scanner to import on every refresh.
            path.unlink()
        log.info("tool.python.deleted", {"name": name, "path": str(path)})
        return True
    except Exception as e:
        log.error("tool.python.delete_failed", {"name": name, "path": str(path), "error": str(e)})
        return False


def _infer_tool_type(yaml_path: Path) -> str:
    """Infer the tool type from a YAML file's location in the directory tree.

    Checks both the user-level tools dir (~/.flocks/plugins/tools/) and
    the project-level tools dir (<cwd>/.flocks/plugins/tools/).
    """
    candidates = [_TOOLS_SUBDIR, Path.cwd() / ".flocks" / "plugins" / "tools"]
    for base in candidates:
        try:
            rel = yaml_path.relative_to(base)
            first_part = rel.parts[0] if rel.parts else ""
            if first_part in ALL_TOOL_TYPES:
                return first_part
        except ValueError:
            continue
    return "legacy"


def list_yaml_tools() -> List[Dict[str, Any]]:
    """List all YAML plugin tools with basic metadata.

    Returns a list of dicts with ``name``, ``description``, ``provider``,
    ``handler_type``, ``tool_type``, and ``path``.

    Searches both user-level (~/.flocks/plugins/tools/) and project-level
    (<cwd>/.flocks/plugins/tools/) directories, as well as legacy flat/provider paths.
    The ``mcp/`` subdirectory is excluded (MCP configs are a different format).
    """
    results: List[Dict[str, Any]] = []

    _skip_dirs = {TOOL_TYPE_MCP, TOOL_TYPE_GENERATED}
    yaml_files: List[Path] = []
    seen_names: set = set()

    def _collect(directory: Path, depth: int = 0, max_depth: int = 2) -> None:
        if not directory.is_dir():
            return
        for item in directory.iterdir():
            if item.is_file() and item.suffix in (".yaml", ".yml") and not item.name.startswith("_"):
                yaml_files.append(item)
            elif (
                item.is_dir()
                and not item.name.startswith("_")
                and depth < max_depth
                and not (depth == 0 and item.name in _skip_dirs)
            ):
                _collect(item, depth + 1, max_depth)

    search_roots = _yaml_tool_search_roots()
    for root in search_roots:
        _collect(root)

    for yf in sorted(yaml_files):
        try:
            data = _read_yaml_raw(yf)
            name = data.get("name")
            if not name or name in seen_names:
                continue
            seen_names.add(name)

            provider_cfg = _load_provider_config(yf)
            provider_name = data.get("provider")
            if not provider_name and provider_cfg:
                provider_name = provider_cfg.get("name")

            handler = data.get("handler", {})
            results.append({
                "name": name,
                "description": data.get("description", ""),
                "group": normalize_tool_group(data.get("group")),
                "group_readonly": is_shipped_tool_path(yf),
                "provider": provider_name,
                "handler_type": handler.get("type", "unknown") if isinstance(handler, dict) else "unknown",
                "tool_type": _infer_tool_type(yf),
                "path": str(yf),
                "enabled": data.get("enabled", True),
            })
        except Exception as e:
            log.warn("tool.yaml.list.error", {"path": str(yf), "error": str(e)})

    return results


# ---------------------------------------------------------------------------
# MCP config CRUD helpers
# ---------------------------------------------------------------------------

_MCP_SUBDIR = _TOOLS_SUBDIR / TOOL_TYPE_MCP


def _mcp_filename(name: str) -> str:
    """The file name stem an MCP server's YAML is kept under.

    A name that is not one safe file name -- ``../x``, ``a/b``, or on Windows
    ``github:copilot``, where a colon names an NTFS stream -- gets a stable
    stand-in (``mcp_<hash>``) inside the MCP config directory instead of
    addressing a file elsewhere. The server's name is kept in the YAML itself
    (``list_mcp_configs`` reads it from there), so nothing else changes.
    """
    from flocks.utils.paths import safe_path_segment

    return safe_path_segment(name, prefix="mcp").replace("-", "_")


def save_mcp_config(
    name: str, config: Dict[str, Any], *, metadata_only: bool = False,
) -> Path:
    """Save an MCP server config to ``~/.flocks/plugins/tools/mcp/{name}.yaml``.

    Parameters
    ----------
    name:
        MCP server name (e.g. ``"brave-search"``).
    config:
        Server configuration dict (type, command/url, environment, etc.).
    metadata_only:
        Update only native grouping in an existing YAML, preserving its other
        metadata and connection fields even when they differ from runtime config.

    Returns
    -------
    Path to the created/updated YAML file.
    """
    from flocks.config.config_writer import ConfigWriter
    from flocks.mcp.types import ServerConfig, normalize_mcp_group
    from flocks.config.config import McpLocalConfig, McpRemoteConfig

    filename = _mcp_filename(name)
    target = find_mcp_config(name) or (_MCP_SUBDIR / f"{filename}.yaml")
    previous = _read_yaml_raw(target) if target.is_file() else {}
    if not isinstance(previous, dict):
        raise ValueError(f"MCP YAML must contain a mapping: {target}")
    if metadata_only and previous:
        data = dict(previous)
    else:
        # Preserve YAML-only catalog metadata, never stale transport/auth fields
        # when a local connection is replaced by a remote one (or vice versa).
        connection_keys = (
            set(ServerConfig.model_fields) | set(McpLocalConfig.model_fields)
            | set(McpRemoteConfig.model_fields) | {"env", "environment"}
        ) - {"group", "metadata"}
        data = {key: value for key, value in previous.items() if key not in connection_keys}
        data.update(config)
        data["name"] = name
    if "group" in config:
        data["group"] = normalize_mcp_group(config["group"]) or ""
    else:
        # Callers often save JSON first with the same omitted field. Its current
        # explicit group is authoritative over an older YAML copy.
        current = ConfigWriter.get_mcp_server(name)
        if isinstance(current, dict) and "group" in current:
            data["group"] = normalize_mcp_group(current["group"]) or ""
    _write_yaml(target, data)
    log.info("tool.mcp_config.saved", {"name": name, "path": str(target)})
    return target


def find_mcp_config(name: str) -> Optional[Path]:
    """Find an MCP config YAML under ``~/.flocks/plugins/tools/mcp/``."""
    from flocks.utils.paths import is_safe_path_segment

    if not _MCP_SUBDIR.is_dir():
        return None
    filename = _mcp_filename(name)
    variants = (filename, name) if is_safe_path_segment(name) else (filename,)
    for variant in variants:
        for suffix in (".yaml", ".yml"):
            candidate = _MCP_SUBDIR / f"{variant}{suffix}"
            if candidate.is_file():
                return candidate
    return None


def delete_mcp_config(name: str) -> bool:
    """Delete an MCP config YAML.  Returns True if a file was removed."""
    path = find_mcp_config(name)
    if path is None:
        return False
    try:
        path.unlink()
        log.info("tool.mcp_config.deleted", {"name": name, "path": str(path)})
        return True
    except Exception as e:
        log.error("tool.mcp_config.delete_failed", {"name": name, "error": str(e)})
        return False


def list_mcp_configs() -> List[Dict[str, Any]]:
    """List all MCP server configs under ``~/.flocks/plugins/tools/mcp/``."""
    results: List[Dict[str, Any]] = []
    if not _MCP_SUBDIR.is_dir():
        return results
    for item in sorted(_MCP_SUBDIR.iterdir()):
        if not item.is_file() or item.suffix not in (".yaml", ".yml"):
            continue
        if item.name.startswith("_"):
            continue
        try:
            data = _read_yaml_raw(item)
            results.append({
                "name": data.get("name", item.stem),
                "type": data.get("type", "unknown"),
                "path": str(item),
                **{k: v for k, v in data.items() if k not in ("name", "type")},
            })
        except Exception as e:
            log.warn("tool.mcp_config.list_error", {"path": str(item), "error": str(e)})
    return results
