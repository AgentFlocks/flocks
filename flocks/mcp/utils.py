"""
MCP Utility Functions

Provides utility functions for URL building, environment variable resolution, etc.
"""

import os
import re
import hashlib
from typing import Optional, Dict, Any
from urllib.parse import unquote, urlencode, urlparse, parse_qs, parse_qsl, urlunparse

_SENSITIVE_QUERY_PARAMS = frozenset({
    "apikey", "api_key", "key", "token", "access_token",
    "auth", "auth_key", "secret", "password",
})

_SENSITIVE_HEADER_NAMES = frozenset({
    "api-key",
    "apikey",
    "authorization",
    "token",
    "access-token",
    "x-api-key",
    "x-auth-token",
    "x-access-token",
})

_AUTH_ERROR_KEYWORDS = (
    "401",
    "403",
    "api key",
    "apikey",
    "auth",
    "authentication",
    "authorization",
    "credential",
    "forbidden",
    "secret not found",
    "token",
    "unauthorized",
)

REMOTE_MCP_TYPES = frozenset({"remote", "sse"})
LOCAL_MCP_TYPES = frozenset({"local", "stdio"})
MCP_MASKED_SECRET_VALUE = "***"

# Server names become flocks.json keys and YAML file stems under
# ``~/.flocks/plugins/tools/mcp``; keep them to a safe identifier charset so a
# name like ``../../evil`` can never escape that directory.
MCP_SERVER_NAME_MAX_LENGTH = 128
_MCP_SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def mcp_server_name_error(name: Any) -> Optional[str]:
    """Why *name* cannot name a new MCP server; None when it can.

    Shared by the MCP routes and the ``flocks_mcp`` tool so both accept the
    same names.
    """
    candidate = name.strip() if isinstance(name, str) else ""
    if not candidate:
        return "MCP server name must not be empty"
    if len(candidate) > MCP_SERVER_NAME_MAX_LENGTH:
        return f"MCP server name too long (max {MCP_SERVER_NAME_MAX_LENGTH} characters)"
    if not _MCP_SERVER_NAME_PATTERN.match(candidate) or ".." in candidate:
        return (
            "Invalid MCP server name: only letters, digits, '.', '_' and '-' are "
            "allowed and it must start with a letter or digit"
        )
    return None


def remote_mcp_url_error(config: Dict[str, Any], *, for_save: bool = False) -> Optional[str]:
    """Reject remote MCP URLs that are not http(s) or point at link-local /
    cloud-metadata addresses (SSRF surface). Loopback stays allowed because
    local MCP servers commonly listen on 127.0.0.1.

    The URL is checked as the client will use it (``build_mcp_url`` fills
    ``{secret:...}`` placeholders in first, the host included). With
    *for_save* -- the URL is about to be saved, which moves credentials found
    in it into SecretManager -- a host taken from a ``{secret:...}`` reference
    is refused: saving can rewrite that secret after the check. Resolves the
    host name (blocking): call it off the event loop.
    """
    if config.get("type") not in REMOTE_MCP_TYPES:
        return None
    raw_url = str(config.get("url", "") or "").strip()
    if not raw_url:
        return None
    import ipaddress
    import socket

    try:
        raw = urlparse(raw_url)
    except ValueError:
        return "MCP server url is not a valid URL"
    if for_save and ("{" in raw.scheme or "{" in raw.netloc or (not raw.netloc and "{" in raw_url)):
        # Saving moves a credential from the URL into SecretManager, which can
        # rewrite the very secret the scheme or host is taken from: the target
        # checked here would not be the one connected to.
        return "MCP server url scheme and host must be written out, not taken from a {secret:...} reference"
    try:
        raw_url = resolve_url_template(raw_url)
    except ValueError:
        pass  # a missing secret: the connect attempt reports it
    try:
        parsed = urlparse(raw_url)
        port = parsed.port
    except ValueError:
        return "MCP server url is not a valid URL"
    if parsed.scheme.lower() not in ("http", "https"):
        return "MCP server url must use http:// or https://"
    host = parsed.hostname
    if not host:
        return "MCP server url is missing a host"
    try:
        infos = socket.getaddrinfo(host, port or 80, proto=socket.IPPROTO_TCP)
    except OSError:
        return None  # unresolvable: let the connect attempt report the real error
    for info in infos:
        ip_text = info[4][0].split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError:
            continue
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return (
                f"MCP server url resolves to a link-local/reserved address ({ip_text}); "
                "metadata and link-local targets are not allowed"
            )
    return None


def _is_secret_placeholder(value: str) -> bool:
    """Return True when the value is already secret-backed or intentionally blank."""
    stripped = value.strip()
    return (
        not stripped
        or stripped.startswith("{secret:")
        or stripped.startswith("${")
    )


def resolve_url_template(url: str) -> str:
    """
    Resolve ``{secret:KEY}`` placeholders embedded anywhere in a URL string.

    This allows storing URLs like::

        https://mcp.example.com/mcp?apikey={secret:myserver_mcp_key}

    in ``flocks.json`` while keeping the actual secret value in
    ``~/.flocks/config/.secret.json``.

    Args:
        url: URL string possibly containing ``{secret:KEY}`` patterns.

    Returns:
        URL with all ``{secret:KEY}`` patterns replaced by their resolved values.

    Raises:
        ValueError: If a referenced secret key does not exist.
    """
    if '{secret:' not in url:
        return url

    import re
    from flocks.security.secrets import get_secret_manager

    secrets = get_secret_manager()

    def _replace(match: re.Match) -> str:
        key = match.group(1)
        value = secrets.get(key)
        if value is None:
            raise ValueError(f"Secret not found: {key}")
        return value

    return re.sub(r'\{secret:([^}]+)\}', _replace, url)


def normalize_mcp_config_aliases(config: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize transport aliases to canonical backend config values."""
    normalized = dict(config)
    server_type = str(normalized.get("type", "")).strip().lower()
    if server_type == "sse":
        normalized["type"] = "remote"
        normalized.setdefault("transport", "sse")
    elif server_type == "stdio":
        normalized["type"] = "local"

    if normalized.get("type") in LOCAL_MCP_TYPES:
        if "environment" not in normalized and "env" in normalized:
            normalized["environment"] = normalized["env"]
        normalized.pop("env", None)

    transport = str(normalized.get("transport", "")).strip().lower()
    if normalized.get("type") in REMOTE_MCP_TYPES:
        if transport in ("", "auto"):
            normalized["transport"] = "auto"
        elif transport in ("streamablehttp", "streamable_http", "http"):
            normalized["transport"] = "http"
        elif transport == "sse":
            normalized["transport"] = "sse"
        else:
            normalized["transport"] = "auto"
    return normalized


def normalize_mcp_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize MCP config into the backend's canonical representation."""
    normalized = normalize_mcp_config_aliases(config)
    if normalized.get("type") not in LOCAL_MCP_TYPES:
        return normalized

    command_value = normalized.get("command")
    if isinstance(command_value, list):
        command_parts = [str(item).strip() for item in command_value if str(item).strip()]
    elif isinstance(command_value, str):
        command_parts = [command_value.strip()] if command_value.strip() else []
    elif command_value is None:
        command_parts = []
    else:
        command_text = str(command_value).strip()
        command_parts = [command_text] if command_text else []

    raw_args = normalized.get("args")
    if isinstance(raw_args, list):
        arg_parts = [str(item).strip() for item in raw_args if str(item).strip()]
    elif isinstance(raw_args, str):
        arg_parts = [line.strip() for line in raw_args.splitlines() if line.strip()]
    else:
        arg_parts = []

    normalized["command"] = [*command_parts, *arg_parts]
    normalized.pop("args", None)
    return normalized


def build_mcp_url(base_url: str, auth_config: Optional[Dict[str, Any]] = None) -> str:
    """
    Build MCP URL with support for multiple authentication methods.

    ``{secret:KEY}`` placeholders embedded in *base_url* (e.g.
    ``?apikey={secret:myserver_mcp_key}``) are resolved before any further
    processing.

    Args:
        base_url: Base URL (may contain ``{secret:KEY}`` placeholders).
        auth_config: Authentication configuration.

    Returns:
        Complete MCP URL with credentials injected.

    Examples:
        >>> build_mcp_url("https://mcp.example.com/mcp", {
        ...     "type": "apikey",
        ...     "location": "query",
        ...     "param_name": "apikey",
        ...     "value": "abc123"
        ... })
        'https://mcp.example.com/mcp?apikey=abc123'
    """
    # Resolve any {secret:KEY} patterns embedded in the URL first
    base_url = resolve_url_template(base_url)

    if not auth_config:
        return base_url
    
    location = auth_config.get("location", "header")
    
    # Query parameter authentication
    if location == "query":
        param_name = auth_config.get("param_name", "apikey")
        param_value = resolve_env_var(auth_config.get("value", ""))
        
        parsed = urlparse(base_url)
        query_params = parse_qs(parsed.query)
        query_params[param_name] = [param_value]
        
        new_query = urlencode(query_params, doseq=True)
        return urlunparse((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            new_query,
            parsed.fragment
        ))
    
    # Header or Body authentication handled during connection
    return base_url


def build_mcp_headers(
    base_headers: Optional[Dict[str, str]] = None,
    auth_config: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, str]]:
    """
    Build resolved HTTP headers for a remote MCP connection.

    Args:
        base_headers: Static headers from MCP config.
        auth_config: Optional auth config. When ``location == "header"``,
            this is injected into the returned headers.

    Returns:
        Resolved header dict, or None when no headers are needed.
    """
    headers: Dict[str, str] = {}

    for key, value in (base_headers or {}).items():
        if value is None:
            continue
        headers[str(key)] = resolve_env_var(str(value))

    if auth_config and auth_config.get("location", "header") == "header":
        param_name = str(auth_config.get("param_name", "Authorization"))
        param_value = resolve_env_var(str(auth_config.get("value", "")))
        if (
            str(auth_config.get("scheme", "")).strip().lower() == "bearer"
            and param_value
            and not param_value.lower().startswith("bearer ")
        ):
            param_value = f"Bearer {param_value}"
        if param_value:
            headers.setdefault(param_name, param_value)

    return headers or None


def config_has_pending_credentials(config: Dict[str, Any]) -> bool:
    """Return True when the config intentionally leaves credential slots blank."""
    auth_config = config.get("auth")
    if isinstance(auth_config, dict):
        auth_type = str(auth_config.get("type", "")).strip().lower()
        auth_value = auth_config.get("value")
        if auth_type and auth_type != "none":
            if not isinstance(auth_value, str) or not auth_value.strip():
                return True

    headers = config.get("headers")
    if isinstance(headers, dict):
        for header_name, header_value in headers.items():
            if (
                str(header_name).strip().lower() in _SENSITIVE_HEADER_NAMES
                and not str(header_value or "").strip()
            ):
                return True

    url = str(config.get("url", "") or "")
    if not url:
        return False

    for key, value in parse_qsl(urlparse(url).query, keep_blank_values=True):
        if key.lower() in _SENSITIVE_QUERY_PARAMS and not value.strip():
            return True

    return False


def is_auth_related_error(error_detail: Optional[str]) -> bool:
    """Best-effort detection for missing or invalid MCP credentials."""
    if not error_detail:
        return False
    lowered = error_detail.lower()
    return any(keyword in lowered for keyword in _AUTH_ERROR_KEYWORDS)


def should_allow_unconnected_add(
    config: Dict[str, Any], error_detail: Optional[str]
) -> bool:
    """Allow add to succeed when only credentials are missing for a remote server."""
    if config.get("type") not in REMOTE_MCP_TYPES:
        return False
    return config_has_pending_credentials(config) or is_auth_related_error(error_detail)


def should_skip_connect_on_add(config: Dict[str, Any]) -> bool:
    """Skip eager connect when credential fields are intentionally left blank."""
    if config.get("type") not in REMOTE_MCP_TYPES:
        return False
    return config_has_pending_credentials(config)


def get_connect_block_reason(config: Dict[str, Any]) -> Optional[str]:
    """Return a user-facing reason why connect should not be attempted yet."""
    if config.get("type") not in REMOTE_MCP_TYPES:
        return None
    if config_has_pending_credentials(config):
        return (
            "MCP server credentials are not configured yet. "
            "Please save the required API key or auth header first."
        )
    return None


def extract_api_key_from_mcp_url(server_name: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """Move sensitive query credentials from remote MCP URLs into SecretManager."""
    url = str(config.get("url", "") or "")
    if not url or config.get("type") not in REMOTE_MCP_TYPES or "?" not in url:
        return dict(config)

    base, _, raw_query = url.partition("?")
    fragment = ""
    if "#" in raw_query:
        raw_query, _, fragment = raw_query.partition("#")

    parts = raw_query.split("&")
    new_parts: list[str] = []
    extracted = False

    for part in parts:
        if "=" not in part:
            new_parts.append(part)
            continue
        key_encoded, _, value_encoded = part.partition("=")
        key = unquote(key_encoded)
        value = unquote(value_encoded)
        # Blank values are intentionally-pending credentials (see
        # ``config_has_pending_credentials``); storing "" as a secret would hide
        # that and trigger a doomed connect attempt.
        if key.lower() in _SENSITIVE_QUERY_PARAMS and value.strip() and not value.startswith("{secret:"):
            from flocks.security import get_secret_manager
            from flocks.security.secrets import get_mcp_secret_id
            secret_key = get_mcp_secret_id(server_name)
            get_secret_manager().set(secret_key, value)
            new_parts.append(f"{key_encoded}={{secret:{secret_key}}}")
            extracted = True
        else:
            new_parts.append(part)

    if not extracted:
        return dict(config)

    new_url = base + "?" + "&".join(new_parts)
    if fragment:
        new_url += "#" + fragment

    return {**config, "url": new_url}


def extract_auth_value_from_mcp_config(server_name: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """Move plain-text ``auth.value`` into SecretManager and keep a secret reference."""
    auth_config = config.get("auth")
    if not isinstance(auth_config, dict):
        return dict(config)

    auth_value = auth_config.get("value")
    if not isinstance(auth_value, str):
        return dict(config)

    auth_value = auth_value.strip()
    if not auth_value or auth_value.startswith("{secret:") or auth_value.startswith("${"):
        return dict(config)

    updated_auth = dict(auth_config)
    scheme = str(updated_auth.get("scheme", "")).strip().lower()
    if (
        not scheme
        and str(updated_auth.get("location", "")).strip().lower() == "header"
        and str(updated_auth.get("param_name", "")).strip().lower() == "authorization"
        and auth_value.lower().startswith("bearer ")
    ):
        scheme = "bearer"
    if scheme == "bearer":
        updated_auth["scheme"] = "bearer"
        if auth_value.lower().startswith("bearer "):
            auth_value = auth_value[7:].strip()
    elif "scheme" in updated_auth and not scheme:
        updated_auth.pop("scheme", None)

    from flocks.security.secrets import get_mcp_secret_id
    secret_key = str(auth_config.get("secret_id") or get_mcp_secret_id(server_name))
    from flocks.security import get_secret_manager

    get_secret_manager().set(secret_key, auth_value)

    updated_auth["value"] = f"{{secret:{secret_key}}}"
    updated_auth.pop("secret_id", None)

    updated_config = dict(config)
    updated_config["auth"] = updated_auth
    return updated_config


def extract_sensitive_headers_from_mcp_config(
    server_name: str, config: Dict[str, Any]
) -> Dict[str, Any]:
    """Move plain-text sensitive headers into SecretManager."""
    headers = config.get("headers")
    if config.get("type") not in REMOTE_MCP_TYPES or not isinstance(headers, dict):
        return dict(config)

    updated_headers = dict(headers)
    secrets = None
    extracted = False

    for header_name, header_value in headers.items():
        header_key = str(header_name).strip()
        if header_key.lower() not in _SENSITIVE_HEADER_NAMES:
            continue
        if not isinstance(header_value, str):
            continue

        normalized_value = header_value.strip()
        if _is_secret_placeholder(normalized_value):
            continue

        if secrets is None:
            from flocks.security import get_secret_manager

            secrets = get_secret_manager()

        secret_key = f"{server_name}_{sanitize_name(header_key)}_header"
        secrets.set(secret_key, normalized_value)
        updated_headers[header_name] = f"{{secret:{secret_key}}}"
        extracted = True

    if not extracted:
        return dict(config)

    updated_config = dict(config)
    updated_config["headers"] = updated_headers
    return updated_config


def mask_sensitive_mcp_config_for_frontend(
    config: Dict[str, Any]
) -> Dict[str, Any]:
    """Mask plain-text secrets before returning MCP config to the frontend."""
    masked_config = dict(config)

    url = config.get("url")
    if isinstance(url, str) and "?" in url:
        base, _, raw_query = url.partition("?")
        fragment = ""
        if "#" in raw_query:
            raw_query, _, fragment = raw_query.partition("#")

        masked_parts: list[str] = []
        changed = False
        for part in raw_query.split("&"):
            if "=" not in part:
                masked_parts.append(part)
                continue
            key_encoded, _, value_encoded = part.partition("=")
            key = unquote(key_encoded)
            value = unquote(value_encoded)
            if (
                key.lower() in _SENSITIVE_QUERY_PARAMS
                and not _is_secret_placeholder(value)
            ):
                masked_parts.append(f"{key_encoded}={MCP_MASKED_SECRET_VALUE}")
                changed = True
            else:
                masked_parts.append(part)

        if changed:
            masked_url = base + "?" + "&".join(masked_parts)
            if fragment:
                masked_url += "#" + fragment
            masked_config["url"] = masked_url

    auth_config = config.get("auth")
    if isinstance(auth_config, dict):
        auth_value = auth_config.get("value")
        if isinstance(auth_value, str) and not _is_secret_placeholder(auth_value):
            masked_auth = dict(auth_config)
            masked_auth["value"] = MCP_MASKED_SECRET_VALUE
            masked_config["auth"] = masked_auth

    headers = config.get("headers")
    if isinstance(headers, dict):
        masked_headers = dict(headers)
        changed = False
        for header_name, header_value in headers.items():
            if str(header_name).strip().lower() not in _SENSITIVE_HEADER_NAMES:
                continue
            if not isinstance(header_value, str):
                continue
            if _is_secret_placeholder(header_value):
                continue
            masked_headers[header_name] = MCP_MASKED_SECRET_VALUE
            changed = True
        if changed:
            masked_config["headers"] = masked_headers

    return masked_config


def restore_masked_mcp_config_secrets(
    previous_config: Dict[str, Any], updated_config: Dict[str, Any]
) -> Dict[str, Any]:
    """Restore masked frontend sentinel values back to their previous secrets."""
    restored_config = dict(updated_config)

    previous_url = previous_config.get("url")
    next_url = updated_config.get("url")
    if (
        isinstance(previous_url, str)
        and isinstance(next_url, str)
        and "?" in previous_url
        and "?" in next_url
    ):
        previous_parsed = urlparse(previous_url)
        next_parsed = urlparse(next_url)
        previous_values: Dict[str, str] = {}
        for key, value in parse_qsl(previous_parsed.query, keep_blank_values=True):
            if key.lower() in _SENSITIVE_QUERY_PARAMS:
                previous_values[key.lower()] = value

        restored_query: list[tuple[str, str]] = []
        changed = False
        for key, value in parse_qsl(next_parsed.query, keep_blank_values=True):
            normalized_key = key.lower()
            if (
                normalized_key in _SENSITIVE_QUERY_PARAMS
                and value == MCP_MASKED_SECRET_VALUE
                and normalized_key in previous_values
            ):
                value = previous_values[normalized_key]
                changed = True
            restored_query.append((key, value))

        if changed:
            restored_config["url"] = urlunparse(
                next_parsed._replace(query=urlencode(restored_query))
            )

    previous_auth = previous_config.get("auth")
    next_auth = updated_config.get("auth")
    if (
        isinstance(previous_auth, dict)
        and isinstance(next_auth, dict)
        and next_auth.get("value") == MCP_MASKED_SECRET_VALUE
        and isinstance(previous_auth.get("value"), str)
    ):
        restored_auth = dict(next_auth)
        restored_auth["value"] = previous_auth["value"]
        restored_config["auth"] = restored_auth

    previous_headers = previous_config.get("headers")
    next_headers = updated_config.get("headers")
    if isinstance(previous_headers, dict) and isinstance(next_headers, dict):
        previous_by_name = {
            str(header_name).strip().lower(): header_value
            for header_name, header_value in previous_headers.items()
        }
        restored_headers = dict(next_headers)
        changed = False
        for header_name, header_value in next_headers.items():
            normalized_header = str(header_name).strip().lower()
            if (
                normalized_header not in _SENSITIVE_HEADER_NAMES
                or header_value != MCP_MASKED_SECRET_VALUE
            ):
                continue
            if normalized_header not in previous_by_name:
                continue
            restored_headers[header_name] = previous_by_name[normalized_header]
            changed = True
        if changed:
            restored_config["headers"] = restored_headers

    return restored_config


def resolve_env_var(value: str) -> str:
    """
    Resolve environment variable or secret placeholder.

    Supported formats:
        - ``${VAR_NAME}``      — read from OS environment variable
        - ``{secret:KEY}``     — read from SecretManager (~/.flocks/config/.secret.json)

    Args:
        value: Value or placeholder string.

    Returns:
        Resolved value.

    Raises:
        ValueError: If the referenced variable / secret is not found.

    Examples:
        >>> os.environ['TEST_KEY'] = 'secret'
        >>> resolve_env_var('${TEST_KEY}')
        'secret'
        >>> resolve_env_var('plain_value')
        'plain_value'
    """
    if not value:
        return value

    # {secret:KEY} — read from SecretManager
    if value.startswith("{secret:") and value.endswith("}"):
        secret_key = value[8:-1]
        from flocks.security.secrets import get_secret_manager
        secret_value = get_secret_manager().get(secret_key)
        if secret_value is None:
            raise ValueError(f"Secret not found: {secret_key}")
        return secret_value

    # ${VAR_NAME} — read from OS environment variable
    if value.startswith("${") and value.endswith("}"):
        var_name = value[2:-1]
        env_value = os.getenv(var_name)
        if env_value is None:
            raise ValueError(f"Environment variable not found: {var_name}")
        return env_value

    return value


def sanitize_name(name: str) -> str:
    """
    Sanitize name to ensure it conforms to identifier rules
    
    Args:
        name: Original name
        
    Returns:
        Sanitized name (lowercase, containing only letters, digits, underscores, hyphens)
        
    Examples:
        >>> sanitize_name('ThreatBook API')
        'threatbook_api'
        >>> sanitize_name('my-tool@v1.0')
        'my-tool_v1_0'
    """
    # Keep only letters, digits, underscores, hyphens
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
    
    # Ensure it doesn't start with a digit
    if name and name[0].isdigit():
        name = f"_{name}"
    
    return name.lower()


def generate_tool_name(server_name: str, tool_name: str) -> str:
    """
    Generate Flocks tool name
    
    Format: {server}_{tool}
    
    Args:
        server_name: MCP server name
        tool_name: MCP tool name
        
    Returns:
        Flocks tool name
        
    Examples:
        >>> generate_tool_name('ThreatBook', 'ip_query')
        'threatbook_ip_query'
    """
    return f"{sanitize_name(server_name)}_{sanitize_name(tool_name)}"


def calculate_schema_hash(schema: Dict[str, Any]) -> str:
    """
    Calculate schema hash value for detecting changes
    
    Args:
        schema: JSON Schema
        
    Returns:
        SHA256 hash value
    """
    import json
    schema_str = json.dumps(schema, sort_keys=True)
    return hashlib.sha256(schema_str.encode()).hexdigest()


def check_name_conflict(tool_name: str) -> bool:
    """
    Check if tool name conflicts
    
    Args:
        tool_name: Tool name
        
    Returns:
        True if conflict exists
    """
    from flocks.tool import ToolRegistry
    return tool_name in ToolRegistry._tools


def resolve_conflict(tool_name: str, attempt: int = 0) -> str:
    """
    Resolve name conflict by adding numeric suffix
    
    Args:
        tool_name: Tool name
        attempt: Attempt count
        
    Returns:
        Conflict-free tool name
        
    Examples:
        >>> resolve_conflict('my_tool')  # Assuming it exists
        'my_tool_1'
    """
    if not check_name_conflict(tool_name):
        return tool_name
    
    new_name = f"{tool_name}_{attempt + 1}"
    return resolve_conflict(new_name, attempt + 1)


__all__ = [
    'MCP_MASKED_SECRET_VALUE',
    'REMOTE_MCP_TYPES',
    'LOCAL_MCP_TYPES',
    'build_mcp_url',
    'build_mcp_headers',
    'config_has_pending_credentials',
    'extract_api_key_from_mcp_url',
    'extract_auth_value_from_mcp_config',
    'extract_sensitive_headers_from_mcp_config',
    'get_connect_block_reason',
    'is_auth_related_error',
    'mask_sensitive_mcp_config_for_frontend',
    'normalize_mcp_config',
    'normalize_mcp_config_aliases',
    'restore_masked_mcp_config_secrets',
    'resolve_url_template',
    'resolve_env_var',
    'sanitize_name',
    'should_allow_unconnected_add',
    'should_skip_connect_on_add',
    'generate_tool_name',
    'calculate_schema_hash',
    'check_name_conflict',
    'resolve_conflict',
]
