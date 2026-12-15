"""
Onboarding routes for guided first-run configuration.

This module hardcodes the ThreatBook onboarding presets for China/global
regions and orchestrates validation + apply flows across LLM, API, and MCP.
"""

from __future__ import annotations

import asyncio
import copy
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from flocks.auth.context import AuthUser, get_current_auth_user
from flocks.config.config import Config
from flocks.provider.credential import get_api_key as get_llm_provider_api_key
from flocks.config.config_writer import ConfigWriter
from flocks.mcp import MCP, McpStatus
from flocks.provider.model_catalog import catalog_context_window, set_new_model_default
from flocks.provider.provider import Provider
from flocks.provider.types import ModelType
from flocks.security.secrets import SecretChanges, recording_secret_changes
from flocks.server.config_mutation import serialized_config_mutation
from flocks.server.routes.default_model import (
    SetDefaultModelRequest,
    set_default_model,
)
from flocks.server.routes.mcp import (
    McpCredentialRequest,
    McpTestRequest,
    _load_raw_mcp_server_config,
    _restore_threatbook_mcp_setup,
    connect_mcp_server,
    get_mcp_credentials,
    set_mcp_credentials,
    test_mcp_connection,
)
from flocks.server.auth import get_optional_user, require_admin
from flocks.server.routes.custom_provider import (
    CreateModelReq,
    FALLBACK_CONTEXT_WINDOW,
    FALLBACK_MAX_OUTPUT_TOKENS,
    _add_model_to_runtime,
)
from flocks.server.routes.provider import (
    APIServiceUpdateRequest,
    ProviderCredentialRequest,
    TestCredentialRequest,
    _get_api_service_secret_candidates,
    _get_inline_provider_api_key,
    _load_api_service_metadata_data,
    _test_provider_credentials_impl,
    _validated_base_url,
    get_service_credentials,
    set_provider_credentials,
    set_service_credentials,
    test_provider_credentials,
    update_api_service,
)
from flocks.server.threatbook_regions import (
    THREATBOOK_REGION_PRESETS,
    ThreatBookRegion,
    build_threatbook_mcp_url,
    infer_threatbook_mcp_region,
)
from flocks.tool.tool_loader import save_mcp_config
from flocks.storage.storage import Storage
from flocks.utils.log import Log


router = APIRouter()
log = Log.create(service="routes.onboarding")

# validate() snapshots config + secrets, writes temporary credentials and
# restores the snapshot; apply() writes for real.  Running the two concurrently
# lets validate's restore clobber what apply just wrote, so both endpoints
# serialise on the global config-mutation lock (``serialized_config_mutation``).
Region = ThreatBookRegion


class ThirdPartyLLMConfig(BaseModel):
    provider_id: str = Field(..., description="Third-party provider ID")
    api_key: str = Field(..., description="Third-party provider API key")
    model_id: str = Field(..., description="Model ID to use as default")
    base_url: Optional[str] = Field(None, description="Optional base URL")
    provider_name: Optional[str] = Field(None, description="Optional display name")


class ResourceValidationResult(BaseModel):
    enabled: bool = Field(..., description="Whether this resource is part of the current flow")
    success: Optional[bool] = Field(None, description="Validation result when tested")
    code: Optional[str] = Field(None, description="Machine-friendly error code")
    message: Optional[str] = Field(None, description="User-facing validation message")
    latency_ms: Optional[int] = Field(None, description="Observed latency")
    details: Dict[str, Any] = Field(default_factory=dict, description="Extra details")


class OnboardingValidateRequest(BaseModel):
    region: Region
    use_threatbook_model: bool = Field(
        default=True,
        description="Whether the user wants ThreatBook as the default LLM",
    )
    threatbook_api_key: Optional[str] = Field(
        None,
        description="Optional ThreatBook key used for ThreatBook services",
    )
    third_party_llm: Optional[ThirdPartyLLMConfig] = Field(
        None,
        description="Optional third-party LLM config",
    )
    threatbook_services_only: bool = Field(
        default=False,
        description="Only validate/apply ThreatBook API/MCP services without revalidating default LLM",
    )
    threatbook_model_only: bool = Field(
        default=False,
        description="Only validate/apply ThreatBook LLM without configuring intelligence API/MCP services",
    )


class OnboardingValidateResponse(BaseModel):
    success: bool
    can_apply: bool
    threatbook_enabled: bool
    threatbook_key_valid: Optional[bool] = None
    threatbook_region_match: Optional[bool] = None
    suggested_region: Optional[Region] = None
    error_code: Optional[str] = None
    message: Optional[str] = None
    threatbook_resources: List[str]
    third_party_llm_valid: Optional[bool] = None
    resource_results: Dict[str, ResourceValidationResult]


class OnboardingApplyResponse(BaseModel):
    success: bool
    message: str
    region: Region
    threatbook_enabled: bool
    configured: List[str]
    skipped: List[str]
    default_model: Optional[Dict[str, str]] = None


class OnboardingDraftRequest(BaseModel):
    model: Optional[OnboardingValidateRequest] = None
    intel: Optional[OnboardingValidateRequest] = None
    dismissed: Optional[bool] = None


class OnboardingDraftResponse(BaseModel):
    model: Optional[OnboardingValidateRequest] = None
    intel: Optional[OnboardingValidateRequest] = None
    model_has_key: bool = False
    intel_has_key: bool = False
    dismissed: bool = False


class ThreatBookIntelStatus(BaseModel):
    configured: bool
    region: Optional[Region] = None
    api_configured: bool
    api_service_id: Optional[str] = None
    mcp_configured: bool
    mcp_connected: bool
    mcp_status: str
    mcp_name: Optional[str] = None
    service_matrix: Dict[str, List[str]]


class OnboardingStatusResponse(BaseModel):
    """Derived onboarding completion state (no separate persistence)."""

    completed: bool = Field(
        ...,
        description="True when a default LLM is set and its provider has usable credentials.",
    )
    dismissed: bool = False
    has_default_model: bool = Field(
        ...,
        description="True when resolve_default_llm returns a provider/model pair.",
    )
    default_model: Optional[Dict[str, str]] = Field(
        None,
        description="Current resolved default LLM when configured.",
    )
    threatbook_intel: ThreatBookIntelStatus = Field(
        ...,
        description="Current ThreatBook intelligence API/MCP onboarding state.",
    )


def _llm_provider_has_usable_credentials(provider_id: str) -> bool:
    """Match WebUI credential semantics: secrets + inline flocks.json apiKey."""
    if get_llm_provider_api_key(provider_id):
        return True
    return bool(_get_inline_provider_api_key(provider_id))


ONBOARDING_REGION_PRESETS = THREATBOOK_REGION_PRESETS
# Cross-region detection is optional and must not consume the UI request timeout.
_THREATBOOK_REGION_PROBE_TIMEOUT_SECONDS = 5.0


async def _api_service_has_credentials(service_id: str) -> bool:
    try:
        response = await get_service_credentials(service_id)
        fields = getattr(response, "fields", None) or {}
        if isinstance(fields, dict) and any(
            value for key, value in fields.items() if key not in {"base_url"}
        ):
            return True
        return any(
            getattr(response, attr, None)
            for attr in (
                "api_key",
                "api_key_masked",
                "secret",
                "secret_masked",
                "username",
            )
        )
    except Exception:
        return False


async def _detect_mcp_status(name: Optional[str]) -> Dict[str, Any]:
    if not name:
        return {
            "status": "not_available",
            "configured": False,
            "connected": False,
            "has_credential": False,
        }

    raw_config = ConfigWriter.get_mcp_server(name)
    has_config = raw_config is not None
    enabled = bool(raw_config.get("enabled", True)) if isinstance(raw_config, dict) else True

    has_credential = False
    try:
        credential_info = await get_mcp_credentials(name)
        has_credential = bool(getattr(credential_info, "has_credential", False))
    except Exception:
        has_credential = False

    runtime_status = None
    try:
        runtime = await MCP.status()
        info = runtime.get(name)
        if info is not None:
            status_value = getattr(info, "status", None)
            runtime_status = status_value.value if isinstance(status_value, McpStatus) else str(status_value)
    except Exception:
        runtime_status = None

    if runtime_status == McpStatus.CONNECTED.value:
        status = "connected"
    elif runtime_status in {McpStatus.FAILED.value, McpStatus.NEEDS_AUTH.value}:
        status = "error"
    elif runtime_status == McpStatus.DISABLED.value or (has_config and not enabled):
        status = "disabled"
    elif has_config or has_credential or runtime_status in {
        McpStatus.DISCONNECTED.value,
        McpStatus.CONNECTING.value,
    }:
        status = "configured"
    else:
        status = "not_configured"

    return {
        "status": status,
        "configured": status != "not_configured",
        "connected": status == "connected",
        "has_credential": has_credential,
    }


async def _build_threatbook_intel_status() -> ThreatBookIntelStatus:
    cn_preset = ONBOARDING_REGION_PRESETS["cn"]
    global_preset = ONBOARDING_REGION_PRESETS["global"]
    cn_api_configured = await _api_service_has_credentials(cn_preset["threatbook_api_service_id"])
    global_api_configured = await _api_service_has_credentials(global_preset["threatbook_api_service_id"])
    mcp_name = cn_preset["threatbook_mcp_name"]
    mcp_status = await _detect_mcp_status(mcp_name)
    raw_mcp_config = ConfigWriter.get_mcp_server(mcp_name)
    mcp_region = infer_threatbook_mcp_region(
        raw_mcp_config.get("url") if isinstance(raw_mcp_config, dict) else None
    )

    region: Optional[Region] = None
    if cn_api_configured:
        region = "cn"
    elif global_api_configured:
        region = "global"
    elif mcp_status["configured"] and mcp_region == "cn":
        region = "cn"

    api_configured = cn_api_configured if region != "global" else global_api_configured
    cn_mcp_configured = bool(region == "cn" and mcp_region == "cn" and mcp_status["configured"])

    return ThreatBookIntelStatus(
        configured=bool(cn_api_configured or global_api_configured or cn_mcp_configured),
        region=region,
        api_configured=api_configured,
        api_service_id=(
            global_preset["threatbook_api_service_id"]
            if region == "global"
            else cn_preset["threatbook_api_service_id"]
        ),
        mcp_configured=cn_mcp_configured,
        mcp_connected=bool(cn_mcp_configured and mcp_status["connected"]),
        mcp_status=mcp_status["status"] if region == "cn" else "not_required",
        mcp_name=mcp_name,
        service_matrix={
            "cn": ["api", "mcp"],
            "global": ["api"],
        },
    )


def _get_threatbook_resources(
    region: Region,
    *,
    include_llm: bool = True,
    include_services: bool = True,
) -> List[str]:
    resources: List[str] = ["threatbook_api"] if include_services else []
    if include_llm:
        resources.insert(0, "threatbook_llm")
    if include_services and ONBOARDING_REGION_PRESETS[region]["requires_mcp"]:
        resources.append("threatbook_mcp")
    return resources


def _empty_result(enabled: bool, message: str, code: Optional[str] = None) -> ResourceValidationResult:
    return ResourceValidationResult(
        enabled=enabled,
        success=None,
        code=code,
        message=message,
    )


def _normalize_test_result(
    raw: Dict[str, Any],
    *,
    enabled: bool = True,
    fallback_code: str = "validation_failed",
) -> ResourceValidationResult:
    success = bool(raw.get("success"))
    code = None
    if not success:
        code = (
            raw.get("code")
            or raw.get("error_code")
            or raw.get("error")
            or fallback_code
        )
    return ResourceValidationResult(
        enabled=enabled,
        success=success,
        code=code,
        message=raw.get("message"),
        latency_ms=raw.get("latency_ms"),
        details={
            k: v
            for k, v in raw.items()
            if k not in {"success", "message", "latency_ms", "code", "error", "error_code"}
        },
    )


async def _reload_runtime_state() -> None:
    """Best-effort runtime reload after temporary validation writes."""
    try:
        Config.clear_cache()
    except Exception:
        pass

    try:
        config = await Config.get()
        Provider._ensure_initialized()
        await Provider.apply_config(config)
    except Exception as exc:
        log.warning("onboarding.reload_runtime.failed", {"error": str(exc)})


def _snapshot_config_state() -> Dict[str, Any]:
    """Capture config so callers can restore it on failure (secrets are tracked per key)."""
    return copy.deepcopy(ConfigWriter._read_raw())


async def _restore_config_and_secret_state(
    config_snapshot: Dict[str, Any],
    secret_changes: SecretChanges,
) -> None:
    """Restore config, take back the secrets written meanwhile and refresh runtime state."""
    ConfigWriter._write_raw(config_snapshot)
    secret_changes.revert()
    await _reload_runtime_state()


@asynccontextmanager
async def _temporary_config_and_secret_state():
    """Snapshot config and record secret writes so validate can reuse real write/test paths safely."""
    config_snapshot = _snapshot_config_state()

    with recording_secret_changes() as secret_changes:
        try:
            yield
        finally:
            await _restore_config_and_secret_state(config_snapshot, secret_changes)


@asynccontextmanager
async def _rollback_on_apply_failure(mcp_name: Optional[str] = None):
    """Rollback onboarding writes if apply fails part-way through."""
    config_snapshot = _snapshot_config_state()
    # Reloading restored disk config cannot remove providers/models first added
    # by this transaction, or reset a provider whose original config was absent.
    providers_snapshot = dict(Provider._providers)
    models_snapshot = dict(Provider._models)
    initialized_snapshot = Provider._initialized
    provider_state_snapshot = {
        provider_id: (
            provider._config,
            list(provider._config_models),
            list(provider._custom_models) if hasattr(provider, "_custom_models") else None,
            provider.name,
        )
        for provider_id, provider in providers_snapshot.items()
    }
    previous_mcp_config = (
        copy.deepcopy(_load_raw_mcp_server_config(mcp_name)) if mcp_name else None
    )
    was_mcp_connected = False
    if mcp_name:
        try:
            runtime_status = await MCP.status()
            previous_status = runtime_status.get(mcp_name)
            was_mcp_connected = bool(
                previous_status is not None
                and previous_status.status == McpStatus.CONNECTED
            )
        except Exception:
            was_mcp_connected = False
    with recording_secret_changes() as secret_changes:
        try:
            yield
        except Exception:
            if mcp_name:
                await _restore_threatbook_mcp_setup(
                    mcp_name,
                    config_snapshot,
                    secret_changes,
                    previous_mcp_config,
                    was_mcp_connected,
                )
                await _reload_runtime_state()
            else:
                await _restore_config_and_secret_state(config_snapshot, secret_changes)
            Provider._providers = providers_snapshot
            Provider._models = models_snapshot
            Provider._initialized = initialized_snapshot
            for provider_id, provider in providers_snapshot.items():
                original_config, original_models, original_custom_models, original_name = provider_state_snapshot[provider_id]
                provider._config = original_config
                provider._config_models = original_models
                if original_custom_models is not None:
                    provider._custom_models = original_custom_models
                provider.name = original_name
                if hasattr(provider, "_client"):
                    provider._client = None
            raise


async def _test_provider_or_service_with_temp_credentials(
    provider_id: str,
    api_key: str,
    *,
    model_id: Optional[str] = None,
    base_url: Optional[str] = None,
    provider_name: Optional[str] = None,
    service: bool = False,
) -> Dict[str, Any]:
    from flocks.tool.credential_context import activate_credential_overrides

    body = TestCredentialRequest(model_id=model_id) if model_id else None
    if service:
        raw_service = ConfigWriter.get_api_service_raw(provider_id) or {}
        metadata = _load_api_service_metadata_data(provider_id) or {}
        secret_ids = _get_api_service_secret_candidates(
            provider_id,
            raw_service,
            field_name="api_key",
        )
        primary_secret_id = secret_ids[0]
        config_override = {
            **raw_service,
            "apiKey": f"{{secret:{primary_secret_id}}}",
            "enabled": True,
        }
        async with activate_credential_overrides(
            secret_values={secret_id: api_key for secret_id in secret_ids},
            service_id=provider_id,
            config_values=config_override,
        ):
            return await test_provider_credentials(provider_id, body)

    Provider._ensure_initialized()
    if Provider.get(provider_id) is not None:
        return await _test_provider_credentials_impl(
            provider_id,
            body,
            api_key_override=api_key,
            isolated_provider=True,
            base_url_override=base_url,
        )

    async with _temporary_config_and_secret_state():
        request = ProviderCredentialRequest(
            api_key=api_key,
            base_url=base_url,
            provider_name=provider_name,
        )
        await set_provider_credentials(provider_id, request)
        return await test_provider_credentials(provider_id, body)


async def _test_mcp_with_temp_key(region: Region, api_key: str) -> Dict[str, Any]:
    preset = ONBOARDING_REGION_PRESETS[region]
    mcp_name = preset["threatbook_mcp_name"]
    if not mcp_name:
        return {
            "success": True,
            "message": "MCP not required for this region",
        }

    request = McpTestRequest(
        name=mcp_name,
        config={
            "type": "remote",
            "url": build_threatbook_mcp_url(region, api_key),
        },
    )
    return await test_mcp_connection(request)


def _non_auth_validation_failure(
    result: ResourceValidationResult,
    resource_results: Dict[str, ResourceValidationResult],
    *,
    region_probe: bool = False,
) -> Optional[Dict[str, Any]]:
    failures = {
        "no_models_available": ("model_configuration_error", "模型配置尚未初始化，未能验证 ThreatBook key。"),
        "invalid_model": ("model_configuration_error", "验证所需的模型不在当前配置中，未能验证 ThreatBook key。"),
        "model_configuration_error": ("model_configuration_error", "模型配置加载失败，未能验证 ThreatBook key。"),
        "connection_timeout": ("connection_timeout", "ThreatBook 服务连接超时，请稍后重试。"),
        "connection_error": ("connection_error", "无法连接 ThreatBook 服务，请检查网络或服务地址。"),
        "permission_denied": ("permission_denied", "当前 Key 没有访问该模型的权限，请检查模型访问权限。"),
        "rate_limited": ("rate_limited", "ThreatBook 服务限流或额度不足，请检查额度或稍后重试。"),
        "upstream_error": ("upstream_error", "ThreatBook 服务暂时异常，请稍后重试。"),
        "provider_test_failed": ("provider_test_failed", "ThreatBook 模型调用失败，请查看详细错误。"),
    }
    failure = failures.get(result.code) if not result.success else None
    if failure is None:
        return None
    code, message = failure
    if region_probe:
        message = f"另一地区验证未完成：{message}"
    return {
        "success": False,
        "key_valid": None,
        "region_match": None,
        "resource_results": resource_results,
        "error_code": code,
        "message": message,
        "suggested_region": None,
    }


async def _validate_threatbook_resources(
    region: Region,
    threatbook_api_key: str,
    *,
    include_llm: bool = True,
    include_services: bool = True,
) -> Dict[str, Any]:
    preset = ONBOARDING_REGION_PRESETS[region]
    resource_results: Dict[str, ResourceValidationResult] = {}

    if include_llm:
        llm_result = await _test_provider_or_service_with_temp_credentials(
            preset["threatbook_llm_provider_id"],
            threatbook_api_key,
            model_id=preset["threatbook_default_model_id"],
        )
        resource_results["threatbook_llm"] = _normalize_test_result(llm_result)

    if include_services:
        api_result = await _test_provider_or_service_with_temp_credentials(
            preset["threatbook_api_service_id"],
            threatbook_api_key,
            service=True,
        )

        resource_results["threatbook_api"] = _normalize_test_result(api_result)

        if preset["requires_mcp"]:
            mcp_result = await _test_mcp_with_temp_key(region, threatbook_api_key)
            resource_results["threatbook_mcp"] = _normalize_test_result(mcp_result)

    formal_success = all(
        result.success is True
        for result in resource_results.values()
        if result.enabled
    )
    if formal_success:
        return {
            "success": True,
            "region_match": True,
            "resource_results": resource_results,
            "error_code": None,
            "message": "ThreatBook resources validated successfully.",
            "suggested_region": None,
        }

    # Local setup and transport failures cannot establish key validity or region.
    for result in resource_results.values():
        failure = _non_auth_validation_failure(result, resource_results)
        if failure is not None:
            return failure

    other_region: Region = "global" if region == "cn" else "cn"
    other_preset = ONBOARDING_REGION_PRESETS[other_region]
    try:
        async with asyncio.timeout(_THREATBOOK_REGION_PROBE_TIMEOUT_SECONDS):
            if include_services:
                fallback_api_result = await _test_provider_or_service_with_temp_credentials(
                    other_preset["threatbook_api_service_id"],
                    threatbook_api_key,
                    service=True,
                )
            else:
                fallback_api_result = await _test_provider_or_service_with_temp_credentials(
                    other_preset["threatbook_llm_provider_id"],
                    threatbook_api_key,
                    model_id=other_preset["threatbook_default_model_id"],
                )
    except TimeoutError:
        fallback_api_result = {
            "success": False,
            "code": "connection_timeout",
            "message": "ThreatBook 地区探测超时。",
        }
    fallback_api = _normalize_test_result(
        fallback_api_result,
        fallback_code="region_probe_failed",
    )

    if fallback_api.success:
        return {
            "success": False,
            "region_match": False,
            "resource_results": resource_results,
            "error_code": "region_mismatch",
            "message": (
                "检测到该 ThreatBook key 可用于另一地区，请切换区域后重试。"
            ),
            "suggested_region": other_region,
            "probe": fallback_api.model_dump(),
        }

    failure = _non_auth_validation_failure(
        fallback_api, resource_results, region_probe=True,
    )
    if failure is not None:
        # A secondary probe cannot replace an explicit primary authentication
        # failure. Keep overall key validity unknown while the region is unverified.
        if any(
            result.enabled and result.success is False
            and result.code == "authentication_failed"
            for result in resource_results.values()
        ):
            failure["error_code"] = "authentication_failed"
            failure["message"] = (
                "当前区域 ThreatBook Key 认证失败，请检查 Key 是否有效或所属区域。"
                + failure["message"]
            )
        return {**failure, "probe": fallback_api.model_dump()}

    partial_success = any(result.success is True for result in resource_results.values())
    return {
        "success": False,
        "region_match": None,
        "resource_results": resource_results,
        "error_code": "partial_service_failure" if partial_success else "invalid_key",
        "message": "ThreatBook key 验证失败，请检查 key 是否有效并确认所属区域。",
        "suggested_region": None,
        "probe": fallback_api.model_dump(),
    }


def _validate_third_party_shape(
    third_party: Optional[ThirdPartyLLMConfig],
) -> Optional[str]:
    if third_party is None:
        return "请选择并填写一个第三方模型配置。"
    if not third_party.provider_id.strip():
        return "第三方模型 Provider 不能为空。"
    if not third_party.model_id.strip():
        return "第三方模型不能为空。"
    if not third_party.api_key.strip():
        return "第三方模型 API key 不能为空。"
    return None


async def _validate_onboarding_request(
    request: OnboardingValidateRequest,
) -> OnboardingValidateResponse:
    include_threatbook_services = not request.threatbook_model_only
    threatbook_resources = _get_threatbook_resources(
        request.region,
        include_llm=request.use_threatbook_model,
        include_services=include_threatbook_services,
    )
    resource_results: Dict[str, ResourceValidationResult] = {}
    threatbook_api_key = (request.threatbook_api_key or "").strip()
    third_party = request.third_party_llm

    threatbook_enabled = bool(threatbook_api_key)
    threatbook_key_valid: Optional[bool] = None
    threatbook_region_match: Optional[bool] = None
    suggested_region: Optional[Region] = None
    error_code: Optional[str] = None
    message: Optional[str] = None
    third_party_llm_valid: Optional[bool] = None

    if not threatbook_enabled:
        for resource in threatbook_resources:
            resource_results[resource] = _empty_result(
                enabled=False,
                message="未填写 ThreatBook key，已跳过该资源配置。",
                code="skipped",
            )

        if request.use_threatbook_model:
            resource_results["threatbook_llm"] = ResourceValidationResult(
                enabled=True,
                success=False,
                code="missing_threatbook_key",
                message="你已选择使用 ThreatBook 模型，因此必须填写对应区域的 ThreatBook key。",
            )
            return OnboardingValidateResponse(
                success=False,
                can_apply=False,
                threatbook_enabled=False,
                threatbook_key_valid=False,
                threatbook_region_match=None,
                suggested_region=None,
                error_code="missing_threatbook_key",
                message=resource_results["threatbook_llm"].message,
                threatbook_resources=threatbook_resources,
                third_party_llm_valid=None,
                resource_results=resource_results,
            )
    else:
        threatbook_validation = await _validate_threatbook_resources(
            request.region,
            threatbook_api_key,
            include_llm=request.use_threatbook_model,
            include_services=include_threatbook_services,
        )
        threatbook_key_valid = threatbook_validation.get(
            "key_valid", bool(threatbook_validation["success"]),
        )
        threatbook_region_match = threatbook_validation["region_match"]
        suggested_region = threatbook_validation["suggested_region"]
        error_code = threatbook_validation["error_code"]
        message = threatbook_validation["message"]
        resource_results.update(threatbook_validation["resource_results"])

        if error_code == "region_mismatch":
            return OnboardingValidateResponse(
                success=False,
                can_apply=False,
                threatbook_enabled=True,
                threatbook_key_valid=False,
                threatbook_region_match=False,
                suggested_region=suggested_region,
                error_code="region_mismatch",
                message=message,
                threatbook_resources=threatbook_resources,
                third_party_llm_valid=None,
                resource_results=resource_results,
            )

    if not request.use_threatbook_model:
        if request.threatbook_services_only:
            if threatbook_enabled and threatbook_key_valid:
                return OnboardingValidateResponse(
                    success=True,
                    can_apply=True,
                    threatbook_enabled=True,
                    threatbook_key_valid=True,
                    threatbook_region_match=True,
                    suggested_region=None,
                    error_code=None,
                    message="ThreatBook 服务验证通过，可应用 API / MCP 配置。",
                    threatbook_resources=threatbook_resources,
                    third_party_llm_valid=None,
                    resource_results=resource_results,
                )

            return OnboardingValidateResponse(
                success=False,
                can_apply=False,
                threatbook_enabled=threatbook_enabled,
                threatbook_key_valid=threatbook_key_valid,
                threatbook_region_match=threatbook_region_match,
                suggested_region=suggested_region,
                error_code=error_code or "nothing_to_apply",
                message=message or "请先填写 ThreatBook key。",
                threatbook_resources=threatbook_resources,
                third_party_llm_valid=None,
                resource_results=resource_results,
            )

        third_party_shape_error = _validate_third_party_shape(third_party)
        if third_party_shape_error:
            if threatbook_enabled and threatbook_key_valid:
                return OnboardingValidateResponse(
                    success=True,
                    can_apply=True,
                    threatbook_enabled=True,
                    threatbook_key_valid=True,
                    threatbook_region_match=True,
                    suggested_region=None,
                    error_code=None,
                    message="ThreatBook 资源验证通过，可仅应用 ThreatBook 服务配置。",
                    threatbook_resources=threatbook_resources,
                    third_party_llm_valid=None,
                    resource_results=resource_results,
                )

            resource_results["third_party_llm"] = ResourceValidationResult(
                enabled=True,
                success=False,
                code="missing_third_party_llm",
                message=third_party_shape_error,
            )
            return OnboardingValidateResponse(
                success=False,
                can_apply=False,
                threatbook_enabled=threatbook_enabled,
                threatbook_key_valid=threatbook_key_valid,
                threatbook_region_match=threatbook_region_match,
                suggested_region=suggested_region,
                error_code="missing_third_party_llm",
                message=third_party_shape_error,
                threatbook_resources=threatbook_resources,
                third_party_llm_valid=False,
                resource_results=resource_results,
            )

        assert third_party is not None
        third_party_result = await _test_provider_or_service_with_temp_credentials(
            third_party.provider_id,
            third_party.api_key.strip(),
            model_id=third_party.model_id.strip(),
            base_url=(third_party.base_url or "").strip() or None,
            provider_name=(third_party.provider_name or "").strip() or None,
        )
        third_party_normalized = _normalize_test_result(
            third_party_result,
            fallback_code="third_party_validation_failed",
        )
        resource_results["third_party_llm"] = third_party_normalized
        third_party_llm_valid = third_party_normalized.success

        if third_party_llm_valid and (not threatbook_enabled or threatbook_key_valid):
            return OnboardingValidateResponse(
                success=True,
                can_apply=True,
                threatbook_enabled=threatbook_enabled,
                threatbook_key_valid=threatbook_key_valid,
                threatbook_region_match=threatbook_region_match,
                suggested_region=suggested_region,
                error_code=None,
                message="配置验证通过，可应用所选模型与服务。",
                threatbook_resources=threatbook_resources,
                third_party_llm_valid=True,
                resource_results=resource_results,
            )

        return OnboardingValidateResponse(
            success=False,
            can_apply=False,
            threatbook_enabled=threatbook_enabled,
            threatbook_key_valid=threatbook_key_valid,
            threatbook_region_match=threatbook_region_match,
            suggested_region=suggested_region,
            error_code=error_code or third_party_normalized.code or "validation_failed",
            message=message or third_party_normalized.message or "配置验证失败。",
            threatbook_resources=threatbook_resources,
            third_party_llm_valid=third_party_llm_valid,
            resource_results=resource_results,
        )

    if threatbook_enabled and threatbook_key_valid:
        return OnboardingValidateResponse(
            success=True,
            can_apply=True,
            threatbook_enabled=True,
            threatbook_key_valid=True,
            threatbook_region_match=True,
            suggested_region=None,
            error_code=None,
            message="ThreatBook 资源验证通过，可应用配置。",
            threatbook_resources=threatbook_resources,
            third_party_llm_valid=None,
            resource_results=resource_results,
        )

    return OnboardingValidateResponse(
        success=False,
        can_apply=False,
        threatbook_enabled=threatbook_enabled,
        threatbook_key_valid=threatbook_key_valid,
        threatbook_region_match=threatbook_region_match,
        suggested_region=suggested_region,
        error_code=error_code or "nothing_to_apply",
        message=message or "请先填写 ThreatBook key 或第三方模型配置。",
        threatbook_resources=threatbook_resources,
        third_party_llm_valid=third_party_llm_valid,
        resource_results=resource_results,
    )


def _ensure_threatbook_mcp_config(region: Region) -> None:
    preset = ONBOARDING_REGION_PRESETS[region]
    mcp_name = preset["threatbook_mcp_name"]
    mcp_secret_id = preset["threatbook_mcp_secret_id"]
    if not mcp_name or not mcp_secret_id:
        return

    config = {
        "type": "remote",
        "url": build_threatbook_mcp_url(
            region,
            f"{{secret:{mcp_secret_id}}}",
            encode_key=False,
        ),
        "enabled": True,
    }
    ConfigWriter.add_mcp_server(mcp_name, config)
    save_mcp_config(mcp_name, config)


def _draft_storage_key(user: object = None) -> list[str]:
    current_user = user if isinstance(user, AuthUser) else get_current_auth_user()
    return ["onboarding", "draft", current_user.id if current_user else "default"]


async def _read_draft(user: object = None) -> Dict[str, Any]:
    stored = await Storage.read(_draft_storage_key(user))
    return stored if isinstance(stored, dict) else {}


def _redact_draft(request: OnboardingValidateRequest) -> OnboardingValidateRequest:
    sanitized = request.model_copy(deep=True)
    sanitized.threatbook_api_key = None
    if sanitized.third_party_llm:
        sanitized.third_party_llm.api_key = ""
    return sanitized


def _known_draft_provider(provider_id: str) -> Dict[str, Any]:
    from flocks.provider.model_catalog import get_raw_catalog

    # The SDK's legacy Azure ID and the catalog's Azure OpenAI ID use the same
    # endpoint configuration. Do not turn arbitrary draft IDs into providers.
    catalog = get_raw_catalog()
    metadata = catalog.get(provider_id) or (
        catalog.get("azure-openai") if provider_id == "azure" else None
    )
    if metadata is None and ConfigWriter.get_provider_raw(provider_id) is None:
        raise HTTPException(status_code=400, detail=f"Unknown provider '{provider_id}'")
    return metadata or {}


def _persist_draft_model(third_party: ThirdPartyLLMConfig) -> None:
    """Save local model metadata without probing services or selecting a default."""
    # The address goes into the provider config whether or not a key comes with
    # it: checked as saving credentials checks it, before anything is written.
    _validated_base_url(third_party.base_url)
    provider_id = third_party.provider_id
    metadata = _known_draft_provider(provider_id)
    raw = ConfigWriter.get_provider_raw(provider_id)
    if raw is None:
        raw = ConfigWriter.build_provider_config(
            provider_id,
            npm=metadata.get("npm"),
            base_url=(third_party.base_url or "").strip() or metadata.get("default_base_url"),
            models=copy.deepcopy(metadata.get("models") or {}),
        )
        if third_party.provider_name:
            raw["name"] = third_party.provider_name
        for mid in raw["models"]:
            set_new_model_default(provider_id, raw, mid)
        ConfigWriter.add_provider(provider_id, raw)
    else:
        if third_party.base_url is not None:
            ConfigWriter.update_provider_field(provider_id, "options.baseURL", third_party.base_url.strip())
        if third_party.provider_name:
            ConfigWriter.update_provider_field(provider_id, "name", third_party.provider_name)

    model_id = third_party.model_id.strip()
    if not model_id or model_id in (raw.get("models") or {}):
        return
    # Reuse the model management upsert primitives. Its public create route also
    # probes models.dev and promotes a first model, which drafts must never do.
    body = CreateModelReq(
        model_id=model_id,
        name=model_id,
        max_output_tokens=FALLBACK_MAX_OUTPUT_TOKENS,
    )
    ConfigWriter.add_model(provider_id, model_id, body.model_dump(exclude={"model_id", "context_window"}))
    declared = catalog_context_window(provider_id, model_id)
    _add_model_to_runtime(
        provider_id, body, context_window=declared or FALLBACK_CONTEXT_WINDOW,
        context_fallback=declared is None,
    )


async def _draft_response(stored: Dict[str, Any]) -> OnboardingDraftResponse:
    model = OnboardingValidateRequest.model_validate(stored["model"]) if stored.get("model") else None
    intel = OnboardingValidateRequest.model_validate(stored["intel"]) if stored.get("intel") else None
    model_has_key = False
    if model:
        if model.use_threatbook_model:
            provider_id = ONBOARDING_REGION_PRESETS[model.region]["threatbook_llm_provider_id"]
        else:
            provider_id = model.third_party_llm.provider_id if model.third_party_llm else ""
        model_has_key = bool(provider_id and _llm_provider_has_usable_credentials(provider_id))
    intel_has_key = bool(intel and await _api_service_has_credentials(
        ONBOARDING_REGION_PRESETS[intel.region]["threatbook_api_service_id"]
    ))
    return OnboardingDraftResponse(
        model=_redact_draft(model) if model else None,
        intel=_redact_draft(intel) if intel else None,
        model_has_key=model_has_key,
        intel_has_key=intel_has_key,
        dismissed=bool(stored.get("dismissed", False)),
    )


@router.get("/draft", response_model=OnboardingDraftResponse)
async def get_onboarding_draft(
    _admin: object = Depends(require_admin),
) -> OnboardingDraftResponse:
    return await _draft_response(await _read_draft(_admin))


@router.post("/draft", response_model=OnboardingDraftResponse)
@serialized_config_mutation
async def save_onboarding_draft(
    request: OnboardingDraftRequest,
    _admin: object = Depends(require_admin),
) -> OnboardingDraftResponse:
    stored = await _read_draft(_admin)
    if request.model and request.model.third_party_llm and not request.model.use_threatbook_model:
        _known_draft_provider(request.model.third_party_llm.provider_id)
    async with _rollback_on_apply_failure():
        for section in ("model", "intel"):
            value = getattr(request, section)
            if value is None:
                continue
            preset = ONBOARDING_REGION_PRESETS[value.region]
            if section == "model":
                if value.use_threatbook_model:
                    if key := (value.threatbook_api_key or "").strip():
                        await set_provider_credentials(
                            preset["threatbook_llm_provider_id"], ProviderCredentialRequest(api_key=key),
                        )
                elif value.third_party_llm:
                    third_party = value.third_party_llm
                    _persist_draft_model(third_party)
                    if key := third_party.api_key.strip():
                        await set_provider_credentials(
                            third_party.provider_id,
                            ProviderCredentialRequest(
                                api_key=key,
                                base_url=third_party.base_url,
                                provider_name=third_party.provider_name,
                            ),
                        )
            elif key := (value.threatbook_api_key or "").strip():
                await set_service_credentials(
                    preset["threatbook_api_service_id"], ProviderCredentialRequest(api_key=key),
                )

            updates = _redact_draft(value).model_dump(exclude_unset=True, exclude_none=True)
            previous = stored.get(section) or {}
            previous_third_party = previous.get("third_party_llm") or {}
            new_third_party = updates.get("third_party_llm")
            if new_third_party and previous_third_party.get("provider_id") == new_third_party.get("provider_id"):
                updates["third_party_llm"] = {**previous_third_party, **new_third_party}
            stored[section] = _redact_draft(OnboardingValidateRequest.model_validate(
                {**previous, **updates}
            )).model_dump(mode="json")
        if request.dismissed is not None:
            stored["dismissed"] = request.dismissed
        response = await _draft_response(stored)
        await Storage.write(_draft_storage_key(_admin), stored)
        return response


@router.get(
    "/status",
    response_model=OnboardingStatusResponse,
    summary="Get onboarding completion status",
    description=(
        "Derives whether first-run LLM setup is complete from existing default model "
        "and provider credentials (no separate onboarding store)."
    ),
)
async def get_onboarding_status(
    _user: Optional[AuthUser] = Depends(get_optional_user),
) -> OnboardingStatusResponse:
    dismissed = bool((await _read_draft(_user)).get("dismissed", False))
    threatbook_intel = await _build_threatbook_intel_status()
    resolved = await Config.resolve_default_llm()
    if not resolved:
        return OnboardingStatusResponse(
            completed=False,
            dismissed=dismissed,
            has_default_model=False,
            default_model=None,
            threatbook_intel=threatbook_intel,
        )
    provider_id = resolved["provider_id"]
    model_id = resolved["model_id"]
    default_model = {"provider_id": provider_id, "model_id": model_id}
    has_cred = _llm_provider_has_usable_credentials(provider_id)
    return OnboardingStatusResponse(
        completed=has_cred,
        dismissed=dismissed,
        has_default_model=True,
        default_model=default_model,
        threatbook_intel=threatbook_intel,
    )


@router.post(
    "/validate",
    response_model=OnboardingValidateResponse,
    summary="Validate onboarding configuration",
    description="Validate ThreatBook and/or third-party model configuration for onboarding.",
)
@serialized_config_mutation
async def validate_onboarding(
    request: OnboardingValidateRequest,
    _admin: object = Depends(require_admin),
) -> OnboardingValidateResponse:
    return await _validate_onboarding_request(request)


@router.post(
    "/apply",
    response_model=OnboardingApplyResponse,
    summary="Apply onboarding configuration",
    description="Persist onboarding configuration after validation succeeds.",
)
@serialized_config_mutation
async def apply_onboarding(
    request: OnboardingValidateRequest,
    _admin: object = Depends(require_admin),
) -> OnboardingApplyResponse:
    response = await _apply_onboarding(request)
    try:
        stored = await _read_draft(_admin)
        if request.use_threatbook_model or (request.third_party_llm and not request.threatbook_services_only):
            stored.pop("model", None)
        if not request.threatbook_model_only and (request.threatbook_api_key or "").strip():
            stored.pop("intel", None)
        await Storage.write(_draft_storage_key(_admin), stored)
    except Exception as exc:
        # Configuration has already committed successfully. A stale draft must
        # not turn that success into a failed save or trigger repeated probes.
        log.warning("onboarding.draft.cleanup_failed", {"error": str(exc)})
    return response


async def _apply_onboarding(request: OnboardingValidateRequest) -> OnboardingApplyResponse:
    validation = await _validate_onboarding_request(request)
    if not validation.can_apply:
        raise HTTPException(status_code=400, detail=validation.message or "Validation failed")

    include_threatbook_services = not request.threatbook_model_only
    preset = ONBOARDING_REGION_PRESETS[request.region]
    threatbook_api_key = (request.threatbook_api_key or "").strip()
    configured: List[str] = []
    skipped: List[str] = []
    default_model: Optional[Dict[str, str]] = None

    try:
        async with _rollback_on_apply_failure(
            preset["threatbook_mcp_name"] if preset["requires_mcp"] else None
        ):
            if threatbook_api_key:
                if request.use_threatbook_model:
                    await set_provider_credentials(
                        preset["threatbook_llm_provider_id"],
                        ProviderCredentialRequest(api_key=threatbook_api_key),
                    )
                    configured.append("threatbook_llm")

                if include_threatbook_services:
                    await set_service_credentials(
                        preset["threatbook_api_service_id"],
                        ProviderCredentialRequest(api_key=threatbook_api_key),
                    )
                    await update_api_service(
                        preset["threatbook_api_service_id"],
                        APIServiceUpdateRequest(enabled=True),
                    )
                    configured.append("threatbook_api")

                    if preset["requires_mcp"]:
                        _ensure_threatbook_mcp_config(request.region)
                        await set_mcp_credentials(
                            preset["threatbook_mcp_name"],
                            McpCredentialRequest(
                                api_key=threatbook_api_key,
                                secret_id=preset["threatbook_mcp_secret_id"],
                            ),
                        )
                        await connect_mcp_server(preset["threatbook_mcp_name"])
                        configured.append("threatbook_mcp")
            else:
                skipped.extend(
                    _get_threatbook_resources(
                        request.region,
                        include_llm=request.use_threatbook_model,
                        include_services=include_threatbook_services,
                    )
                )

            if request.use_threatbook_model:
                await set_default_model(
                    ModelType.LLM,
                    SetDefaultModelRequest(
                        provider_id=preset["threatbook_llm_provider_id"],
                        model_id=preset["threatbook_default_model_id"],
                    ),
                )
                default_model = {
                    "provider_id": preset["threatbook_llm_provider_id"],
                    "model_id": preset["threatbook_default_model_id"],
                }
                configured.append("default_llm")
            elif request.third_party_llm:
                third_party = request.third_party_llm
                _persist_draft_model(third_party)
                await set_provider_credentials(
                    third_party.provider_id,
                    ProviderCredentialRequest(
                        api_key=third_party.api_key.strip(),
                        base_url=(third_party.base_url or "").strip() or None,
                        provider_name=(third_party.provider_name or "").strip() or None,
                    ),
                )
                await set_default_model(
                    ModelType.LLM,
                    SetDefaultModelRequest(
                        provider_id=third_party.provider_id,
                        model_id=third_party.model_id.strip(),
                    ),
                )
                default_model = {
                    "provider_id": third_party.provider_id,
                    "model_id": third_party.model_id.strip(),
                }
                configured.extend(["third_party_llm", "default_llm"])
            elif not request.threatbook_services_only:
                skipped.append("default_llm")
    except HTTPException:
        log.warning(
            "onboarding.apply.failed",
            {"region": request.region, "configured_before_rollback": configured},
        )
        raise
    except Exception as exc:
        log.error(
            "onboarding.apply.failed",
            {
                "region": request.region,
                "configured_before_rollback": configured,
                "error": str(exc),
            },
        )
        raise HTTPException(status_code=500, detail=f"Failed to apply onboarding configuration: {exc}")

    return OnboardingApplyResponse(
        success=True,
        message="Onboarding configuration applied successfully.",
        region=request.region,
        threatbook_enabled=bool(threatbook_api_key),
        configured=configured,
        skipped=skipped,
        default_model=default_model,
    )
