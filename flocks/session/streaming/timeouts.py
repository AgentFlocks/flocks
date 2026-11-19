"""Resolve adaptive timeout budgets for LLM streaming responses."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional
from urllib.parse import urlparse


DEFAULT_FIRST_CHUNK_TIMEOUT_S = 120.0
DEFAULT_LOCAL_FIRST_CHUNK_TIMEOUT_S = 1800.0
DEFAULT_ONGOING_CHUNK_TIMEOUT_S = 300.0
# A server reads the whole prompt before it streams anything.  Without a
# configured first-chunk timeout, a long prompt to a remote endpoint gets one
# extra second per this many prompt tokens on top of the default: a
# conservative prefill rate for a large self-hosted model on shared GPUs
# (75K tokens -> 120 + 150 s), capped at the local-endpoint default.
PREFILL_TOKENS_PER_SECOND = 500.0

FIRST_CHUNK_TIMEOUT_ENV = "FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S"
ONGOING_CHUNK_TIMEOUT_ENV = "FLOCKS_LLM_STREAM_ONGOING_CHUNK_TIMEOUT_S"

_FIRST_CHUNK_SETTING_KEYS = (
    "stream_first_chunk_timeout_s",
    "streamFirstChunkTimeoutSeconds",
)
_ONGOING_CHUNK_SETTING_KEYS = (
    "stream_ongoing_chunk_timeout_s",
    "streamOngoingChunkTimeoutSeconds",
)
_LOCAL_PROVIDER_IDS = frozenset({"local", "ollama"})
_LOCAL_HOSTNAMES = frozenset({"localhost", "host.docker.internal"})
# Name suffixes that only resolve inside a private network.
_LOCAL_HOSTNAME_SUFFIXES = (
    ".local",
    ".localdomain",
    ".lan",
    ".home",
    ".home.arpa",
    ".internal",
    ".intranet",
    ".corp",
)
# Carrier-grade NAT space, used by overlay networks such as Tailscale; Python
# does not count it as private.
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class LlmStreamTimeouts:
    """Effective timeout budgets for one LLM stream."""

    first_chunk_s: float
    ongoing_chunk_s: float
    is_local: bool


def _positive_float(value: Any) -> Optional[float]:
    """Return a positive finite float, or ``None`` for an invalid value."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0 or parsed == float("inf") or parsed != parsed:
        return None
    return parsed


def _setting(
    settings: Mapping[str, Any],
    keys: tuple[str, ...],
) -> Optional[float]:
    for key in keys:
        if key in settings:
            value = _positive_float(settings[key])
            if value is not None:
                return value
    return None


def _provider_base_url(provider: Any) -> str:
    from flocks.provider.base_url import provider_endpoint

    return provider_endpoint(provider)


def _is_local_endpoint(provider: Any) -> bool:
    provider_id = str(getattr(provider, "id", "") or "").strip().lower()
    if provider_id in _LOCAL_PROVIDER_IDS:
        return True

    hostname = (urlparse(_provider_base_url(provider)).hostname or "").lower().rstrip(".")
    if not hostname:
        return False
    if hostname in _LOCAL_HOSTNAMES or hostname.endswith(_LOCAL_HOSTNAME_SUFFIXES):
        return True

    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        # A name without a dot ("vllm", "gpu-server") resolves only through
        # the local network's search domains.
        return "." not in hostname
    if address.is_loopback or address.is_private or address.is_link_local:
        return True
    return address.version == 4 and address in _SHARED_ADDRESS_SPACE


def _provider_settings(provider: Any) -> Mapping[str, Any]:
    config = getattr(provider, "_config", None)
    settings = getattr(config, "custom_settings", None)
    return settings if isinstance(settings, Mapping) else {}


def _model_settings(provider: Any, model_id: str) -> Mapping[str, Any]:
    try:
        models = provider.get_models()
    except Exception:
        return {}
    for model in models or []:
        if getattr(model, "id", None) != model_id:
            continue
        settings = getattr(model, "custom_settings", None)
        return settings if isinstance(settings, Mapping) else {}
    return {}


def _resolve_timeout(
    *,
    model_settings: Mapping[str, Any],
    provider_settings: Mapping[str, Any],
    setting_keys: tuple[str, ...],
    environment_name: str,
    default: float,
) -> float:
    configured = _configured_timeout(
        model_settings=model_settings,
        provider_settings=provider_settings,
        setting_keys=setting_keys,
        environment_name=environment_name,
    )
    return default if configured is None else configured


def _configured_timeout(
    *,
    model_settings: Mapping[str, Any],
    provider_settings: Mapping[str, Any],
    setting_keys: tuple[str, ...],
    environment_name: str,
) -> Optional[float]:
    candidates = (
        _setting(model_settings, setting_keys),
        _setting(provider_settings, setting_keys),
        _positive_float(os.getenv(environment_name)),
    )
    return next((value for value in candidates if value is not None), None)


def _default_first_chunk_timeout(is_local: bool, request_tokens: Optional[int]) -> float:
    if is_local:
        return DEFAULT_LOCAL_FIRST_CHUNK_TIMEOUT_S
    tokens = request_tokens if isinstance(request_tokens, int) and request_tokens > 0 else 0
    return min(
        DEFAULT_LOCAL_FIRST_CHUNK_TIMEOUT_S,
        DEFAULT_FIRST_CHUNK_TIMEOUT_S + tokens / PREFILL_TOKENS_PER_SECOND,
    )


def resolve_llm_stream_timeouts(
    provider: Any,
    model_id: str,
    *,
    request_tokens: Optional[int] = None,
) -> LlmStreamTimeouts:
    """Resolve model, provider, environment, and endpoint-aware timeouts.

    Precedence is model configuration, provider configuration, environment,
    then the built-in endpoint-aware default.  The default first-chunk
    timeout of a remote endpoint grows with ``request_tokens``, the size of
    the prompt being sent (see PREFILL_TOKENS_PER_SECOND); a configured
    timeout is used as it is.
    """
    is_local = _is_local_endpoint(provider)
    provider_settings = _provider_settings(provider)
    model_settings = _model_settings(provider, model_id)
    first_chunk_default = _default_first_chunk_timeout(is_local, request_tokens)

    return LlmStreamTimeouts(
        first_chunk_s=_resolve_timeout(
            model_settings=model_settings,
            provider_settings=provider_settings,
            setting_keys=_FIRST_CHUNK_SETTING_KEYS,
            environment_name=FIRST_CHUNK_TIMEOUT_ENV,
            default=first_chunk_default,
        ),
        ongoing_chunk_s=_resolve_timeout(
            model_settings=model_settings,
            provider_settings=provider_settings,
            setting_keys=_ONGOING_CHUNK_SETTING_KEYS,
            environment_name=ONGOING_CHUNK_TIMEOUT_ENV,
            default=DEFAULT_ONGOING_CHUNK_TIMEOUT_S,
        ),
        is_local=is_local,
    )
