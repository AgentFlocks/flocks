"""
Provider management routes

Flocks TUI expects models as Dict[modelID, Model], not List[Model].
Model objects must include: id, name, providerID, attachment, reasoning, 
temperature, tool_call, limit, etc.
"""

import asyncio
import copy
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, ConfigDict, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from flocks.audit import emit_audit_event
from flocks.auth.context import AuthUser
from flocks.utils.log import Log
from flocks.provider.base_url import BaseURLValidationError, validate_provider_base_url
from flocks.provider.credential import (
    UNSENDABLE_API_KEY_MESSAGE,
    UNSENDABLE_HEADER_MESSAGE,
    api_key_is_sendable,
    is_unsendable_header_error,
)
from flocks.provider.provider import BaseProvider, Provider, ModelInfo as ProviderModelInfo
from flocks.provider.tls import (
    CA_CERT_KEY,
    LEGACY_VERIFY_SSL_KEY,
    MAX_CA_CERT_CHARS,
    VERIFY_SSL_KEY,
    CACertError,
    classify_tls_error,
    resolve_verify_ssl,
    tls_error_hint,
    validate_ca_cert,
)
from flocks.security.secrets import SecretManager
from flocks.server.auth import get_request_ip, get_request_user_agent, require_admin, require_user
from flocks.server.config_mutation import serialized_config_mutation
from flocks.config.config import Config
from flocks.config.config_writer import ConfigWriter
from flocks.storage.storage import Storage
from flocks.tool.tool_loader import extract_provider_version
from flocks.tool.schema import api_service_schema as api_service_schema_helpers

# Schema helpers are re-exported from flocks.tool.schema.api_service_schema (canonical
# home). Existing callers — tests, onboarding, device migration — keep importing
# them from this module without churn.
from flocks.tool.schema.api_service_schema import (
    APIServiceCredentialField,
    _build_api_service_credential_schema,
    _default_api_service_field_label,
    _extract_secret_id,
    _get_api_service_default_secret_id,
    _get_api_service_schema_field,
    _get_api_service_secret_candidates,
    _get_api_service_secret_field_names,
    _get_compound_secret_metadata,
    _normalize_api_service_credential_field,
    _should_persist_secondary_secret,
    normalize_api_service_group,
)
from flocks.config.config import get_user_plugins_root


router = APIRouter()
log = Log.create(service="provider-routes")
_api_service_summary_metadata_cache_lock = threading.Lock()
_api_service_summary_metadata_cache: Dict[str, tuple[tuple[Any, ...], Optional[Dict[str, Any]]]] = {}
_provider_initialization_lock = asyncio.Lock()
_provider_initialization_task: asyncio.Task[None] | None = None
_dynamic_provider_load_tasks: set[asyncio.Task[None]] = set()
_THREATBOOK_LLM_PROVIDER_IDS = frozenset({"threatbook-cn-llm", "threatbook-io-llm"})


async def _run_provider_initialization() -> None:
    async with _provider_initialization_lock:
        if Provider._initialized:
            return
        await asyncio.to_thread(Provider._ensure_initialized)


async def _ensure_provider_initialized() -> None:
    """Run synchronous provider discovery without blocking the event loop."""
    global _provider_initialization_task

    if Provider._initialized:
        return

    task = _provider_initialization_task
    if task is None or task.done():
        task = asyncio.create_task(_run_provider_initialization())
        _provider_initialization_task = task

        def clear_completed(completed: asyncio.Task[None]) -> None:
            global _provider_initialization_task
            if _provider_initialization_task is completed:
                _provider_initialization_task = None
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(clear_completed)

    await asyncio.shield(task)


async def _run_dynamic_provider_load() -> None:
    async with _provider_initialization_lock:
        await asyncio.to_thread(Provider._load_dynamic_providers)


async def _load_dynamic_providers() -> None:
    """Queue one serialized config scan per trigger without blocking the event loop."""
    task = asyncio.create_task(_run_dynamic_provider_load())
    _dynamic_provider_load_tasks.add(task)

    def clear_completed(completed: asyncio.Task[None]) -> None:
        _dynamic_provider_load_tasks.discard(completed)
        if not completed.cancelled():
            completed.exception()

    task.add_done_callback(clear_completed)

    await asyncio.shield(task)


def _load_provider_yaml_metadata(provider_id: str) -> Optional[Dict[str, Any]]:
    """Compatibility wrapper for callers patching provider-route helpers."""
    return api_service_schema_helpers._load_provider_yaml_metadata(provider_id)


def _load_api_service_metadata_data(provider_id: str) -> Optional[Dict[str, Any]]:
    """Compatibility wrapper preserving the historical patch seam in this module."""
    from flocks.config.api_versioning import versioned_storage_key_for

    provider_id = versioned_storage_key_for(provider_id) or provider_id
    merged: Dict[str, Any] = {}

    config_data = ConfigWriter.get_api_service_raw(provider_id)
    if isinstance(config_data, dict):
        merged.update(config_data)

    meta_file = api_service_schema_helpers.legacy_metadata_file(provider_id)
    if meta_file is not None and meta_file.is_file():
        with open(meta_file, "r", encoding="utf-8") as f:
            metadata_data = api_service_schema_helpers.json.load(f)
        if isinstance(metadata_data, dict):
            merged = {**metadata_data, **merged}

    yaml_data = _load_provider_yaml_metadata(provider_id)
    if isinstance(yaml_data, dict):
        merged = {**yaml_data, **merged}

    api_service_schema_helpers.project_api_service_group(merged, yaml_data, config_data)
    return merged or None


def _clear_api_service_summary_metadata_cache(provider_id: Optional[str] = None) -> None:
    with _api_service_summary_metadata_cache_lock:
        if provider_id is None:
            _api_service_summary_metadata_cache.clear()
        else:
            _api_service_summary_metadata_cache.pop(provider_id, None)


def _provider_yaml_cache_key(provider_id: str) -> tuple[str, int]:
    descriptor = _find_api_service_descriptor(provider_id)
    if descriptor is None:
        return "", 0
    try:
        return str(descriptor.provider_yaml), descriptor.provider_yaml.stat().st_mtime_ns
    except OSError:
        return str(descriptor.provider_yaml), 0


def _legacy_metadata_cache_key(provider_id: str) -> tuple[str, int]:
    meta_file = api_service_schema_helpers.legacy_metadata_file(provider_id)
    if meta_file is None or not meta_file.is_file():
        return "", 0
    try:
        return str(meta_file), meta_file.stat().st_mtime_ns
    except OSError:
        return str(meta_file), 0


def _api_service_summary_metadata_cache_key(provider_id: str) -> tuple[Any, ...]:
    config_data = ConfigWriter.get_api_service_raw(provider_id)
    return (
        json.dumps(config_data, sort_keys=True, default=str),
        _legacy_metadata_cache_key(provider_id),
        _provider_yaml_cache_key(provider_id),
    )


def _find_api_service_descriptor(provider_id: str):
    from flocks.config.api_versioning import discover_api_service_descriptors

    return next(
        (
            d
            for d in discover_api_service_descriptors()
            if provider_id in (d.storage_key, d.service_id)
        ),
        None,
    )


def _load_provider_yaml_summary_metadata(provider_id: str) -> Optional[Dict[str, Any]]:
    descriptor = _find_api_service_descriptor(provider_id)
    if descriptor is None:
        return None
    try:
        prov = api_service_schema_helpers.yaml.safe_load(
            descriptor.provider_yaml.read_text(encoding="utf-8")
        )
    except Exception as e:
        log.debug("api_service.summary_metadata.provider_yaml_failed", {
            "provider_id": provider_id,
            "path": str(descriptor.provider_yaml),
            "error": str(e),
        })
        return None
    if not isinstance(prov, dict):
        return None
    return {
        "name": prov.get("name", provider_id),
        "service_id": prov.get("service_id", provider_id),
        "version": extract_provider_version(prov),
        "group": normalize_api_service_group(prov.get("group")),
        "group_readonly": api_service_schema_helpers.is_shipped_tool_path(descriptor.provider_yaml),
        "description": prov.get("description"),
        "description_cn": prov.get("description_cn"),
        "defaults": prov.get("defaults", {}),
        "integration_type": prov.get("integration_type"),
        "vendor": prov.get("vendor"),
    }


def _load_api_service_summary_metadata_data(provider_id: str) -> Optional[Dict[str, Any]]:
    """Load only metadata needed by the API service list endpoint."""
    from flocks.config.api_versioning import versioned_storage_key_for

    provider_id = versioned_storage_key_for(provider_id) or provider_id
    cache_key = _api_service_summary_metadata_cache_key(provider_id)
    with _api_service_summary_metadata_cache_lock:
        cached = _api_service_summary_metadata_cache.get(provider_id)
        if cached and cached[0] == cache_key:
            return dict(cached[1]) if isinstance(cached[1], dict) else cached[1]

    merged: Dict[str, Any] = {}
    config_data = ConfigWriter.get_api_service_raw(provider_id)
    if isinstance(config_data, dict):
        merged.update(config_data)

    meta_file = api_service_schema_helpers.legacy_metadata_file(provider_id)
    if meta_file is not None and meta_file.is_file():
        with open(meta_file, "r", encoding="utf-8") as f:
            metadata_data = api_service_schema_helpers.json.load(f)
        if isinstance(metadata_data, dict):
            merged = {**metadata_data, **merged}

    yaml_data = _load_provider_yaml_summary_metadata(provider_id)
    if isinstance(yaml_data, dict):
        merged = {**yaml_data, **merged}

    api_service_schema_helpers.project_api_service_group(merged, yaml_data, config_data)
    result = merged or None
    with _api_service_summary_metadata_cache_lock:
        _api_service_summary_metadata_cache[provider_id] = (
            cache_key,
            dict(result) if isinstance(result, dict) else result,
        )
    return result


_EMAIL_KEY_PAIR_PATTERN = re.compile(
    r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\s*:\s*([^\s]+)"
)


def _split_compound_service_credentials(raw_value: str) -> Optional[tuple[str, str]]:
    """Split a combined credential string into (api_key, secret).

    Supports:
    - legacy format: ``api_key|secret``
    - FOFA-friendly format: ``email:key`` (or text containing that pair)
    """
    if not isinstance(raw_value, str):
        return None

    text = raw_value.strip()
    if not text:
        return None

    if "|" in text:
        left, right = text.split("|", 1)
        api_key = left.strip()
        secret = right.strip()
        if api_key and secret:
            return api_key, secret
        return None

    match = _EMAIL_KEY_PAIR_PATTERN.search(text)
    if not match:
        return None

    email = match.group(1).strip()
    api_key = match.group(2).strip()
    if not email or not api_key:
        return None
    return api_key, email


#: Sentinel value persisted when a user saves an OpenAI-compatible / custom
#: provider without an API key (internal LLM gateways without auth). It is
#: passed verbatim to the OpenAI SDK so the client constructs cleanly, but
#: should NEVER be surfaced back to the UI as the actual saved key.
#:
#: NOTE: This value is reserved by the system. If a real upstream service
#: ever issues an API key whose literal value equals ``"not-needed"`` it will
#: be masked back to ``None`` on the GET endpoint and logged with the
#: ``"<no-auth>"`` marker. Practically this is a non-issue (no provider mints
#: such keys), but it is documented here so downstream maintainers can change
#: the sentinel in exactly one place if they ever need to.
_NO_API_KEY_PLACEHOLDER = "not-needed"

#: Marker used in audit logs in place of the sentinel so log readers don't
#: confuse ``not-***eded`` (the naive 4/4 mask of the sentinel) with a real
#: short API key.
_NO_API_KEY_LOG_MARKER = "<no-auth>"


def _is_placeholder_api_key(value: Optional[str]) -> bool:
    """Whether ``value`` is the internal "no-auth" sentinel."""
    return isinstance(value, str) and value.strip() == _NO_API_KEY_PLACEHOLDER


def _validated_base_url(value: Optional[str], *, field: str = "base_url") -> Optional[str]:
    """Validate a user supplied base URL; ``None``/blank passes through unchanged."""
    if value is None or not value.strip():
        return value
    try:
        return validate_provider_base_url(value, field=field)
    except BaseURLValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


def _get_inline_provider_api_key(provider_id: str) -> Optional[str]:
    """Return an inline apiKey from flocks.json when present.

    WebUI credential flows primarily store API keys in .secret.json, but some
    users still configure custom providers directly in flocks.json. The test
    and credential endpoints should treat those inline keys as usable
    credentials instead of reporting a false "No credentials" state.
    """
    raw_provider = ConfigWriter.get_provider_raw(provider_id)
    if not raw_provider:
        return None

    options = raw_provider.get("options", {})
    api_key = options.get("apiKey") or options.get("api_key")
    if not isinstance(api_key, str):
        return None

    api_key = api_key.strip()
    if not api_key:
        return None

    if api_key.startswith("{secret:") or api_key.startswith("{env:"):
        return None

    return api_key


def _get_provider_custom_settings(provider: Any) -> Dict[str, Any]:
    """Return the currently applied provider custom settings, if any."""
    provider_config = getattr(provider, "_config", None)
    custom_settings = getattr(provider_config, "custom_settings", None) or {}
    return dict(custom_settings) if isinstance(custom_settings, dict) else {}


def _model_to_api_format(model: ProviderModelInfo) -> Dict[str, Any]:
    """Convert internal ModelInfo to Flocks-compatible dict format.

    Centralises the serialisation logic that was previously duplicated
    in list_providers, get_provider, and list_models.
    """
    return {
        "id": model.id,
        "name": model.name,
        "providerID": model.provider_id,
        "attachment": model.capabilities.supports_vision,
        "reasoning": False,
        "temperature": True,
        "tool_call": model.capabilities.supports_tools,
        "limit": {
            "context": model.capabilities.context_window or 128000,
            "output": model.capabilities.max_tokens or 4096,
        },
        "options": {},
    }

def _get_npm_package(provider_id: str) -> str:
    """Get the NPM SDK package for a provider (from catalog.json)."""
    from flocks.provider.model_catalog import get_provider_npm
    return get_provider_npm(provider_id)


# Upper bound for one API-service connectivity probe (declared or heuristic).
API_SERVICE_PROBE_TIMEOUT_S: float = 30.0


def _build_api_service_probe_context(provider_id: str, tool_name: str) -> "ToolContext":
    """ToolContext for a server-initiated, non-interactive connectivity probe.

    The probe has no session and nobody to answer a confirmation prompt, so it
    carries its own trusted execution profile: an ``api`` entry with
    ``auto-allow-all`` permission / network modes. Policy hooks (policy gate,
    audit) still run — only the interactive user-confirm step is skipped,
    which otherwise waited 300s and then denied the probe.
    """
    import uuid

    from flocks.session.execution_profile import PROFILE_VERSION, _workspace_root_dir
    from flocks.tool.registry import ToolContext

    now = datetime.now(timezone.utc).isoformat()
    return ToolContext(
        session_id="default",
        message_id="default",
        call_id=f"probe_{uuid.uuid4().hex}",
        extra={
            "api_service_probe": provider_id,
            "tool_name": tool_name,
            "non_interactive": True,
            "session_execution_profile": {
                "version": PROFILE_VERSION,
                "session_id": "default",
                "project_id": None,
                "workspace_dir": _workspace_root_dir(),
                "project_root": "",
                "project_revision": None,
                "owner_user_id": None,
                "owner_username": None,
                "entry": "api",
                "visible_agents": [],
                "default_agent": "",
                "permission_mode": "auto-allow-all",
                "runtime_mode": "exe-mode",
                "network_mode": "auto-allow-all",
                "actor_role": None,
                "actor_department": None,
                "revision": 1,
                "source": "provider.api_service_probe",
                "updated_at": now,
            },
        },
    )


def _is_creatable_provider_id(provider_id: str) -> bool:
    """Whether POST credentials may auto-create a flocks.json entry for this id.

    custom-* providers are created through /api/custom/providers first, so an
    unknown custom-* id here is a typo, not a request to create one.
    """
    if provider_id == "openai-compatible":
        return True
    try:
        from flocks.provider.model_catalog import get_raw_catalog
        if provider_id in get_raw_catalog():
            return True
    except Exception:
        pass
    try:
        return Provider.get(provider_id) is not None
    except Exception:
        return False


def _build_model_from_config(
    provider_id: str,
    model_id: str,
    model_cfg: Any,
    existing: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    if hasattr(model_cfg, "model_dump"):
        data = model_cfg.model_dump(exclude_none=True, by_alias=True)
    elif isinstance(model_cfg, dict):
        data = {k: v for k, v in model_cfg.items() if v is not None}
    else:
        data = {}

    if data.get("disabled") is True:
        return None

    existing = existing or {}
    existing_limit = existing.get("limit", {}) if isinstance(existing.get("limit", {}), dict) else {}
    limit = data.get("limit") if isinstance(data.get("limit"), dict) else {}

    context = limit.get("context") or existing_limit.get("context") or 128000
    output = limit.get("output") or existing_limit.get("output") or 4096

    tool_call = data.get("tool_call")
    if tool_call is None:
        tool_call = data.get("toolCall")
    if tool_call is None:
        tool_call = existing.get("tool_call", True)

    temperature = data.get("temperature")
    if temperature is None:
        temperature = existing.get("temperature", True)

    attachment = data.get("attachment")
    if attachment is None:
        attachment = existing.get("attachment", False)

    reasoning = data.get("reasoning")
    if reasoning is None:
        reasoning = existing.get("reasoning", False)

    name = data.get("name") or existing.get("name") or model_id

    model_info = {
        "id": model_id,
        "name": name,
        "providerID": provider_id,
        "attachment": attachment,
        "reasoning": reasoning,
        "temperature": temperature,
        "tool_call": tool_call,
        "limit": {
            "context": context,
            "output": output,
        },
        "options": data.get("options") or existing.get("options") or {},
    }

    if "family" in data or "family" in existing:
        model_info["family"] = data.get("family") or existing.get("family")
    if "api" in data or "api" in existing:
        model_info["api"] = data.get("api") or existing.get("api")

    return model_info


def _merge_config_models(
    models_dict: Dict[str, Dict[str, Any]],
    provider_id: str,
    config: Any,
) -> Dict[str, Dict[str, Any]]:
    provider_cfg = (getattr(config, "provider", None) or {}).get(provider_id)
    if not provider_cfg or not getattr(provider_cfg, "models", None):
        return models_dict

    for model_id, model_cfg in provider_cfg.models.items():
        existing = models_dict.get(model_id)
        merged = _build_model_from_config(provider_id, model_id, model_cfg, existing)
        if merged:
            models_dict[model_id] = merged
        else:
            # disabled (soft-deleted) in flocks.json: hide it even if the runtime
            # still lists it
            models_dict.pop(model_id, None)

    return models_dict


# Response Models - Flocks compatible format
class ModelLimit(BaseModel):
    """Model token limits"""
    context: int = Field(..., description="Context window size")
    output: int = Field(..., description="Max output tokens")
    input: Optional[int] = Field(None, description="Max input tokens")


class ModelCost(BaseModel):
    """Model cost information"""
    input: float = Field(0.0, description="Cost per input token")
    output: float = Field(0.0, description="Cost per output token")


class ModelApi(BaseModel):
    """Model API configuration - Flocks compatible"""
    id: str = Field(..., description="API model ID")
    url: Optional[str] = Field(None, description="API endpoint URL")
    npm: str = Field(..., description="NPM package name")


class ModelInfo(BaseModel):
    """AI Model information - Flocks compatible format"""
    model_config = ConfigDict(populate_by_name=True, by_alias=True)
    
    id: str = Field(..., description="Model ID")
    name: str = Field(..., description="Model name")
    providerID: str = Field(..., description="Provider ID")
    family: Optional[str] = Field(None, description="Model family")
    api: Optional[ModelApi] = Field(None, description="API configuration")
    attachment: bool = Field(False, description="Supports attachments/vision")
    reasoning: bool = Field(False, description="Has reasoning capabilities")
    temperature: bool = Field(True, description="Supports temperature parameter")
    tool_call: bool = Field(True, description="Supports tool calling")
    limit: ModelLimit = Field(..., description="Token limits")
    cost: Optional[ModelCost] = Field(None, description="Cost information")
    options: Optional[Dict[str, Any]] = Field(None, description="Additional options")


class ProviderInfo(BaseModel):
    """Provider information - Flocks compatible format"""
    model_config = ConfigDict(populate_by_name=True, by_alias=True)
    
    id: str = Field(..., description="Provider ID")
    name: str = Field(..., description="Provider name")
    source: str = Field(default="config", description="Provider source: env, config, custom, api")
    env: List[str] = Field(default_factory=list, description="Environment variable names")
    key: Optional[str] = Field(None, description="API key (if configured)")
    configured: bool = Field(False, description="Whether runtime credentials are configured")
    options: Dict[str, Any] = Field(default_factory=dict, description="Provider options")
    # Flocks expects models as Dict[modelID, Model], not List[Model]
    models: Dict[str, Dict[str, Any]] = Field(default_factory=dict, description="Available models")


class ProviderListResponse(BaseModel):
    """Response for provider list"""
    all: List[ProviderInfo] = Field(..., description="All available providers")
    default: Dict[str, str] = Field(..., description="Default model for each provider")
    connected: List[str] = Field(..., description="Connected provider IDs")


# Provider Routes
@router.get(
    "",
    response_model=ProviderListResponse,
    summary="List providers",
    description="List all available AI providers"
)
async def list_providers() -> ProviderListResponse:
    """
    List all available providers
    
    Returns:
        List of providers with their models
    """
    try:
        # Initial discovery imports provider modules and uses a threading lock.
        # Keep that synchronous work off the server event loop.
        await _ensure_provider_initialized()
        
        # Get config for enabled/disabled providers
        try:
            config = await Config.get()
            await Provider.apply_config(config)
            disabled = set(config.disabled_providers or [])
            enabled_set = set(config.enabled_providers) if config.enabled_providers else None
        except Exception:
            config = None
            disabled = set()
            enabled_set = None
        
        # Only show providers the user has explicitly connected in flocks.json.
        # Built-in provider types remain discoverable via /api/provider/catalog.
        provider_ids = ConfigWriter.list_provider_ids()
        all_providers: List[ProviderInfo] = []
        connected_ids: List[str] = []
        default_models: Dict[str, str] = {}
        
        for provider_id in provider_ids:
            # Filter by enabled/disabled
            if enabled_set and provider_id not in enabled_set:
                continue
            if provider_id in disabled:
                continue
            
            provider = Provider.get(provider_id)
            if not provider:
                continue
            
            # Credentials are now resolved at config load time via
            # {secret:xxx} or {env:xxx} in flocks.json. Provider.apply_config()
            # above already configures providers from resolved config values.
            
            # Get models for this provider
            try:
                provider_models = Provider.list_models(provider_id)
            except (NotImplementedError, Exception) as model_err:
                # Skip providers that fail to load models
                log.warning("provider.list_models.failed", {
                    "provider_id": provider_id,
                    "error": str(model_err)
                })
                continue
            
            # Convert to response format - Flocks expects Dict[modelID, Model]
            models_dict: Dict[str, Dict[str, Any]] = {}
            first_model_id = None
            
            for model in provider_models:
                if first_model_id is None:
                    first_model_id = model.id
                models_dict[model.id] = _model_to_api_format(model)
            
            # Merge config-defined models
            if config:
                _merge_config_models(models_dict, provider_id, config)

            connected_ids.append(provider_id)
            
            provider_info = ProviderInfo(
                id=provider_id,
                name=provider.name,
                source="config",  # Provider source: env, config, custom, api
                env=[],  # Environment variable names (can be enhanced later)
                key=None,  # API key not exposed in list
                configured=provider.is_configured(),
                options={},
                models=models_dict,
            )
            
            all_providers.append(provider_info)
            
            # Set default model (first model in list)
            if not first_model_id and models_dict:
                first_model_id = next(iter(models_dict))
            if first_model_id:
                default_models[provider_id] = first_model_id
        
        return ProviderListResponse(
            all=all_providers,
            default=default_models,
            connected=connected_ids,
        )
    except Exception as e:
        import traceback
        error_msg = str(e) or repr(e)
        tb = traceback.format_exc()
        log.error("provider.list.error", {"error": error_msg, "traceback": tb})
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, 
            detail=error_msg or "Unknown error in list_providers"
        )


# Catalog endpoint - must be before /{provider_id} to avoid path conflict
@router.get(
    "/catalog",
    summary="Get provider catalog",
    description="Get all available provider types with metadata, credential schemas, and models",
)
async def get_provider_catalog():
    """Return all available provider types from the model catalog.

    Used by the frontend Add Provider dialog to populate the provider dropdown,
    auto-fill credential fields, and preview available models.

    All data comes from catalog.json — no hardcoded values.
    """
    from flocks.provider.model_catalog import get_raw_catalog, get_catalog

    raw_catalog = get_raw_catalog()
    parsed_catalog = get_catalog()

    providers = []
    for provider_id, raw in raw_catalog.items():
        entry = parsed_catalog.get(provider_id)
        if not entry:
            continue
        meta = entry["meta"]
        models = entry["models"]

        provider_data: Dict[str, Any] = {
            "id": provider_id,
            "name": raw["name"],
            "description": raw.get("description"),
            "credential_schemas": [s.model_dump() for s in meta.credential_schemas],
            "env_vars": raw.get("env_vars", []),
            "default_base_url": raw.get("default_base_url"),
            "model_count": len(models),
            "models": [
                {
                    "id": m.id,
                    "name": m.name,
                    "family": m.family,
                    "model_type": m.model_type.value,
                    "status": m.status.value,
                    "capabilities": {
                        "supports_tools": m.capabilities.supports_tools,
                        "supports_vision": m.capabilities.supports_vision,
                        "supports_reasoning": m.capabilities.supports_reasoning,
                        "supports_streaming": m.capabilities.supports_streaming,
                    },
                    "limits": {
                        "context_window": m.limits.context_window,
                        "max_input_tokens": m.limits.max_input_tokens,
                        "max_output_tokens": m.limits.max_output_tokens,
                    } if m.limits else None,
                    "pricing": {
                        "input": m.pricing.input,
                        "output": m.pricing.output,
                        "cache_read": m.pricing.cache_read,
                        "cache_write": m.pricing.cache_write,
                        "currency": m.pricing.currency,
                    } if m.pricing else None,
                }
                for m in models
            ],
        }
        # Propagate allow_multiple flag (only openai-compatible has it)
        if raw.get("allow_multiple"):
            provider_data["allow_multiple"] = True
        # Whether the add dialog offers the SSL certificate settings.
        provider_data["tls_configurable"] = _provider_tls_configurable(provider_id, raw.get("npm"))

        providers.append(provider_data)

    return {"providers": providers}


# Auth endpoint - must be before /{provider_id} to avoid path conflict
@router.get(
    "/auth",
    summary="Get provider auth methods",
    description="Retrieve available authentication methods for all AI providers",
)
async def get_all_provider_auth() -> Dict[str, List[Any]]:
    """
    Get provider authentication methods
    
    Returns a dict mapping provider IDs to available auth methods.
    Flocks compatible: GET /provider/auth
    """
    # TODO: Implement actual auth methods retrieval
    # Flocks format: Record<string, ProviderAuth.Method[]>
    return {}


# OAuth authorize endpoint - Flocks compatible
@router.post(
    "/{provider_id}/oauth/authorize",
    summary="OAuth authorize",
    description="Initiate OAuth authorization for a specific AI provider to get an authorization URL",
)
async def oauth_authorize(
    provider_id: str,
    method: int = 0,
    _admin: object = Depends(require_admin),
) -> Optional[Dict[str, Any]]:
    """
    Initiate OAuth authorization
    
    Flocks compatible: POST /provider/:providerID/oauth/authorize
    Request body: { method: number }
    Returns: Authorization URL and method or null
    """
    # TODO: Implement OAuth authorization
    # Return format: { url: string, method: 'browser' | 'redirect' } | null
    return None


# OAuth callback endpoint - Flocks compatible
@router.post(
    "/{provider_id}/oauth/callback",
    summary="OAuth callback",
    description="Handle the OAuth callback from a provider after user authorization",
)
async def oauth_callback(
    provider_id: str,
    method: int,
    code: Optional[str] = None,
    _admin: object = Depends(require_admin),
) -> bool:
    """
    Handle OAuth callback
    
    Flocks compatible: POST /provider/:providerID/oauth/callback
    Request body: { method: number, code?: string }
    Returns: boolean (success status)
    """
    # TODO: Implement OAuth callback handling
    return True


@router.get(
    "/api-services",
    summary="List API services",
    description="List all API services with enabled state, metadata, and cached status."
)
async def list_api_services_route():
    return await list_api_services()


@router.patch(
    "/api-services/{provider_id}",
    summary="Update API service",
    description="Update API service metadata or enable/disable the service and its tools."
)
@serialized_config_mutation
async def update_api_service_route(
    provider_id: str,
    request: Dict[str, Any] = Body(...),
    _admin: object = Depends(require_admin),
):
    try:
        payload = APIServiceUpdateRequest.model_validate(request)
    except ValidationError as exc:
        # Same shape FastAPI produces for a typed body (the model is defined
        # further down in this module, so it cannot be used as the annotation).
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=[{**error, "loc": ["body", *error["loc"]]} for error in json.loads(exc.json())],
        ) from exc
    return await update_api_service(provider_id, payload)


@router.delete(
    "/api-services/{provider_id}",
    response_model=Dict[str, bool],
    summary="Delete API service",
    description="Delete an API service configuration and its stored credential."
)
async def delete_api_service_route(
    provider_id: str,
    _admin: object = Depends(require_admin),
):
    return await delete_api_service(provider_id)


@router.get(
    "/{provider_id}",
    response_model=ProviderInfo,
    summary="Get provider",
    description="Get provider by ID"
)
async def get_provider(provider_id: str) -> ProviderInfo:
    """
    Get provider by ID
    
    Args:
        provider_id: Provider ID
        
    Returns:
        Provider information
    """
    try:
        await _ensure_provider_initialized()
        provider = Provider.get(provider_id)
        
        if not provider:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider {provider_id} not found"
            )
        
        config = await Config.get()
        await Provider.apply_config(config, provider_id=provider_id)
        
        # Credentials are resolved at config load time via {secret:xxx} in flocks.json.
        # Provider.apply_config() above already configures from resolved config.

        # Get models - Convert to Dict[modelID, Model] format for Flocks
        provider_models = Provider.list_models(provider_id)
        models_dict: Dict[str, Dict[str, Any]] = {}
        
        for model in provider_models:
            models_dict[model.id] = _model_to_api_format(model)
        
        # Merge config-defined models
        _merge_config_models(models_dict, provider_id, config)

        return ProviderInfo(
            id=provider_id,
            name=provider.name,
            source="config",  # Provider source
            env=[],  # Environment variable names
            key=None,  # API key not exposed
            configured=provider.is_configured(),
            options={},
            models=models_dict,
        )
    except HTTPException:
        raise
    except Exception as e:
        log.error("provider.get.error", {"error": str(e), "provider_id": provider_id})
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get(
    "/{provider_id}/models",
    summary="List models",
    description="List models for a provider"
)
async def list_models(provider_id: str) -> List[Dict[str, Any]]:
    """
    List models for a provider
    
    Args:
        provider_id: Provider ID
        
    Returns:
        List of models in Flocks-compatible format
    """
    try:
        await _ensure_provider_initialized()
        if provider_id not in ConfigWriter.list_provider_ids():
            return []
        config = await Config.get()
        await Provider.apply_config(config, provider_id=provider_id)
        provider_models = Provider.list_models(provider_id)

        models_dict: Dict[str, Dict[str, Any]] = {}
        for model in provider_models:
            models_dict[model.id] = _model_to_api_format(model)

        _merge_config_models(models_dict, provider_id, config)

        return list(models_dict.values())
    except Exception as e:
        log.error("provider.models.error", {"error": str(e), "provider_id": provider_id})
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


# API Key Configuration
class ProviderConfigRequest(BaseModel):
    """Provider configuration request"""
    api_key: Optional[str] = Field(None, description="API key")
    base_url: Optional[str] = Field(None, description="Custom base URL")
    custom_settings: Dict[str, Any] = Field(default_factory=dict, description="Custom settings")


@router.post(
    "/{provider_id}/configure",
    response_model=ProviderInfo,
    summary="Configure provider",
    description="Configure provider with API key and settings"
)
async def configure_provider(
    provider_id: str,
    config: ProviderConfigRequest,
    _admin: object = Depends(require_admin),
) -> ProviderInfo:
    """
    Configure provider
    
    Args:
        provider_id: Provider ID
        config: Configuration data
        
    Returns:
        Updated provider information
    """
    try:
        await _ensure_provider_initialized()
        provider = Provider.get(provider_id)
        
        if not provider:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider {provider_id} not found"
            )
        
        # Create provider config
        from flocks.provider.provider import ProviderConfig
        provider_config = ProviderConfig(
            provider_id=provider_id,
            api_key=config.api_key,
            base_url=_validated_base_url(config.base_url),
            custom_settings=config.custom_settings,
        )
        
        # Configure provider
        provider.configure(provider_config)
        
        # TODO: Save configuration to storage/config
        
        log.info("provider.configured", {"provider_id": provider_id})
        
        # Return updated provider info
        return await get_provider(provider_id)
    except HTTPException:
        raise
    except Exception as e:
        log.error("provider.configure.error", {"error": str(e), "provider_id": provider_id})
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.post(
    "/{provider_id}/test",
    summary="Test provider",
    description="Test provider connection"
)
async def test_provider(
    provider_id: str,
    _admin: object = Depends(require_admin),
) -> Dict[str, Any]:
    """
    Test provider connection
    
    Args:
        provider_id: Provider ID
        
    Returns:
        Test result
    """
    try:
        await _ensure_provider_initialized()
        provider = Provider.get(provider_id)
        
        if not provider:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider {provider_id} not found"
            )
        
        if not provider.is_configured():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Provider {provider_id} is not configured"
            )
        
        # TODO: Implement actual connection test
        # For now, just check if configured
        
        return {
            "success": True,
            "message": f"Provider {provider_id} is configured",
            "provider_id": provider_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        log.error("provider.test.error", {"error": str(e), "provider_id": provider_id})
        return {
            "success": False,
            "message": str(e),
            "provider_id": provider_id,
        }


# =============================================================================
# WebUI Enhancement Routes
# =============================================================================

@router.put(
    "/{provider_id}",
    response_model=ProviderInfo,
    summary="Update provider",
    description="Update provider configuration"
)
async def update_provider(
    provider_id: str,
    config: ProviderConfigRequest,
    _admin: object = Depends(require_admin),
) -> ProviderInfo:
    """
    Update provider configuration
    
    Updates the provider's API key, base URL, and custom settings.
    """
    try:
        await _ensure_provider_initialized()
        provider = Provider.get(provider_id)
        
        if not provider:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider {provider_id} not found"
            )
        
        # Create provider config
        from flocks.provider.provider import ProviderConfig
        provider_config = ProviderConfig(
            provider_id=provider_id,
            api_key=config.api_key,
            base_url=_validated_base_url(config.base_url),
            custom_settings=config.custom_settings,
        )
        
        # Update configuration
        provider.configure(provider_config)
        
        # Save to storage
        config_key = f"provider_config/{provider_id}"
        await Storage.write(config_key, {
            "provider_id": provider_id,
            "base_url": config.base_url,
            "custom_settings": config.custom_settings,
        })
        
        log.info("provider.updated", {"provider_id": provider_id})
        
        # Return updated provider info
        return await get_provider(provider_id)
    except HTTPException:
        raise
    except Exception as e:
        log.error("provider.update.error", {"error": str(e), "provider_id": provider_id})
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


# =============================================================================
# API Service Metadata
# =============================================================================

class APIServiceMetadata(BaseModel):
    """API service metadata"""
    name: str
    group: Optional[str] = None
    group_readonly: bool = False

    _validate_group = field_validator("group", mode="before")(normalize_api_service_group)

    version: Optional[str] = None
    description: Optional[str] = None
    description_cn: Optional[str] = None
    author: Optional[str] = None
    category: Optional[str] = None
    authentication: Optional[Dict[str, Any]] = None
    dependencies: Optional[List[str]] = None
    apis: Optional[List[Dict[str, Any]]] = None
    rate_limits: Optional[Dict[str, Any]] = None
    tags: Optional[List[str]] = None
    base_url: Optional[str] = None
    docs_url: Optional[str] = None
    credential_schema: Optional[List[Dict[str, Any]]] = None


class APIServiceSummary(BaseModel):
    """API service summary for the Tool API page."""
    id: str
    group: Optional[str] = None
    group_readonly: bool = False

    _validate_group = field_validator("group", mode="before")(normalize_api_service_group)

    name: str
    version: Optional[str] = None
    enabled: bool = True
    status: str = "unknown"
    message: Optional[str] = None
    latency_ms: Optional[int] = None
    checked_at: Optional[int] = None
    tool_count: int = 0
    description: Optional[str] = None
    description_cn: Optional[str] = None
    builtin: bool = False
    verify_ssl: bool = False
    integration_type: Optional[str] = None  # e.g. "device" for security device APIs
    vendor: Optional[str] = None  # Manufacturer key (threatbook, qianxin, sangfor, qingteng, ...)


class APIServiceUpdateRequest(BaseModel):
    """API service update request."""
    enabled: Optional[bool] = Field(None, description="Enable or disable the API service; omitted leaves it unchanged")
    verify_ssl: Optional[bool] = Field(None, description="SSL verification for HTTP requests (default: False)")
    group: Optional[str] = None

    _validate_group = field_validator("group", mode="before")(normalize_api_service_group)

    @field_validator("enabled", mode="before")
    @classmethod
    def validate_enabled(cls, value):
        if value is None:
            raise PydanticCustomError("bool_type", "enabled must be a boolean when provided")
        return value


def _get_api_service_enabled(provider_id: str) -> bool:
    """Return whether an API service is enabled in config."""
    raw_service = ConfigWriter.get_api_service_raw(provider_id) or {}
    return bool(raw_service.get("enabled", False))


def _get_api_service_tool_infos(provider_id: str) -> List[Any]:
    """Return all API tools that belong to the given service."""
    from flocks.tool.registry import ToolRegistry
    from flocks.server.routes.tool import _get_tool_source

    ToolRegistry.init()
    matched_tools: List[Any] = []
    for tool_info in ToolRegistry.list_tools():
        source, source_name = _get_tool_source(tool_info)
        if source in ("api", "device") and source_name == provider_id:
            matched_tools.append(tool_info)
    return matched_tools


def _is_api_service_builtin(provider_id: str, tools: Optional[List[Any]] = None) -> bool:
    """Check if an API service is built-in (project-level or core).

    Prefer the ``_provider.yaml`` descriptor location when available: a
    descriptor under ``<cwd>/.flocks/plugins/tools/api`` is project-level
    (built-in for delete-protection purposes), while a descriptor under
    ``~/.flocks/plugins/tools/api`` is user-installed and therefore
    deletable.  This avoids false positives when the in-memory tool
    registry still carries stale ``native=True`` flags for the same
    provider from an earlier refresh.

    When no descriptor exists (for older/core registrations), fall back to
    the historical rule: the service is built-in if it has at least one
    registered tool and ALL of its tools have ``native=True``.

    Pass pre-fetched *tools* to avoid a redundant registry scan.
    """
    from flocks.config.api_versioning import discover_api_service_descriptors

    project_root = Path.cwd() / ".flocks" / "plugins" / "tools" / "api"
    user_root = get_user_plugins_root() / "tools" / "api"

    for descriptor in discover_api_service_descriptors():
        if descriptor.storage_key != provider_id:
            continue
        provider_dir = descriptor.provider_yaml.parent.resolve()
        try:
            provider_dir.relative_to(project_root.resolve())
            return True
        except ValueError:
            pass
        try:
            provider_dir.relative_to(user_root.resolve())
            return False
        except ValueError:
            pass

    if tools is None:
        tools = _get_api_service_tool_infos(provider_id)
    if not tools:
        return False
    return all(getattr(t, "native", False) for t in tools)


def _set_api_service_tools_enabled(provider_id: str, enabled: bool) -> int:
    """Synchronize the enabled state of all tools under an API service."""
    from flocks.tool.registry import ToolRegistry

    ToolRegistry.init()
    with ToolRegistry._refresh_lock:
        matched_tools = _get_api_service_tool_infos(provider_id)
        tool_settings = ConfigWriter.list_tool_settings()
        previous_states = {
            tool_info.name: bool(tool_info.enabled)
            for tool_info in matched_tools
        }
        for tool_info in matched_tools:
            default_enabled = ToolRegistry.get_default_enabled(tool_info.name)
            effective_enabled = enabled and (
                default_enabled if default_enabled is not None else True
            )
            setting = tool_settings.get(tool_info.name)
            if isinstance(setting, dict) and "enabled" in setting:
                effective_enabled = enabled and bool(setting["enabled"])
            tool_info.enabled = effective_enabled
            if effective_enabled and not previous_states[tool_info.name]:
                ToolRegistry._reset_failure_state(tool_info.name)
        if any(
            previous_states[tool_info.name] != bool(tool_info.enabled)
            for tool_info in matched_tools
        ):
            ToolRegistry._bump_revision("api_service_tool_state")
    if matched_tools:
        try:
            from flocks.server.routes.tool import _invalidate_tool_summary_cache

            _invalidate_tool_summary_cache()
        except Exception as e:
            log.debug("tool.summary_cache.invalidate_failed", {
                "provider_id": provider_id,
                "error": str(e),
            })
    return len(matched_tools)


async def _read_api_service_status_cache(max_age_seconds: Optional[int] = 24 * 3600) -> Dict[str, Any]:
    """Read cached API service statuses."""
    try:
        await Storage.init()
        cached = await Storage.read(_API_SERVICE_STATUS_KEY) or {}
        checked_at = cached.get("checked_at", 0)
        if max_age_seconds is not None and checked_at:
            if time.time() - checked_at > max_age_seconds:
                return {}
        return cached.get("statuses", {})
    except Exception as e:
        log.warning("api_service_status.read_error", {"error": str(e)})
        return {}


async def _write_api_service_status_cache(statuses: Dict[str, Any]) -> None:
    """Persist API service status cache."""
    await Storage.init()
    await Storage.write(_API_SERVICE_STATUS_KEY, {
        "statuses": statuses,
        "checked_at": int(time.time()),
    })


async def _save_api_service_status_if_configured(provider_id: str, response: Dict[str, Any]) -> None:
    """Persist API test status only when the provider is configured as an API service."""
    from flocks.tool.credential_context import is_temporary_credential_override_active

    if is_temporary_credential_override_active():
        return
    raw_service = ConfigWriter.get_api_service_raw(provider_id)
    if raw_service is None or set(raw_service) <= {"group"}:
        return
    if raw_service.get("enabled") is False:
        return
    await _save_api_service_status(provider_id, response)


def _build_api_service_summary(
    provider_id: str,
    raw_statuses: Dict[str, Any],
) -> APIServiceSummary:
    """Build API service summary used by the Tool API page."""
    meta = _load_api_service_summary_metadata_data(provider_id) or {}
    enabled = _get_api_service_enabled(provider_id)
    cached_status = raw_statuses.get(provider_id) or {}
    matched_tools = _get_api_service_tool_infos(provider_id)

    status = "disabled" if not enabled else cached_status.get("status", "unknown")
    raw_config = ConfigWriter.get_api_service_raw(provider_id) or {}
    # "verify_ssl" is canonical; fall back to legacy "ssl_verify" for backward compatibility
    verify_ssl_raw = raw_config.get("verify_ssl", raw_config.get("ssl_verify", meta.get("verify_ssl", False)))
    if isinstance(verify_ssl_raw, str):
        verify_ssl = verify_ssl_raw.strip().lower() in {"1", "true", "yes", "on"}
    else:
        verify_ssl = bool(verify_ssl_raw)
    version = extract_provider_version(meta)

    return APIServiceSummary(
        id=provider_id,
        group=meta.get("group"),
        group_readonly=meta.get("group_readonly", False),
        name=meta.get("name", provider_id),
        version=version,
        enabled=enabled,
        status=status,
        message=cached_status.get("message"),
        latency_ms=cached_status.get("latency_ms"),
        checked_at=cached_status.get("checked_at"),
        tool_count=len(matched_tools),
        description=meta.get("description"),
        description_cn=meta.get("description_cn"),
        builtin=_is_api_service_builtin(provider_id, matched_tools),
        verify_ssl=verify_ssl,
        integration_type=meta.get("integration_type"),
        vendor=meta.get("vendor"),
    )


def _disambiguate_summary_names(summaries: List[APIServiceSummary]) -> None:
    """Append ``" (v<version>)"`` to multi-version entries so users can
    tell sibling installs apart in the Tools UI.

    Two scenarios drive this:

    * **Same ``name`` field** — e.g. two ``onesig`` plugins where each
      ``_provider.yaml`` carries ``name: onesig`` for different
      versions. Without a suffix the UI shows two identical rows.
    * **Multiple versions of the same ``service_id``** — sibling
      installs may already have distinct names (one author baked
      the version into ``name``, the other did not). We still append
      the suffix to the *short* name(s) so users see consistent
      version labelling across all rows of a service family.

    The suffix is skipped when the existing ``name`` already
    contains the version string verbatim (avoids ``onesig_v2_5_3
    (v2.5.3)`` noise when authors embed the version in ``name``).
    Single-version entries are left untouched.
    """
    from collections import defaultdict

    by_name: Dict[str, List[APIServiceSummary]] = defaultdict(list)
    for item in summaries:
        by_name[item.name].append(item)

    versioned_storage_keys = {
        item.id for item in summaries
        if item.version and item.id != _strip_version_suffix(item.id, item.version)
    }
    family_counts: Dict[str, int] = defaultdict(int)
    for item in summaries:
        if item.id in versioned_storage_keys and item.version:
            family_counts[_strip_version_suffix(item.id, item.version)] += 1

    for item in summaries:
        if not item.version:
            continue
        same_name_siblings = len(by_name[item.name]) > 1
        family_root = _strip_version_suffix(item.id, item.version) if item.id in versioned_storage_keys else None
        family_siblings = family_root is not None and family_counts[family_root] > 1
        if not (same_name_siblings or family_siblings):
            continue
        if item.version in item.name:
            continue
        item.name = f"{item.name} (v{item.version})"


def _strip_version_suffix(storage_key: str, version: str) -> str:
    """Reverse :func:`derive_storage_key` to recover the bare ``service_id``.

    ``derive_storage_key("onesig_api", "2.5.3 D20260321")`` returns
    ``onesig_api_v2_5_3_D20260321``; this helper rebuilds the
    ``_v<sanitised>`` tail using the same sanitiser and chops it off
    so callers can group sibling installs by family. Falls back to
    *storage_key* when the suffix isn't present (e.g. legacy
    unversioned entries).
    """
    import re

    sanitised = re.sub(r"[^A-Za-z0-9]+", "_", str(version)).strip("_")
    if not sanitised:
        return storage_key
    suffix = f"_v{sanitised}"
    if storage_key.endswith(suffix):
        return storage_key[: -len(suffix)]
    return storage_key


async def list_api_services() -> List[APIServiceSummary]:
    try:
        from flocks.tool.registry import ToolRegistry
        from flocks.config.api_versioning import shadowed_legacy_ids

        await ToolRegistry.init_async()

        configured_services = set(ConfigWriter.list_api_services_raw().keys())
        discovered_services = ToolRegistry.get_api_service_ids()
        raw_statuses = await _read_api_service_status_cache()

        service_ids = configured_services | discovered_services
        # Hide each legacy ``api_services[<service_id>]`` block once its
        # versioned ``<service_id>_v<version>`` counterpart exists, so
        # the user does not see duplicate entries after migration.
        service_ids -= shadowed_legacy_ids(service_ids)
        summaries = [
            _build_api_service_summary(provider_id, raw_statuses)
            for provider_id in service_ids
        ]
        _disambiguate_summary_names(summaries)
        summaries.sort(key=lambda item: (
            0 if item.enabled else 1,
            0 if item.status == "connected" else 1,
            item.name.lower(),
        ))
        return summaries
    except Exception as e:
        log.error("api_services.list.error", {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@serialized_config_mutation
async def update_api_service(provider_id: str, request: APIServiceUpdateRequest) -> APIServiceSummary:
    try:
        from flocks.tool.registry import ToolRegistry

        from flocks.config.api_versioning import versioned_storage_key_for

        # Resolve legacy aliases once; reads and writes must target the same native record.
        provider_id = versioned_storage_key_for(provider_id) or provider_id
        if not request.model_fields_set:
            raise HTTPException(status_code=400, detail="No updates provided")
        raw_existing = ConfigWriter.get_api_service_raw(provider_id)
        existing = dict(raw_existing or {})
        if "group" in request.model_fields_set:
            descriptor = _find_api_service_descriptor(provider_id)
            if descriptor is not None and descriptor.storage_key != provider_id:
                raise HTTPException(status_code=400, detail="Use the API service's versioned storage key")
            if (
                raw_existing is None
                and descriptor is None
                and provider_id not in ToolRegistry.get_api_service_ids()
            ):
                raise HTTPException(status_code=404, detail=f"API service not found: {provider_id}")
            definition = _load_provider_yaml_summary_metadata(provider_id) if raw_existing is None else None
            if definition and definition.get("group_readonly"):
                if request.group != normalize_api_service_group(definition.get("group")):
                    raise HTTPException(status_code=400, detail="System API definition group is read-only")
                if request.model_fields_set == {"group"}:
                    return _build_api_service_summary(provider_id, await _read_api_service_status_cache())
                # Reposting the fixed default is a no-op; a real connection
                # update may still create the ordinary editable config record.
            else:
                existing["group"] = request.group or ""
        await ToolRegistry.init_async()
        if (
            raw_existing is None
            and provider_id not in ToolRegistry.get_api_service_ids()
            and _find_api_service_descriptor(provider_id) is None
        ):
            raise HTTPException(status_code=404, detail="API service not found")
        if request.enabled is not None:
            existing["enabled"] = request.enabled
        if request.verify_ssl is not None:
            existing["verify_ssl"] = request.verify_ssl
        ConfigWriter.set_api_service(provider_id, existing)
        _clear_api_service_summary_metadata_cache(provider_id)

        statuses = await _read_api_service_status_cache()
        matched_count = 0
        if request.enabled is not None:
            async with ToolRegistry.write_lock():
                matched_count = _set_api_service_tools_enabled(provider_id, request.enabled)
            if request.enabled:
                status_payload = statuses.get(provider_id, {})
                if status_payload.get("status") == "disabled":
                    statuses.pop(provider_id, None)
            else:
                statuses[provider_id] = {
                    "status": "disabled",
                    "message": "Service disabled",
                    "checked_at": int(time.time()),
                }
            await _write_api_service_status_cache(statuses)

        log.info("api_service.updated", {
            "provider_id": provider_id,
            "enabled": request.enabled,
            "verify_ssl": request.verify_ssl,
            "matched_tools": matched_count,
        })
        return _build_api_service_summary(provider_id, statuses)
    except HTTPException:
        raise
    except Exception as e:
        log.error("api_service.update.error", {
            "provider_id": provider_id,
            "enabled": request.enabled,
            "error": str(e),
        })
        raise HTTPException(status_code=500, detail=str(e))


def _find_user_installed_tool_plugin_for(storage_key: str) -> Optional[tuple[str, str]]:
    """Return ``(plugin_type, plugin_id)`` backing *storage_key*, if any.

    Walks the discovered ``ApiServiceDescriptor`` set, finds the
    ``_provider.yaml`` matching *storage_key*, and resolves it to the
    enclosing user-installed plugin directory id. ``plugin_type`` is
    ``"device"`` when the descriptor lives under ``<tools>/device/`` or
    when ``_provider.yaml`` declares ``integration_type: device`` —
    otherwise ``"tool"``. Returns ``None`` if no descriptor matches OR
    the descriptor lives outside ``~/.flocks/plugins/`` (project-level
    / built-in installs are kept intact — only user-level installs
    cascade).
    """
    import yaml

    from flocks.config.api_versioning import discover_api_service_descriptors
    from flocks.hub import local as hub_local

    user_root = (get_user_plugins_root() / "tools").resolve()
    for descriptor in discover_api_service_descriptors(refresh=True):
        if descriptor.storage_key != storage_key:
            continue
        plugin_dir = descriptor.provider_yaml.parent.resolve()
        try:
            plugin_dir.relative_to(user_root)
        except ValueError:
            return None  # Not under the user-level install root.
        plugin_id = plugin_dir.name

        plugin_type = "tool"
        if plugin_dir.parent.name == "device":
            plugin_type = "device"
        else:
            try:
                provider_yaml = yaml.safe_load(descriptor.provider_yaml.read_text(encoding="utf-8"))
                if (
                    isinstance(provider_yaml, dict)
                    and str(provider_yaml.get("integration_type") or "").strip().lower() == "device"
                ):
                    plugin_type = "device"
            except Exception:
                pass

        # Confirm the catalog tracks this as an installed plugin so
        # we never try to "uninstall" a stray on-disk dir.
        record = hub_local.get_record(plugin_type, plugin_id)
        if record is not None:
            return (plugin_type, plugin_id)
        # Fall back to the opposite type when the record was saved
        # before ``device`` became a first-class Hub type.
        legacy_type = "tool" if plugin_type == "device" else "device"
        legacy_record = hub_local.get_record(legacy_type, plugin_id)
        if legacy_record is not None:
            return (legacy_type, plugin_id)
        if hub_local.infer_local_install(plugin_type, plugin_id) is not None:
            return (plugin_type, plugin_id)
    return None


@serialized_config_mutation
async def delete_api_service(provider_id: str) -> Dict[str, Any]:
    """Delete an API service configuration and its stored credential.

    When the service is backed by a user-installed plugin (i.e. lives
    under ``~/.flocks/plugins/tools/``), the plugin itself is also
    uninstalled so the FlocksHub catalog flips back to ``available`` —
    otherwise the catalog would still show the plugin as ``installed``
    despite the user explicitly deleting "the API". Project-level /
    built-in plugins are left untouched (they're guarded by
    :func:`_is_api_service_builtin` above).
    """
    from flocks.hub.installer import uninstall_plugin
    from flocks.security import get_secret_manager
    from flocks.tool.registry import ToolRegistry

    try:
        if _is_api_service_builtin(provider_id):
            raise HTTPException(
                status_code=403,
                detail=f"Cannot delete built-in API service '{provider_id}'"
            )

        raw_service = ConfigWriter.get_api_service_raw(provider_id) or {}
        metadata = _load_api_service_metadata_data(provider_id) or {}
        secret_ids: List[str] = []
        for field_name in _get_api_service_secret_field_names(provider_id, metadata):
            secret_ids.extend(
                candidate
                for candidate in _get_api_service_secret_candidates(provider_id, raw_service, field_name=field_name)
                if candidate not in secret_ids
            )

        # Resolve backing plugin BEFORE we mutate config — once
        # ``remove_api_service`` runs, ``discover_api_service_descriptors``
        # still works (it scans ``_provider.yaml`` on disk, not config),
        # but doing this first keeps the order easy to reason about.
        backing_plugin = _find_user_installed_tool_plugin_for(provider_id)

        removed_config = ConfigWriter.remove_api_service(provider_id)
        _clear_api_service_summary_metadata_cache(provider_id)

        secrets = get_secret_manager()
        deleted_secret = False
        for secret_id in secret_ids:
            deleted_secret = secrets.delete(secret_id) or deleted_secret

        statuses = await _read_api_service_status_cache()
        if provider_id in statuses:
            statuses.pop(provider_id, None)
            await _write_api_service_status_cache(statuses)

        async with ToolRegistry.write_lock():
            matched_count = _set_api_service_tools_enabled(provider_id, False)

        uninstalled_plugin = False
        if backing_plugin is not None:
            backing_plugin_type, backing_plugin_id = backing_plugin
            try:
                # ``uninstall_plugin`` itself calls
                # ``_cleanup_orphan_api_services`` for the plugin's
                # storage_keys, but ``provider_id`` is already gone from
                # config at this point so that pass is a no-op for it.
                uninstalled_plugin = await uninstall_plugin(backing_plugin_type, backing_plugin_id)
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("api_service.delete.plugin_uninstall_failed", {
                    "provider_id": provider_id,
                    "plugin_type": backing_plugin_type,
                    "plugin_id": backing_plugin_id,
                    "error": str(exc),
                })
        else:
            backing_plugin_id = None

        if not removed_config and not deleted_secret and not uninstalled_plugin:
            raise HTTPException(status_code=404, detail="API service not found")

        log.info("api_service.deleted", {
            "provider_id": provider_id,
            "removed_config": removed_config,
            "deleted_secret": deleted_secret,
            "matched_tools": matched_count,
            "uninstalled_plugin": backing_plugin_id if uninstalled_plugin else None,
        })
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        log.error("api_service.delete.error", {
            "provider_id": provider_id,
            "error": str(e),
        })
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{provider_id}/metadata",
    response_model=APIServiceMetadata,
    summary="Get API service metadata",
    description="Get metadata for an API service including endpoints, authentication, etc."
)
async def get_api_service_metadata(provider_id: str):
    """Get API service metadata from config, metadata JSON, or _provider.yaml."""
    try:
        data = _load_api_service_metadata_data(provider_id)

        if not data:
            return APIServiceMetadata(
                name=provider_id,
                description=f"API service: {provider_id}"
            )

        base_url = data.get("base_url")
        if not base_url:
            defaults = data.get("defaults", {})
            base_url = defaults.get("base_url")
        if not base_url and data.get("apis") and len(data["apis"]) > 0:
            first_endpoint = data["apis"][0].get("endpoint", "")
            if first_endpoint:
                from urllib.parse import urlparse
                parsed = urlparse(first_endpoint)
                base_url = f"{parsed.scheme}://{parsed.netloc}"

        auth = data.get("authentication") or data.get("auth")
        if auth and isinstance(auth, dict) and "secret" in auth and "type" not in auth:
            auth = {
                "type": "api_key",
                "secret_key": auth["secret"],
                "description": f"API key (stored as '{auth['secret']}')",
                **{k: v for k, v in auth.items() if k != "secret"},
            }

        return APIServiceMetadata(
            name=data.get("name", provider_id),
            group=data.get("group"),
            group_readonly=data.get("group_readonly", False),
            version=data.get("version"),
            description=data.get("description"),
            description_cn=data.get("description_cn"),
            author=data.get("author"),
            category=data.get("category") or data.get("defaults", {}).get("category"),
            authentication=auth,
            dependencies=data.get("dependencies"),
            apis=data.get("apis"),
            rate_limits=data.get("rate_limits"),
            tags=data.get("tags"),
            base_url=base_url,
            docs_url=data.get("docs_url"),
            credential_schema=[field.model_dump() for field in _build_api_service_credential_schema(provider_id, data)],
        )
    except Exception as e:
        log.error("api.metadata.error", {"provider_id": provider_id, "error": str(e)})
        return APIServiceMetadata(
            name=provider_id,
            description=f"API service: {provider_id}"
        )

# =============================================================================
# Credentials Management (Similar to MCP)
# =============================================================================

class ProviderCredentialRequest(BaseModel):
    """Request to set provider credentials.

    secret_id:     The key used in .secret.json (e.g., "anthropic_api_key").
                   If not provided, auto-generated as "{provider_id}_api_key".
    api_key:       The secret value to store.
    base_url:      Optional base URL to store.
    provider_name: Optional display name for the provider (used by openai-compatible).
    """
    secret_id: Optional[str] = Field(None, description="Secret ID in .secret.json")
    api_key: Optional[str] = Field(None, description="API key value")
    secret: Optional[str] = Field(None, description="Secondary secret value for custom API services")
    base_url: Optional[str] = Field(None, description="Base URL for the provider")
    username: Optional[str] = Field(None, description="Optional username for API services")
    fields: Optional[Dict[str, Optional[str]]] = Field(None, description="Dynamic service credential fields")
    provider_name: Optional[str] = Field(None, description="Display name for the provider")
    skip_catalog_bootstrap: bool = Field(False, description="Keep the model inventory explicitly managed instead of adding catalog defaults")
    verify_ssl: Optional[bool] = Field(
        None,
        description=(
            "LLM providers: check the server certificate (default). False turns the checks off "
            "and accepts older TLS handshakes; omitted leaves the setting unchanged."
        ),
    )
    ca_cert: Optional[str] = Field(
        None,
        max_length=MAX_CA_CERT_CHARS,
        description="LLM providers: CA certificate in PEM, or its absolute path on the server; empty removes it, omitted leaves it unchanged.",
    )


class ProviderCredentialResponse(BaseModel):
    """Response with credential info"""
    secret_id: Optional[str] = None
    api_key: Optional[str] = None
    api_key_masked: Optional[str] = None
    secret: Optional[str] = None
    secret_masked: Optional[str] = None
    base_url: Optional[str] = None
    username: Optional[str] = None
    fields: Optional[Dict[str, Optional[str]]] = None
    secret_ids: Optional[Dict[str, str]] = None
    has_credential: bool
    # LLM providers only: the TLS settings (flocks.provider.tls) and whether
    # this provider's client follows them.
    verify_ssl: Optional[bool] = None
    ca_cert: Optional[str] = None
    tls_configurable: bool = False


def _load_llm_provider_credentials(
    provider_id: str,
    *,
    reveal_api_key: bool = False,
) -> ProviderCredentialResponse:
    from flocks.security import get_secret_manager

    secrets = get_secret_manager()

    secret_id = f"{provider_id}_llm_key"
    api_key = secrets.get(secret_id)
    if not api_key:
        secret_id = f"{provider_id}_api_key"
        api_key = secrets.get(secret_id)
    if not api_key:
        api_key = _get_inline_provider_api_key(provider_id)

    base_url = None
    options: Dict[str, Any] = {}
    raw_provider = ConfigWriter.get_provider_raw(provider_id)
    if raw_provider:
        raw_options = raw_provider.get("options")
        options = raw_options if isinstance(raw_options, dict) else {}
        base_url = options.get("baseURL") or options.get("base_url")
    if not base_url:
        base_url = secrets.get(f"{provider_id}_base_url")

    is_placeholder = _is_placeholder_api_key(api_key)
    ui_api_key = None if is_placeholder else api_key
    ca_cert = options.get(CA_CERT_KEY)

    return ProviderCredentialResponse(
        secret_id=secret_id if api_key else None,
        api_key=(ui_api_key if reveal_api_key and provider_id not in {"threatbook-cn-llm", "threatbook-io-llm"} else None),
        api_key_masked=(
            f"{ui_api_key[:4]}****{ui_api_key[-4:]}"
            if ui_api_key and len(ui_api_key) > 8
            else "********" if ui_api_key else None
        ),
        base_url=base_url,
        has_credential=bool(api_key),
        verify_ssl=resolve_verify_ssl(options),
        ca_cert=(ca_cert.strip() or None) if isinstance(ca_cert, str) else None,
        tls_configurable=_provider_tls_configurable(provider_id, (raw_provider or {}).get("npm")),
    )


# npm packages whose providers are built on a client that follows the TLS
# settings (flocks.provider.tls), for providers not registered yet.
_TLS_CONFIGURABLE_NPMS = frozenset({
    "@ai-sdk/openai-compatible",
    "@ai-sdk/cherry",
    "@ai-sdk/openai",
    "@ai-sdk/anthropic",
    "@ai-sdk/azure",
})


def _provider_tls_configurable(provider_id: str, npm: Optional[str] = None) -> bool:
    """Whether ``verify_ssl`` / ``ca_cert`` reach this provider's HTTP client."""
    provider = Provider._providers.get(provider_id)
    if provider is not None:
        return bool(getattr(provider, "SUPPORTS_TLS_SETTINGS", False))
    if npm is None:
        try:
            from flocks.provider.model_catalog import get_raw_catalog

            npm = (get_raw_catalog().get(provider_id) or {}).get("npm")
        except Exception:
            npm = None
    return npm in _TLS_CONFIGURABLE_NPMS


def _requested_tls_options(request: "ProviderCredentialRequest") -> Optional[Dict[str, Any]]:
    """The TLS options a credentials request sets, checked; ``None`` when it sets none.

    ``verify_ssl`` true and an empty ``ca_cert`` remove the keys, so a provider
    left at the defaults keeps no TLS options at all.
    """
    if request.verify_ssl is None and request.ca_cert is None:
        return None
    updates: Dict[str, Any] = {}
    if request.verify_ssl is not None:
        updates[VERIFY_SSL_KEY] = None if request.verify_ssl else False
    if request.ca_cert is not None:
        try:
            updates[CA_CERT_KEY] = validate_ca_cert(request.ca_cert)
        except CACertError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return updates


def _merge_tls_options(options: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(options)
    if VERIFY_SSL_KEY in updates:
        merged.pop(LEGACY_VERIFY_SSL_KEY, None)
    for key, value in updates.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


@router.get(
    "/{provider_id}/credentials",
    response_model=ProviderCredentialResponse,
    summary="Get provider credentials (masked)",
    description="Get masked credential information for a registered LLM provider."
)
async def get_provider_credentials(
    provider_id: str,
    _admin: object = Depends(require_admin),
):
    """Get credential info for an LLM provider (_llm_key convention).

    - api_key: from .secret.json  (_llm_key first, legacy _api_key fallback)
    - base_url: from flocks.json provider.{id}.options.baseURL (raw, unresolved)

    For API services use GET /{provider_id}/service-credentials instead.
    """
    try:
        return _load_llm_provider_credentials(provider_id)
    except Exception as e:
        log.error("provider.credentials.get.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/{provider_id}/credentials/reveal",
    response_model=ProviderCredentialResponse,
    summary="Reveal provider credentials",
    description="Reveal non-ThreatBook LLM credentials to an administrator; ThreatBook keys remain masked.",
)
async def reveal_provider_credentials(
    provider_id: str,
    request: Request,
    response: Response,
    admin: AuthUser = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"

    if provider_id in {"threatbook-cn-llm", "threatbook-io-llm"}:
        return await get_provider_credentials(provider_id, admin)

    try:
        credentials = _load_llm_provider_credentials(provider_id, reveal_api_key=True)
        try:
            await emit_audit_event(
                "provider.credentials_reveal",
                {
                    "action": "credentials_reveal",
                    "actor_id": admin.id,
                    "actor_name": admin.username,
                    "user_id": admin.id,
                    "username": admin.username,
                    "provider_id": provider_id,
                    "secret_id": credentials.secret_id,
                    "ip": get_request_ip(request),
                    "user_agent": get_request_user_agent(request),
                },
            )
        except Exception as audit_error:
            log.warn(
                "provider.credentials.reveal.audit_failed",
                {"provider_id": provider_id, "error": str(audit_error)},
            )
        return credentials
    except Exception as e:
        log.error("provider.credentials.reveal.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/{provider_id}/credentials",
    response_model=Dict[str, Any],
    summary="Set provider credentials",
    description="Set authentication credentials for a provider or API service."
)
@serialized_config_mutation
async def set_provider_credentials(
    provider_id: str,
    request: ProviderCredentialRequest,
    _admin: object = Depends(require_admin),
):
    """Set credentials for a provider.

    - api_key → .secret.json
    - base_url → flocks.json provider.{id}.options.baseURL
    - Ensures provider entry exists in flocks.json
    - Configures provider runtime immediately
    """
    from flocks.security import get_secret_manager
    from flocks.provider.provider import ProviderConfig

    try:
        # OpenAI-compatible endpoints (e.g. internal LLM gateways without auth)
        # and user-defined custom-* providers may legitimately have no API key.
        # For an already configured provider, an omitted/blank key means "keep
        # the existing secret" so callers can safely update only the base URL
        # or model selection without receiving the original key back first.
        api_key_optional = (
            provider_id in {"openai-compatible", "cherry", "ollama", "local"} or provider_id.startswith("custom-")
        )
        _validated_base_url(request.base_url)
        if (
            ConfigWriter.get_provider_raw(provider_id) is None
            and not _is_creatable_provider_id(provider_id)
        ):
            # Unknown id and nothing to update: refuse before touching
            # .secret.json / flocks.json so no bogus provider is persisted.
            raise HTTPException(status_code=404, detail=f"Unknown provider: {provider_id}")
        tls_updates = _requested_tls_options(request)
        if tls_updates is not None:
            await _ensure_provider_initialized()
            raw_for_npm = ConfigWriter.get_provider_raw(provider_id) or {}
            if not _provider_tls_configurable(provider_id, raw_for_npm.get("npm")):
                raise HTTPException(status_code=400, detail="该模型服务不支持 SSL 证书设置。")
        secrets = get_secret_manager()
        secret_id = request.secret_id or f"{provider_id}_llm_key"
        effective_api_key = (request.api_key or "").strip()
        preserve_existing_secret = False

        if not effective_api_key:
            existing_secret_ids = [secret_id]
            legacy_secret_id = f"{provider_id}_api_key"
            if request.secret_id is None and legacy_secret_id not in existing_secret_ids:
                existing_secret_ids.append(legacy_secret_id)

            for candidate in existing_secret_ids:
                existing_value = secrets.get(candidate)
                if isinstance(existing_value, str) and existing_value.strip():
                    secret_id = candidate
                    effective_api_key = existing_value.strip()
                    preserve_existing_secret = True
                    break

            if not effective_api_key:
                inline_api_key = _get_inline_provider_api_key(provider_id)
                if inline_api_key:
                    effective_api_key = inline_api_key
                    preserve_existing_secret = True

            if not effective_api_key:
                if not api_key_optional:
                    raise HTTPException(status_code=400, detail="API key required")
                # Persist a sentinel value so downstream OpenAI SDK clients
                # (which require a non-empty key argument) keep working.
                effective_api_key = _NO_API_KEY_PLACEHOLDER

        # 1. Save API key to .secret.json using _llm_key convention for LLM providers
        if preserve_existing_secret:
            log.info("provider.credentials.preserved", {
                "provider_id": provider_id,
                "secret_id": secret_id,
                "base_url": request.base_url,
            })
        else:
            if not api_key_is_sendable(effective_api_key):
                raise HTTPException(status_code=400, detail=UNSENDABLE_API_KEY_MESSAGE)
            secrets.set(secret_id, effective_api_key)
            if _is_placeholder_api_key(effective_api_key):
                masked = _NO_API_KEY_LOG_MARKER
            elif len(effective_api_key) > 8:
                masked = f"{effective_api_key[:4]}***{effective_api_key[-4:]}"
            else:
                masked = "***"
            log.info("provider.credentials.saving", {
                "provider_id": provider_id,
                "secret_id": secret_id,
                "api_key_masked": masked,
                "api_key_optional": api_key_optional,
                "base_url": request.base_url,
            })

        # 2. Ensure provider entry exists in flocks.json and update base_url / name
        raw_provider = ConfigWriter.get_provider_raw(provider_id)
        if raw_provider:
            # ThreatBook onboarding may precede catalog sync on first run or
            # upgrade. Other providers keep their model list when rotating keys.
            if (
                not preserve_existing_secret
                and not request.skip_catalog_bootstrap
                and raw_provider.get("model_sync") != "manual"
                and provider_id in _THREATBOOK_LLM_PROVIDER_IDS
            ):
                from flocks.provider.model_catalog import get_provider_model_definitions, set_new_model_default

                models = dict(raw_provider.get("models") or {})
                raw_provider["models"] = models
                missing = [m for m in get_provider_model_definitions(provider_id) if m.id not in models]
                for model in missing:
                    models[model.id] = {"name": model.name}
                    set_new_model_default(provider_id, raw_provider, model.id)
                if missing:
                    ConfigWriter.add_provider(provider_id, raw_provider)
            # Provider already exists — update base_url and name if provided
            if request.base_url is not None:
                ConfigWriter.update_provider_field(
                    provider_id, "options.baseURL", request.base_url
                )
            if not preserve_existing_secret:
                # A newly supplied key uses the canonical secret reference so the
                # next apply_config resolves the key that was just saved (a
                # custom secret_id would otherwise leave flocks.json pointing at
                # the old secret), even when the URL is unchanged (including an
                # incomplete first-run entry). When preserving a stored or inline
                # key, leave its existing config reference untouched.
                ConfigWriter.update_provider_field(
                    provider_id, "options.apiKey", f"{{secret:{secret_id}}}"
                )
            if request.provider_name:
                ConfigWriter.update_provider_field(
                    provider_id, "name", request.provider_name
                )
            if request.skip_catalog_bootstrap:
                ConfigWriter.update_provider_field(provider_id, "model_sync", "manual")
            if tls_updates is not None:
                current = ConfigWriter.get_provider_raw(provider_id) or {}
                current_options = current.get("options")
                ConfigWriter.update_provider_field(
                    provider_id,
                    "options",
                    _merge_tls_options(current_options if isinstance(current_options, dict) else {}, tls_updates),
                )
        else:
            # Provider not yet in flocks.json — create a minimal entry, but only
            # for ids the system actually knows (catalog / registered SDK
            # provider / the generic openai-compatible id). Anything else would
            # silently persist a bogus provider (e.g. "null") with an
            # openai-compatible npm package and show up as "connected".
            # (validated up-front, before any secret is written)
            # Use model_catalog for model defaults; fall back to SDK built-ins.
            npm = _get_npm_package(provider_id)
            models: dict = {}
            try:
                from flocks.provider.model_catalog import get_provider_model_definitions
                defs = get_provider_model_definitions(provider_id)
                if defs:
                    models = {m.id: {"name": m.name} for m in defs}
            except Exception:
                pass

            if not models:
                try:
                    sdk_provider = Provider.get(provider_id)
                    if sdk_provider:
                        for m in sdk_provider.get_models():
                            models[m.id] = {"name": m.name}
                            window = getattr(getattr(m, "capabilities", None), "context_window", None)
                            if isinstance(window, int) and window > 0:
                                models[m.id]["context_window"] = window
                except Exception:
                    pass

            # Resolve base_url: request > catalog > SDK default
            effective_base_url = request.base_url
            if not effective_base_url:
                try:
                    from flocks.provider.model_catalog import get_raw_catalog
                    raw_catalog = get_raw_catalog()
                    catalog_entry = raw_catalog.get(provider_id, {})
                    effective_base_url = catalog_entry.get("default_base_url")
                except Exception:
                    pass
            if not effective_base_url:
                sdk_provider = Provider.get(provider_id)
                if sdk_provider and hasattr(sdk_provider, "DEFAULT_BASE_URL"):
                    effective_base_url = sdk_provider.DEFAULT_BASE_URL or None

            config_dict = ConfigWriter.build_provider_config(
                provider_id,
                npm=npm,
                base_url=effective_base_url,
                models=models,
            )
            if request.skip_catalog_bootstrap:
                models = {}
                config_dict["models"] = {}
                config_dict["model_sync"] = "manual"
            from flocks.provider.model_catalog import set_new_model_default

            for model_id in models:
                set_new_model_default(provider_id, config_dict, model_id)
            if request.provider_name:
                config_dict["name"] = request.provider_name
            if tls_updates is not None:
                config_dict["options"] = _merge_tls_options(config_dict.get("options") or {}, tls_updates)
            ConfigWriter.add_provider(provider_id, config_dict)

        # Config.get() caches resolved secret values. Invalidate it after
        # persisting credentials so a later session cannot reapply the old key.
        Config.clear_cache()

        # 3. Configure the provider runtime so is_configured() reflects the change
        await _ensure_provider_initialized()
        provider = Provider.get(provider_id)
        if provider:
            # Preserve the existing base_url from flocks.json when not explicitly provided,
            # so we don't accidentally overwrite it with None in the runtime config.
            effective_base_url = request.base_url
            if effective_base_url is None:
                raw = ConfigWriter.get_provider_raw(provider_id)
                if raw:
                    effective_base_url = raw.get("options", {}).get("baseURL")

            custom_settings = _get_provider_custom_settings(provider)
            if tls_updates is not None:
                custom_settings = _merge_tls_options(custom_settings, tls_updates)
            provider.configure(ProviderConfig(
                provider_id=provider_id,
                api_key=effective_api_key,
                base_url=effective_base_url,
                custom_settings=custom_settings,
            ))
            # Reset client so it picks up new base_url/key
            if hasattr(provider, "_client"):
                provider._client = None
            # Update display name if provided
            if request.provider_name:
                provider.name = request.provider_name
            if request.skip_catalog_bootstrap:
                await Provider.apply_config(await Config.get(), provider_id=provider_id)


        log.info("provider.credentials.set", {
            "provider_id": provider_id,
            "secret_id": secret_id,
        })

        return {
            "success": True,
            "message": f"Credentials saved as '{secret_id}'",
            "secret_id": secret_id,
        }

    except HTTPException:
        raise
    except Exception as e:
        log.error("provider.credentials.set.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.delete(
    "/{provider_id}/credentials",
    response_model=Dict[str, bool],
    summary="Delete provider credentials",
    description="Delete stored credentials for a provider or API service."
)
@serialized_config_mutation
async def delete_provider_credentials(
    provider_id: str,
    _admin: object = Depends(require_admin),
):
    """Delete a provider: remove from flocks.json and .secret.json."""
    from flocks.security import get_secret_manager

    try:
        secrets = get_secret_manager()

        # 1. Clear any default models that reference this provider
        affected_defaults = ConfigWriter.clear_default_models_for_provider(provider_id)

        # 2. Remove provider entry from flocks.json
        removed_config = ConfigWriter.remove_provider(provider_id)

        # 3. Remove API key from .secret.json (try both naming conventions)
        deleted_secret = secrets.delete(f"{provider_id}_llm_key")
        deleted_secret = secrets.delete(f"{provider_id}_api_key") or deleted_secret
        # Also clean up legacy base_url entries
        secrets.delete(f"{provider_id}_base_url")

        if not removed_config and not deleted_secret:
            raise HTTPException(status_code=404, detail="No credentials found for this provider")

        # 4. Clear provider runtime config
        await _ensure_provider_initialized()
        provider = Provider.get(provider_id)
        if provider:
            provider._config = None
            if hasattr(provider, "_client"):
                provider._client = None

        # 5. Remove from Provider registry if it's a custom provider
        if provider_id.startswith("custom-"):
            Provider._providers.pop(provider_id, None)

        log.info("provider.credentials.deleted", {"provider_id": provider_id})
        return {"success": True, "cleared_defaults": bool(affected_defaults)}


    except HTTPException:
        raise
    except Exception as e:
        log.error("provider.credentials.delete.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


# =============================================================================
# API Service Credentials  (_api_key convention)
# =============================================================================

@router.get(
    "/{provider_id}/service-credentials",
    response_model=ProviderCredentialResponse,
    summary="Get API service credentials (masked)",
    description="Get masked credential information for an API service (tool integrations)."
)
async def get_service_credentials(
    provider_id: str,
    _admin: object = Depends(require_admin),
):
    """Get credential info for an API service (_api_key convention).

    Reads the secret_id from flocks.json api_services.{id}.secret first,
    then falls back to the conventional {provider_id}_api_key default.
    """
    from flocks.security import get_secret_manager

    try:
        secrets = get_secret_manager()
        raw_service = ConfigWriter.get_api_service_raw(provider_id)

        metadata = _load_api_service_metadata_data(provider_id) or {}
        schema = _build_api_service_credential_schema(provider_id, metadata)
        field_values: Dict[str, Optional[str]] = {}
        secret_ids: Dict[str, str] = {}

        if raw_service:
            for field in schema:
                if field.storage != "config" or field.key == "group" or field.config_key == "group":
                    continue
                raw_value = raw_service.get(field.config_key)
                if raw_value is None and field.key == "base_url":
                    raw_value = raw_service.get("baseUrl")
                if isinstance(raw_value, str):
                    field_values[field.key] = raw_value

            legacy_base_url = raw_service.get("base_url") or raw_service.get("baseUrl")
            if isinstance(legacy_base_url, str) and legacy_base_url and "base_url" not in field_values:
                field_values["base_url"] = legacy_base_url
            legacy_username = raw_service.get("username")
            if isinstance(legacy_username, str) and legacy_username and "username" not in field_values:
                field_values["username"] = legacy_username

        for field_name in _get_api_service_secret_field_names(provider_id, metadata):
            if field_name == "group":
                continue
            for candidate in _get_api_service_secret_candidates(provider_id, raw_service, field_name=field_name):
                value = secrets.get(candidate)
                if value:
                    field_values[field_name] = value
                    secret_ids[field_name] = candidate
                    break

        auth = metadata.get("authentication") or metadata.get("auth")
        expects_secondary_secret = (
            isinstance(auth, dict)
            and bool(auth.get("secret_secret"))
            and _should_persist_secondary_secret(metadata)
        )
        if expects_secondary_secret and not field_values.get("secret"):
            combined = field_values.get("api_key")
            if isinstance(combined, str):
                split_result = _split_compound_service_credentials(combined)
                if split_result:
                    split_api_key, split_secret = split_result
                    field_values["api_key"] = split_api_key
                    field_values["secret"] = split_secret

        sensitive_field_names = {
            field.key
            for field in schema
            if field.sensitive or field.storage == "secret"
        }
        sensitive_field_names.update(secret_ids)
        safe_field_values = {
            field_name: (
                SecretManager.mask(value)
                if value and field_name in sensitive_field_names
                else value
            )
            for field_name, value in field_values.items()
        }

        return ProviderCredentialResponse(
            secret_id=secret_ids.get("api_key"),
            api_key=None,
            api_key_masked=SecretManager.mask(field_values["api_key"]) if field_values.get("api_key") else None,
            secret=None,
            secret_masked=SecretManager.mask(field_values["secret"]) if field_values.get("secret") else None,
            base_url=field_values.get("base_url"),
            username=field_values.get("username"),
            fields=safe_field_values or None,
            secret_ids=secret_ids or None,
            has_credential=bool(
                any(field_values.get(field_name) for field_name in sensitive_field_names)
            ),
        )
    except Exception as e:
        log.error("service.credentials.get.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


def _load_api_service_primary_key(provider_id: str) -> tuple[Optional[str], Optional[str]]:
    """Load the primary API key for an API service without logging its value."""
    from flocks.security import get_secret_manager

    secrets = get_secret_manager()
    raw_service = ConfigWriter.get_api_service_raw(provider_id)
    metadata = _load_api_service_metadata_data(provider_id) or {}

    for candidate in _get_api_service_secret_candidates(
        provider_id,
        raw_service,
        field_name="api_key",
    ):
        value = secrets.get(candidate)
        if not value:
            continue

        auth = metadata.get("authentication") or metadata.get("auth")
        expects_secondary_secret = (
            isinstance(auth, dict)
            and bool(auth.get("secret_secret"))
            and _should_persist_secondary_secret(metadata)
        )
        if expects_secondary_secret:
            split_result = _split_compound_service_credentials(value)
            if split_result:
                value = split_result[0]
        return candidate, value

    return None, None


@router.post(
    "/{provider_id}/service-credentials/reveal",
    response_model=ProviderCredentialResponse,
    summary="Reveal API service credentials",
    description="Reveal the primary API key for an API service to an administrator.",
)
async def reveal_service_credentials(
    provider_id: str,
    request: Request,
    response: Response,
    admin: AuthUser = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"

    try:
        secret_id, api_key = _load_api_service_primary_key(provider_id)
        credentials = ProviderCredentialResponse(
            secret_id=secret_id,
            api_key=api_key,
            api_key_masked=SecretManager.mask(api_key) if api_key else None,
            has_credential=bool(api_key),
        )
        try:
            await emit_audit_event(
                "provider.service_credentials_reveal",
                {
                    "action": "service_credentials_reveal",
                    "actor_id": admin.id,
                    "actor_name": admin.username,
                    "user_id": admin.id,
                    "username": admin.username,
                    "provider_id": provider_id,
                    "secret_id": secret_id,
                    "ip": get_request_ip(request),
                    "user_agent": get_request_user_agent(request),
                },
            )
        except Exception as audit_error:
            log.warn(
                "service.credentials.reveal.audit_failed",
                {"provider_id": provider_id, "error": str(audit_error)},
            )
        return credentials
    except Exception as e:
        log.error("service.credentials.reveal.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/{provider_id}/service-credentials",
    response_model=Dict[str, Any],
    summary="Set API service credentials",
    description="Set authentication credentials for an API service."
)
@serialized_config_mutation
async def set_service_credentials(
    provider_id: str,
    request: ProviderCredentialRequest,
    _admin: object = Depends(require_admin),
):
    """Set credentials for an API service (_api_key convention).

    Saves to .secret.json AND writes the secret reference into flocks.json
    api_services.{id}.secret so the config file is the authoritative source.
    """
    from flocks.security import get_secret_manager

    try:
        field_updates: Dict[str, Optional[str]] = {}
        if isinstance(request.fields, dict):
            field_updates.update(request.fields)
        if request.api_key is not None:
            field_updates["api_key"] = request.api_key
        if request.secret is not None:
            field_updates["secret"] = request.secret
        if request.base_url is not None:
            field_updates["base_url"] = request.base_url
        if request.username is not None:
            field_updates["username"] = request.username

        if not field_updates:
            raise HTTPException(status_code=400, detail="At least one credential field is required")
        _validated_base_url(field_updates.get("base_url"))

        secrets = get_secret_manager()
        existing = ConfigWriter.get_api_service_raw(provider_id) or {}
        metadata = _load_api_service_metadata_data(provider_id) or {}
        schema_by_key = {
            field.key: field
            for field in _build_api_service_credential_schema(provider_id, metadata)
        }
        if "base_url" in field_updates and "base_url" not in schema_by_key:
            schema_by_key["base_url"] = APIServiceCredentialField(
                key="base_url",
                label="Base URL",
                storage="config",
                sensitive=False,
                input_type="url",
                config_key="base_url",
            )
        if "username" in field_updates and "username" not in schema_by_key:
            schema_by_key["username"] = APIServiceCredentialField(
                key="username",
                label="Username",
                storage="config",
                sensitive=False,
                input_type="text",
                config_key="username",
            )
        unknown_fields = sorted(key for key in field_updates if key not in schema_by_key)
        if unknown_fields:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported credential fields: {', '.join(unknown_fields)}",
            )

        auth = metadata.get("authentication") or metadata.get("auth")
        expects_secondary_secret = (
            isinstance(auth, dict)
            and bool(auth.get("secret_secret"))
            and _should_persist_secondary_secret(metadata)
        )
        if expects_secondary_secret and "api_key" in field_updates and not field_updates.get("secret"):
            combined = field_updates.get("api_key")
            if isinstance(combined, str):
                split_result = _split_compound_service_credentials(combined)
                if split_result:
                    split_api_key, split_secret = split_result
                    field_updates["api_key"] = split_api_key
                    field_updates["secret"] = split_secret

        previous_secret_ref = existing.get("apiKey")
        if (
            "api_key" in field_updates
            and "secret" in field_updates
            and isinstance(previous_secret_ref, str)
            and previous_secret_ref.startswith("{secret:")
            and previous_secret_ref.endswith("}")
        ):
            previous_secret_id = previous_secret_ref[len("{secret:"):-1]
            current_api_key_field = schema_by_key.get("api_key")
            current_secret_field = schema_by_key.get("secret")
            current_secret_ids = {
                request.secret_id or (current_api_key_field.secret_id if current_api_key_field else None),
                current_secret_field.secret_id if current_secret_field else None,
            }
            if previous_secret_id not in current_secret_ids:
                previous_value = secrets.get(previous_secret_id)
                if isinstance(previous_value, str) and "|" in previous_value:
                    secrets.delete(previous_secret_id)

        touched_secret_ids: Dict[str, str] = {}
        for field_name, raw_value in field_updates.items():
            field = schema_by_key[field_name]
            if field.storage == "secret":
                cleaned_value = raw_value.strip() if isinstance(raw_value, str) else None
                if not cleaned_value:
                    raise HTTPException(status_code=400, detail=f"{field.label} cannot be empty")

                secret_id = request.secret_id if field_name == "api_key" and request.secret_id else field.secret_id
                assert secret_id is not None
                secrets.set(secret_id, cleaned_value)
                touched_secret_ids[field_name] = secret_id
                existing[field.config_key] = f"{{secret:{secret_id}}}"

                legacy_secret_id = f"{provider_id}_{field_name}"
                if secret_id != legacy_secret_id:
                    secrets.delete(legacy_secret_id)
            else:
                cleaned_value = raw_value.strip() if isinstance(raw_value, str) else ""
                if cleaned_value:
                    existing[field.config_key] = cleaned_value
                else:
                    existing.pop(field.config_key, None)
                    if field.key == "base_url":
                        existing.pop("baseUrl", None)
        ConfigWriter.set_api_service(provider_id, existing)
        _clear_api_service_summary_metadata_cache(provider_id)

        log.info(
            "service.credentials.set",
            {
                "provider_id": provider_id,
                "secret_id": touched_secret_ids.get("api_key"),
                "secret_fields": sorted(touched_secret_ids.keys()),
            },
        )
        return {
            "success": True,
            "message": (
                f"Credentials saved as '{touched_secret_ids.get('api_key')}'"
                if touched_secret_ids.get("api_key")
                else "Credentials saved"
            ),
            "secret_id": touched_secret_ids.get("api_key"),
        }
    except HTTPException:
        raise
    except Exception as e:
        log.error("service.credentials.set.error", {"provider_id": provider_id, "error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/{provider_id}/service-credentials/configure",
    response_model=Dict[str, Any],
    summary="Validate and save API service credentials",
    description="Validate credentials in an isolated request context and persist them only on success.",
)
@serialized_config_mutation
async def configure_service_credentials(
    provider_id: str,
    request: ProviderCredentialRequest,
    _admin: object = Depends(require_admin),
):
    """Test a service key without exposing it to other requests before saving."""
    if provider_id not in {"threatbook-cn", "threatbook-io"}:
        raise HTTPException(
            status_code=400,
            detail="This configure flow is only available for ThreatBook API services",
        )
    api_key = (request.api_key or "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="API key required")

    raw_service = ConfigWriter.get_api_service_raw(provider_id) or {}
    secret_ids = _get_api_service_secret_candidates(
        provider_id,
        raw_service,
        field_name="api_key",
    )
    if request.secret_id:
        secret_ids.insert(0, request.secret_id)
    secret_ids = list(dict.fromkeys(secret_ids))
    primary_secret_id = secret_ids[0]
    config_override = {
        **raw_service,
        "apiKey": f"{{secret:{primary_secret_id}}}",
        "enabled": True,
    }

    from flocks.tool.credential_context import activate_credential_overrides

    async with activate_credential_overrides(
        secret_values={secret_id: api_key for secret_id in secret_ids},
        service_id=provider_id,
        config_values=config_override,
    ):
        validation = await _test_provider_credentials_impl(
            provider_id,
            api_key_override=api_key,
        )

    if not validation.get("success"):
        return validation

    await set_service_credentials(provider_id, request)
    return validation


class TestCredentialRequest(BaseModel):
    """Optional request body for test-credentials"""
    model_id: Optional[str] = Field(None, description="Model to test with (uses first available if omitted)")


async def _prepare_isolated_provider(provider: BaseProvider) -> BaseProvider:
    """Load persisted settings and first-run models without publishing a key."""
    from flocks.config.config import ProviderConfig as ProviderSettings
    from flocks.provider.model_catalog import get_provider_model_definitions

    provider = copy.copy(provider)
    provider._config = copy.deepcopy(provider._config)
    provider._config_models = copy.deepcopy(provider._config_models)
    if hasattr(provider, "_client"):
        provider._client = None

    config = await Config.get()
    settings = (getattr(config, "provider", None) or {}).get(provider.id)
    if settings is not None:
        provider._config_models = []
        Provider.apply_provider_config(provider, settings)

    if getattr(provider, "_model_sync_manual", False):
        return provider

    # Backfill even a nonempty list: an upgrade can introduce the onboarding
    # default before the background catalog sync has reached this provider.
    # Saved definitions and runtime-only custom models keep their precedence.
    existing_ids = {model.id for model in provider.get_models()}
    if existing_ids and provider.id not in _THREATBOOK_LLM_PROVIDER_IDS:
        return provider
    missing_models = {
        model.id: {"name": model.name}
        for model in get_provider_model_definitions(provider.id)
        if model.id not in existing_ids
    }
    if missing_models:
        existing_models = provider._config_models
        Provider.apply_provider_config(provider, ProviderSettings(models=missing_models))
        provider._config_models = [*existing_models, *provider._config_models]
    return provider


def _credential_test_error_code(error: Exception) -> str:
    """Classify upstream failures without treating every exception as a bad key."""
    import httpx
    from openai import APIConnectionError, APITimeoutError

    if is_unsendable_header_error(error):
        return "authentication_failed"
    if isinstance(error, (APITimeoutError, httpx.TimeoutException, TimeoutError)):
        return "connection_timeout"
    tls_code = classify_tls_error(error)
    if tls_code:
        return tls_code
    if isinstance(error, (APIConnectionError, httpx.TransportError)):
        return "connection_error"
    status_code = getattr(error, "status_code", None)
    if status_code == 401:
        return "authentication_failed"
    if status_code == 403:
        return "permission_denied"
    if status_code == 429:
        return "rate_limited"
    if isinstance(status_code, int) and status_code >= 500:
        return "upstream_error"
    return "provider_test_failed"


@router.post(
    "/{provider_id}/test-credentials",
    response_model=Dict[str, Any],
    summary="Test provider credentials",
    description="Test if the stored credentials are valid by making a real chat API call."
)
async def test_provider_credentials(
    provider_id: str,
    body: Optional[TestCredentialRequest] = None,
    user: AuthUser = Depends(require_user),
):
    # Members may check that a configured model answers: the call runs with
    # the stored credentials on the server and returns only its outcome.
    # API services (tool credentials) stay with administrators. Direct calls
    # from server code (onboarding, the API service refresh) pass no user.
    if isinstance(user, AuthUser) and user.role != "admin" and not await _is_llm_provider(provider_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员可执行该操作")
    return await _test_provider_credentials_impl(provider_id, body)


async def _is_llm_provider(provider_id: str) -> bool:
    """Whether test-credentials would test ``provider_id`` as an LLM provider (not an API service)."""
    await _ensure_provider_initialized()
    await _load_dynamic_providers()
    return Provider.get(provider_id) is not None


def _without_credential(text: str, api_key: Optional[str]) -> str:
    """Hide the key in error text: some gateways echo it back in auth errors, and members see these.

    Keys of one to three characters are placeholders for gateways without auth
    ("x", "-"); replacing them would garble the message without hiding a secret.
    """
    if api_key and len(api_key) >= 4:
        return text.replace(api_key, "***")
    return text


def _credential_test_error_text(error: Exception, api_key: Optional[str]) -> str:
    if is_unsendable_header_error(error):
        return UNSENDABLE_HEADER_MESSAGE
    hint = tls_error_hint(error)
    if hint:
        # The SDK says only "Connection error."; name the TLS cause and what to change.
        return _without_credential(f"{hint}（{_tls_root_text(error)}）", api_key)
    return _without_credential(str(error), api_key)


def _tls_root_text(error: BaseException) -> str:
    """The innermost message of *error*'s cause chain, e.g. the OpenSSL reason."""
    seen = set()
    current: Optional[BaseException] = error
    text = str(error)
    while current is not None and id(current) not in seen and len(seen) < 16:
        seen.add(id(current))
        if str(current):
            text = str(current)
        current = current.__cause__ or current.__context__
    return text[:300]


async def _test_provider_credentials_impl(
    provider_id: str,
    body: Optional[TestCredentialRequest] = None,
    *,
    api_key_override: Optional[str] = None,
    isolated_provider: bool = False,
    base_url_override: Optional[str] = None,
):
    """Test credentials for a provider or API service by making a real API call"""
    from flocks.security import get_secret_manager

    api_key = api_key_override
    try:
        start = time.time()
        
        # test-credentials handles both LLM providers and API services.
        # Try _llm_key first (LLM provider), then all secret fields defined
        # in the credential schema (api_key, password, token, etc.).
        api_key = api_key_override
        if not api_key:
            secrets = get_secret_manager()
            secret_id = f"{provider_id}_llm_key"
            api_key = secrets.get(secret_id)
            if not api_key:
                raw_service = ConfigWriter.get_api_service_raw(provider_id) or {}
                secret_id = None
                metadata = _load_api_service_metadata_data(provider_id) or {}
                secret_field_names = _get_api_service_secret_field_names(provider_id, metadata)
                if not secret_field_names:
                    secret_field_names = ["api_key"]
                for field_name in secret_field_names:
                    for candidate in _get_api_service_secret_candidates(
                        provider_id, raw_service, field_name=field_name
                    ):
                        api_key = secrets.get(candidate)
                        if api_key:
                            secret_id = candidate
                            break
                    if api_key:
                        break
            if not api_key:
                api_key = _get_inline_provider_api_key(provider_id)

        if not api_key:
            response = {
                "success": False,
                "message": "No credentials configured for this service",
                "error": "No credentials",
            }
            await _save_api_service_status_if_configured(provider_id, response)
            return response

        await _ensure_provider_initialized()
        # Re-run dynamic provider loading in case this provider was created after
        # the server started (e.g. user just added azure-openai via the UI).
        # _load_dynamic_providers skips already-registered providers, so it is safe
        # to call multiple times.
        await _load_dynamic_providers()
        # Temporary onboarding probes use a shallow provider clone so candidate
        # credentials never enter the process-wide Provider registry.
        if not isolated_provider:
            config = await Config.get()
            await Provider.apply_config(config, provider_id=provider_id)
        provider = Provider.get(provider_id)

        if provider:
            from flocks.provider.provider import ProviderConfig, ChatMessage as ProviderChatMessage

            if isolated_provider:
                try:
                    probe_models = Provider.list_models(provider_id)
                    if provider_id in _THREATBOOK_LLM_PROVIDER_IDS or not probe_models:
                        provider = await _prepare_isolated_provider(provider)
                        probe_models = provider.get_models()
                    else:
                        # Preserve loaded third-party settings and model
                        # membership without adding a config reload dependency.
                        provider = copy.copy(provider)
                        provider._config = copy.deepcopy(provider._config)
                except Exception as exc:
                    log.warning("provider.validation.prepare_failed", {
                        "provider_id": provider_id,
                        "error_type": type(exc).__name__,
                    })
                    return {
                        "success": False,
                        "message": "模型配置加载失败，请检查模型配置后重试。",
                        "error": "Model configuration failed",
                        "code": "model_configuration_error",
                    }

                # OpenAI-compatible / custom-* providers ship no curated model
                # list, so probe_models can be empty even when the upstream is
                # healthy. When onboarding explicitly asks to test a model id,
                # synthesize a minimal ModelInfo so the real chat call validates
                # that model against the upstream instead of failing early with
                # "no models available" (which never actually hit the endpoint).
                if (
                    not probe_models
                    and provider_id not in _THREATBOOK_LLM_PROVIDER_IDS
                    and body is not None
                    and (body.model_id or "").strip()
                ):
                    probe_model_id = (body.model_id or "").strip()
                    probe_models = [
                        ProviderModelInfo(
                            id=probe_model_id,
                            name=probe_model_id,
                            provider_id=provider_id,
                            pricing=None,
                        )
                    ]

            # Always reconfigure with the freshest key from secret manager
            # to avoid stale keys from cached config or prior apply_config.
            effective_base_url = None
            provider_config = getattr(provider, "_config", None)
            config_base_url = getattr(provider_config, "base_url", None)
            if isinstance(config_base_url, str) and config_base_url:
                effective_base_url = config_base_url
            else:
                base_url_attr = getattr(provider, "_base_url", None)
                if isinstance(base_url_attr, str) and base_url_attr:
                    effective_base_url = base_url_attr
            custom_settings = _get_provider_custom_settings(provider)
            provider.configure(ProviderConfig(
                provider_id=provider_id,
                api_key=api_key,
                base_url=base_url_override or effective_base_url,
                custom_settings=custom_settings,
            ))
            if hasattr(provider, '_client'):
                provider._client = None

            models = (
                probe_models
                if isolated_provider else Provider.list_models(provider_id)
            )

            if not models:
                response = {
                    "success": False,
                    "message": "该 Provider 没有可用的模型进行测试",
                    "error": "No models available",
                    "code": "no_models_available",
                    "latency_ms": int((time.time() - start) * 1000),
                }
                await _save_api_service_status_if_configured(provider_id, response)
                return response

            # Pick model: prefer user-specified, else first available
            requested_model_id = body.model_id if body else None
            test_model_id = requested_model_id or models[0].id

            # Validate model belongs to this provider. Azure OpenAI is the
            # exception: users may test a deployment name before saving it.
            valid_ids = {m.id for m in models}
            is_unsaved_azure_deployment = (
                requested_model_id
                and provider_id in {"azure-openai", "azure"}
                and test_model_id not in valid_ids
            )
            if test_model_id not in valid_ids and not is_unsaved_azure_deployment:
                response = {
                    "success": False,
                    "message": f"模型 '{test_model_id}' 不属于该 Provider",
                    "error": "Invalid model",
                    "code": "invalid_model",
                }
                await _save_api_service_status_if_configured(provider_id, response)
                return response

            test_question = "What is the capital of France? Answer in one word only."
            try:
                test_messages = [ProviderChatMessage(role="user", content=test_question)]
                response = await provider.chat(
                    test_model_id,
                    test_messages,
                    max_tokens=20,
                )
                answer = ""
                if response and hasattr(response, "content"):
                    answer = response.content or ""
                elif response and hasattr(response, "message"):
                    msg = response.message
                    if hasattr(msg, "content"):
                        answer = msg.content or ""

                latency = int((time.time() - start) * 1000)
                response = {
                    "success": True,
                    "message": "连接成功",
                    "latency_ms": latency,
                    "model_id": test_model_id,
                    "question": test_question,
                    "answer": answer.strip(),
                    "model_count": len(models),
                }
                await _save_api_service_status_if_configured(provider_id, response)
                return response
            except Exception as chat_err:
                latency = int((time.time() - start) * 1000)
                error_msg = _credential_test_error_text(chat_err, api_key)
                response = {
                    "success": False,
                    "message": f"API 调用失败: {error_msg}",
                    "error": error_msg,
                    "code": _credential_test_error_code(chat_err),
                    "latency_ms": latency,
                    "model_id": test_model_id,
                    "question": test_question,
                }
                await _save_api_service_status_if_configured(provider_id, response)
                return response
        else:
            # This is an API service (not a registered provider)
            # Try to test connectivity by calling a simple tool
            from flocks.tool.registry import ToolRegistry, ToolCategory, ToolContext, ToolInfo
            from flocks.server.routes.tool import _get_tool_source
            from flocks.tool.credential_context import activate_credential_probe

            await ToolRegistry.init_async()

            # Connectivity probes run outside any session. An audit hook
            # refuses to record (and therefore denies) a real tool execution
            # that has no call id, so give each probe its own id explicitly.
            def _probe_ctx(tool_name: str) -> ToolContext:
                return _build_api_service_probe_context(provider_id, tool_name)

            async def _run_probe(tool_name: str, params: dict) -> Any:
                # A probe is one bounded network round-trip; never let it hang
                # a request (onboarding validate) on a stuck gate or endpoint.
                # The probe may invoke a still-disabled tool without enabling it.
                async with activate_credential_probe():
                    return await asyncio.wait_for(
                        ToolRegistry.execute(tool_name=tool_name, ctx=_probe_ctx(tool_name), **params),
                        timeout=API_SERVICE_PROBE_TIMEOUT_S,
                    )

            # If the plugin ships a `_test.yaml` with a `connectivity` block,
            # honour the declared (tool, params) probe. Tool failures (e.g.
            # wrong apikey) are surfaced as-is — that's the answer the test
            # is looking for. Exceptions (broken manifest, missing tool, …)
            # log a warning and fall through to the heuristic below so a
            # malformed `_test.yaml` cannot take down connectivity testing.
            from flocks.tool.probe_loader import get_connectivity_spec
            spec = get_connectivity_spec(provider_id)
            if spec is not None:
                log.info("test_credentials.using_declared_probe", {
                    "service": provider_id, "tool": spec.tool, "params": spec.params,
                })
                try:
                    probe = await _run_probe(spec.tool, spec.params)
                    latency = int((time.time() - start) * 1000)
                    response = {
                        "success": probe.success,
                        "message": (
                            f"✅ 连通性测试成功（使用工具 {spec.tool}）"
                            if probe.success
                            else f"❌ 连通性测试失败（使用工具 {spec.tool}）：{probe.error or 'Unknown'}"
                        ),
                        "latency_ms": latency,
                        "tool_tested": spec.tool,
                        "params_used": spec.params,
                        "probe_source": "manifest",
                    }
                    await _save_api_service_status_if_configured(provider_id, response)
                    return response
                except Exception as exc:
                    log.warning("test_credentials.declared_probe_exception", {
                        "service": provider_id, "tool": spec.tool, "error": str(exc),
                    })
                    # fall through to heuristic


            # Find tools from this service using the shared source detection
            all_tools = ToolRegistry.list_tools()
            service_tools = []
            
            log.debug("test_credentials.scanning_tools", {
                "service": provider_id,
                "total_tools": len(all_tools),
                "dynamic_modules": list(ToolRegistry.get_dynamic_tools_by_module().keys()),
            })
            
            for tool_info in all_tools:
                source, source_name = _get_tool_source(tool_info)
                if source in ("api", "device") and source_name == provider_id:
                    service_tools.append(tool_info)
            
            log.info("test_credentials.service_tools", {
                "service": provider_id,
                "found_tools": [t.name for t in service_tools],
            })
            
            if not service_tools:
                latency = int((time.time() - start) * 1000)
                log.warning("test_credentials.no_tools", {
                    "service": provider_id,
                    "dynamic_modules": list(ToolRegistry.get_dynamic_tools_by_module().keys()),
                    "total_tools": len(all_tools),
                })
                return {
                    "success": False,
                    "message": "无法验证凭据：未找到可用于测试连通性的工具。请检查工具是否已正确加载。",
                    "error": "No enabled tools found for testing connectivity",
                    "latency_ms": latency
                }
            
            # Prefer simpler tools for connectivity testing.
            # Rank tools by required-parameter count (fewer = simpler);
            # prefer lightweight query/scan tools and avoid file/upload handlers.
            #
            # NOTE: For services that expose a dedicated login/auth probe, we
            # want it tried *first* —
            # it is parameter-free and exercises the credential pipeline end
            # to end without invoking business APIs that may need extra
            # required fields beyond the JSON schema (e.g. assets.refresh
            # which the handler validates needs `resource`/`os_type`).
            # Match either the bare keyword (e.g. "login") or the conventional
            # `<provider>_<keyword>` suffix (e.g. "service_login"). A loose
            # substring match would over-trigger on business tools whose names
            # merely contain the word — for example tdp_login_api_list and
            # tdp_login_weakpwd_list are query endpoints, not probes.
            login_probe_keywords = ("login", "whoami", "ping", "health")

            def _is_login_probe(t: ToolInfo) -> bool:
                if t.requires_confirmation:
                    return False
                if any(p.required for p in t.parameters):
                    return False
                name_lower = t.name.lower()
                if name_lower in login_probe_keywords:
                    return True
                return any(
                    name_lower.endswith(f"_{kw}") for kw in login_probe_keywords
                )

            def _is_action_dispatch_login_probe(t: ToolInfo) -> bool:
                """Action-dispatch login tool (e.g. ``onesig_login``,
                ``onesec_login``, ``onesig_v2_5_older_login``).

                These tools require an ``action`` enum parameter, so they don't
                qualify as parameter-free probes; but their handler ships a
                special ``action="test"`` branch that runs a single read-only
                call (``get_account`` / ``common_threat_type_list`` / ...) —
                which is the *cheapest* way to verify credentials without
                triggering any business write or repeated logins. We pick
                them as the connectivity probe of choice for such services.
                """
                if t.requires_confirmation:
                    return False
                name_lower = t.name.lower()
                if not (name_lower == "login" or name_lower.endswith("_login")):
                    return False
                for param in t.parameters:
                    if param.name == "action" and param.enum:
                        return True
                return False

            def _tool_sort_key(t: ToolInfo) -> tuple[int, int, str]:
                required_count = sum(1 for p in t.parameters if p.required)
                name_lower = t.name.lower()
                # Highest priority: dedicated login/health probes. These are the
                # safest connectivity test because they have no required params
                # and only exercise the auth/sign-in flow.
                #
                # We treat action-dispatch login tools (``<service>_login``
                # with required ``action`` enum) as equally safe: the handler
                # special-cases ``action="test"`` to a single read-only call,
                # so we'll force that value below and avoid enumerating other
                # actions (which would each trigger a fresh login attempt).
                if _is_login_probe(t) or _is_action_dispatch_login_probe(t):
                    priority = -1
                # OneSEC grouped tools all look equally generic to the default
                # heuristic, but the threat probe maps to a safer read-only
                # version query than the legacy DNS probe.
                elif provider_id == "onesec_api" and name_lower == "onesec_threat":
                    priority = 0
                # Prefer query/scan style tools first, and push upload/file tools last.
                elif "ip" in name_lower:
                    priority = 0
                elif "url" in name_lower or "scan" in name_lower or "query" in name_lower:
                    priority = 1
                elif "domain" in name_lower:
                    priority = 2
                elif "upload" in name_lower or "file" in name_lower:
                    priority = 9
                else:
                    priority = 3
                return (priority, required_count, name_lower)
            
            service_tools.sort(key=_tool_sort_key)

            def _string_candidates(param_name: str) -> list[str]:
                param_name_lower = param_name.lower()
                if "ip" in param_name_lower or param_name_lower == "resource":
                    return ["8.8.8.8"]
                if "domain" in param_name_lower:
                    return ["example.com"]
                if "hash" in param_name_lower or "sha256" in param_name_lower:
                    return ["657483b5bf67ef0cc2e2d21c68394d1f7fd35f9c0b6998f7b944dc4e5aa881f8"]
                if "md5" in param_name_lower:
                    return ["d41d8cd98f00b204e9800998ecf8427e"]
                if "sha1" in param_name_lower:
                    return ["da39a3ee5e6b4b0d3255bfef95601890afd80709"]
                if "email" in param_name_lower:
                    return ["test@example.com"]
                if "url" in param_name_lower:
                    return ["https://example.com"]
                return ["test"]

            def _enum_sort_key(value: object) -> tuple[int, int, str]:
                text = str(value).lower()
                if any(
                    keyword in text
                    for keyword in (
                        "delete", "replace", "add", "upload", "create", "update",
                        "set", "edit", "remove", "block", "unblock", "isolate",
                        "quarantine", "scan", "restore", "disable", "virus", "stop",
                    )
                ):
                    priority = 9
                elif any(
                    keyword in text
                    for keyword in (
                        # Specialized/premium endpoints that may require extra permissions;
                        # test these after basic query/lookup actions.
                        "vuln", "cve", "threat", "alert", "risk",
                    )
                ):
                    priority = 6
                elif any(
                    keyword in text
                    for keyword in (
                        "public_ip_list", "all_", "recent", "status", "info",
                        "list", "query", "search", "get",
                    )
                ):
                    priority = 0
                else:
                    priority = 3
                return (priority, len(text), text)

            def _param_candidates(param) -> list[object]:
                values: list[object] = []
                if param.default is not None:
                    values.append(param.default)
                if param.enum:
                    values.extend(sorted(param.enum, key=_enum_sort_key))

                param_type = param.type.value if hasattr(param.type, "value") else str(param.type)
                if param_type == "string":
                    values.extend(_string_candidates(param.name))
                elif param_type in ["number", "integer"]:
                    values.append(1)
                elif param_type == "boolean":
                    values.append(True)
                elif param_type == "array":
                    item_values = _string_candidates(param.name)
                    values.append(item_values[:1] or ["test"])
                elif param_type == "object":
                    values.append({})

                deduped: list[object] = []
                seen: set[str] = set()
                for value in values:
                    key = repr(value)
                    if key in seen:
                        continue
                    seen.add(key)
                    deduped.append(value)
                return deduped[:4]

            def _build_param_sets(tool_info) -> list[dict[str, object]]:
                # Pre-seed base params with non-required string fields that have
                # meaningful test values (e.g. resource="8.8.8.8"). This ensures
                # action-dispatch tools (like ngtip_query) are tested with the
                # supporting params their sub-actions actually need, so actions
                # like query_ip/query_dns are exercised instead of falling through
                # to specialized endpoints (vuln) that need fewer params.
                base: dict[str, object] = {}
                for param in tool_info.parameters:
                    if param.required or param.enum:
                        continue
                    type_str = param.type.value if hasattr(param.type, "value") else str(param.type)
                    if type_str == "string":
                        candidates = _string_candidates(param.name)
                        if candidates and candidates[0] != "test":
                            base[param.name] = candidates[0]

                param_sets: list[dict[str, object]] = [dict(base)]
                for param in tool_info.parameters:
                    if not param.required:
                        continue
                    candidates = _param_candidates(param) or ["test"]
                    next_sets: list[dict[str, object]] = []
                    for existing in param_sets:
                        for candidate in candidates:
                            updated = dict(existing)
                            updated[param.name] = candidate
                            next_sets.append(updated)
                            if len(next_sets) >= 6:
                                break
                        if len(next_sets) >= 6:
                            break
                    param_sets = next_sets or param_sets
                return param_sets or [{}]

            # ----------------------------------------------------------------
            # Connectivity test policy: probe **at most one tool, with a single
            # parameter set**.
            #
            # Rationale: services that authenticate via session cookies
            # (OneSIG / OneSec / Qingteng / ...) lock the account after a
            # small number of consecutive failed logins. Iterating through
            # multiple tools and enum-driven action variants on a wrong-cred
            # test would multiply login attempts (often N tools × M actions
            # = double-digit login attempts in a single click), tripping the
            # server-side lockout. A single probe is enough to surface the
            # auth failure to the user without burning their account.
            #
            # Tradeoff: if the chosen probe happens to fail for non-auth
            # reasons (e.g. the synthesized param value is rejected by a
            # specialized endpoint), the user sees a false negative and
            # has to re-test after fixing the config — much better than
            # discovering their service account was locked. The
            # ``_tool_sort_key`` ranking above is what makes this safe:
            # login probes (parameter-free or action-dispatch) get top
            # priority, so for credential-style services we land on the
            # cheapest possible call.
            # ----------------------------------------------------------------
            attempts: list[dict[str, object]] = []
            test_tool = service_tools[0]

            if _is_action_dispatch_login_probe(test_tool):
                # Handlers like onesig.handler.py / onesec.handler.py ship a
                # ``_dispatch_group(group, action="test", ...)`` branch that
                # routes to ``_CONNECTIVITY_TEST_ACTIONS[group]`` — a single
                # read-only API (e.g. ``get_account``). Bypass the enum
                # exploration so we don't accidentally invoke ``login``,
                # ``logout``, ``change_password``, ``get_pubkey``, etc.,
                # each of which would trigger its own login round-trip.
                test_params: dict[str, object] = {"action": "test"}
            else:
                # Fallback path for services without action-dispatch login
                # tools. Only the *first* synthesized param set is tried
                # to keep total login attempts at one.
                param_sets = _build_param_sets(test_tool)
                test_params = param_sets[0] if param_sets else {}

            try:
                log.info("testing.api.connectivity", {
                    "service": provider_id,
                    "tool": test_tool.name,
                    "params": test_params,
                    "single_attempt": True,
                })

                result = await _run_probe(test_tool.name, test_params)
                latency = int((time.time() - start) * 1000)

                if result.success:
                    response = {
                        "success": True,
                        "message": f"✅ API 连通性测试成功！使用工具 '{test_tool.name}' 进行测试。",
                        "latency_ms": latency,
                        "tool_tested": test_tool.name,
                        "attempts": [],
                    }
                    await _save_api_service_status(provider_id, response)
                    return response

                error_detail = result.error or "Unknown error"
                log.warning("testing.api.connectivity.failed", {
                    "service": provider_id,
                    "tool": test_tool.name,
                    "params": test_params,
                    "error": error_detail,
                })
                attempts.append({
                    "tool": test_tool.name,
                    "params": test_params,
                    "error": error_detail,
                })
                response = {
                    "success": False,
                    "message": (
                        f"❌ API 连通性测试失败: {error_detail}（已使用工具 "
                        f"'{test_tool.name}' 探测一次；为避免连续失败导致账号锁定，"
                        "本次不再尝试其它工具）"
                    ),
                    "error": error_detail,
                    "latency_ms": latency,
                    "tool_tested": test_tool.name,
                    "attempts": attempts,
                }
            except Exception as tool_error:
                latency = int((time.time() - start) * 1000)
                log.warning("testing.api.connectivity.failed", {
                    "service": provider_id,
                    "tool": test_tool.name,
                    "params": test_params,
                    "error": str(tool_error),
                    "exception": True,
                })
                attempts.append({
                    "tool": test_tool.name,
                    "params": test_params,
                    "error": str(tool_error),
                })
                response = {
                    "success": False,
                    "message": (
                        f"❌ API 连通性测试失败: {str(tool_error)}（已使用工具 "
                        f"'{test_tool.name}' 探测一次；为避免连续失败导致账号锁定，"
                        "本次不再尝试其它工具）"
                    ),
                    "error": str(tool_error),
                    "latency_ms": latency,
                    "tool_tested": test_tool.name,
                    "attempts": attempts,
                }

            await _save_api_service_status(provider_id, response)
            return response
    except Exception as e:
        error_msg = _credential_test_error_text(e, api_key)
        return {
            "success": False,
            "message": f"Credentials test failed: {error_msg}",
            "error": error_msg,
            "code": _credential_test_error_code(e),
        }


# ==================== API Service Status (Cached) ====================

_API_SERVICE_STATUS_KEY = "api_service_status"


async def _save_api_service_status(provider_id: str, test_response: dict) -> None:
    """Persist a single API service test result into the status cache."""
    from flocks.tool.credential_context import is_temporary_credential_override_active

    if is_temporary_credential_override_active():
        return
    try:
        await Storage.init()
        cached = await Storage.read(_API_SERVICE_STATUS_KEY) or {}
        statuses = cached.get("statuses", {})
        statuses[provider_id] = {
            "status": "connected" if test_response.get("success") else "error",
            "message": test_response.get("message", ""),
            "latency_ms": test_response.get("latency_ms"),
            "tool_tested": test_response.get("tool_tested"),
            "checked_at": int(time.time()),
        }
        await Storage.write(_API_SERVICE_STATUS_KEY, {
            "statuses": statuses,
            "checked_at": int(time.time()),
        })
    except Exception as e:
        log.warning("api_service_status.save_error", {"provider_id": provider_id, "error": str(e)})


@router.get(
    "/api-services/status",
    response_model=Dict[str, Any],
    summary="Get all API service connectivity statuses",
    description="Get cached connectivity status for all API services. Status is refreshed daily."
)
async def get_api_services_status():
    """Get cached connectivity status for all API services.

    Returns cached results if available and not expired (24 hours).
    Otherwise returns empty dict, indicating no valid cache exists.
    """
    try:
        await Storage.init()
        cached = await Storage.read(_API_SERVICE_STATUS_KEY)

        if cached:
            checked_at = cached.get("checked_at", 0)
            if time.time() - checked_at < 24 * 3600:
                return cached.get("statuses", {})

        return {}
    except Exception as e:
        log.error("api_services_status.error", {"error": str(e)})
        return {}


@router.post(
    "/api-services/refresh",
    response_model=Dict[str, Any],
    summary="Refresh API service connectivity status",
    description="Manually trigger a refresh of all API service connectivity statuses."
)
async def refresh_api_services_status(
    _admin: object = Depends(require_admin),
):
    """Refresh all API service connectivity statuses and cache them."""
    try:
        await Storage.init()

        # Discover API services from both config and tool registry
        config = await Config.get()
        api_services: Dict[str, Any] = config.api_services or {}

        # Also discover services from registered tools (covers YAML API tools)
        from flocks.tool.registry import ToolRegistry
        await ToolRegistry.init_async()
        service_ids: set = set(api_services.keys()) | ToolRegistry.get_api_service_ids()

        refreshed_at = int(time.time())
        statuses = {}

        for provider_id in service_ids:
            try:
                result = await test_provider_credentials(provider_id)
                if result.get("success"):
                    statuses[provider_id] = {
                        "status": "connected",
                        "message": result.get("message", "Connected"),
                        "latency_ms": result.get("latency_ms"),
                        "tool_tested": result.get("tool_tested"),
                        "checked_at": refreshed_at,
                    }
                else:
                    statuses[provider_id] = {
                        "status": "error",
                        "message": result.get("message", "Connection failed"),
                        "error": result.get("error"),
                        "checked_at": refreshed_at,
                    }
            except Exception as e:
                statuses[provider_id] = {
                    "status": "error",
                    "message": str(e),
                    "checked_at": refreshed_at,
                }

        await Storage.write(_API_SERVICE_STATUS_KEY, {
            "statuses": statuses,
            "checked_at": refreshed_at,
        })

        log.info("api_services_status.refreshed", {
            "services": list(statuses.keys()),
            "connected": sum(1 for s in statuses.values() if s.get("status") == "connected"),
        })

        return {"statuses": statuses, "refreshed_at": refreshed_at}

    except Exception as e:
        log.error("api_services_status.refresh_error", {"error": str(e)})
        return {"error": str(e)}
