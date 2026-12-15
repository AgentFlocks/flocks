"""Windows learned from providers' "prompt too long" errors."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from flocks.provider import context_limits
from flocks.provider.model_discovery import _normalize_model
from flocks.provider.provider import Provider
from flocks.provider.types import FALLBACK_CONTEXT_WINDOW


@pytest.fixture(autouse=True)
def _reset_learned_limits():
    context_limits.reset()
    yield
    context_limits.reset()


# The customer's error: vLLM with --max-model-len 81920, a 74765-token prompt
# and the 8192 output fallback of a custom model.
VLLM_REJECTION = (
    "Error code: 400 - {'object': 'error', 'message': \"This model's maximum context "
    "length is 81920 tokens. However, you requested 82957 tokens (74765 in the "
    "messages, 8192 in the completion). Please reduce the length of the messages or "
    "completion.\", 'type': 'BadRequestError', 'param': None, 'code': 400}"
)


# The customer's screenshot: a gateway in front of the model passes the
# upstream refusal on with its own envelope; the prompt alone is too long.
GATEWAY_REJECTION = (
    "Error code: 400 - {'error': {'message': \"上游模型服务拒绝了请求：this model's maximum "
    "context length is 81920 tokens, but the prompt contains 82957 input tokens\", 'type': "
    "'upstream_error', 'code': 'model_service_error', 'details': {'upstreamStatus': 400}}}"
)


@pytest.mark.parametrize(
    ("message", "window"),
    [
        (VLLM_REJECTION, 81920),
        (GATEWAY_REJECTION, 81920),
        (
            "'max_tokens' or 'max_completion_tokens' is too large: 8192. This model's "
            "maximum context length is 32768 tokens and your request has 30000 input tokens",
            32768,
        ),
        (
            "Requested token count exceeds the model's maximum context length of 65,536 tokens.",
            65536,
        ),
        (
            "The input (90000 tokens) is longer than the model's context length (81920 tokens).",
            81920,
        ),
        (
            "Trying to keep the first 5000 tokens when context the overflows. However, the "
            "model is loaded with context length of only 4096 tokens, which is not enough.",
            4096,
        ),
        (
            '{"error":{"code":400,"message":"the request exceeds the available context size, '
            'try increasing it","type":"exceed_context_size_error","n_prompt_tokens":9000,'
            '"n_ctx":8192}}',
            8192,
        ),
        ("{'type': 'exceed_context_size_error', 'n_ctx': 16384}", 16384),
        ("prompt is too long: 215000 tokens > 200000 maximum", 200000),
        (
            "The input token count (1100000) exceeds the maximum number of tokens allowed (1048576).",
            1048576,
        ),
        ("Invalid request: Your request exceeded model token limit: 131072", 131072),
        ("Range of input length should be [1, 98304]", 98304),
    ],
)
def test_parse_context_limit_reads_provider_wordings(message, window):
    assert context_limits.parse_context_limit(message) == window
    assert context_limits.looks_like_context_overflow(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "Rate limit reached for requests per min (RPM): Limit 500",
        "This model's maximum context length is 12 tokens",  # below any real window
        "",
        "Bad Request",
    ],
)
def test_parse_context_limit_ignores_unrelated_or_implausible(message):
    assert context_limits.parse_context_limit(message) is None


def test_payload_too_large_status_counts_as_overflow():
    assert context_limits.looks_like_context_overflow("Request Entity Too Large", 413)
    assert context_limits.looks_like_context_overflow("whatever", 413)
    assert not context_limits.looks_like_context_overflow("Too many requests", 429)


def test_record_keeps_the_smallest_window_per_model():
    assert context_limits.record_context_limit("custom-vllm", "tb-model", 81920) is True
    assert context_limits.record_context_limit("custom-vllm", "tb-model", 131072) is False
    assert context_limits.learned_context_limit("custom-vllm", "tb-model") == 81920
    assert context_limits.record_context_limit("custom-vllm", "tb-model", 65536) is True
    assert context_limits.learned_context_limit("custom-vllm", "tb-model") == 65536
    assert context_limits.learned_context_limit("custom-vllm", "other") is None
    assert context_limits.record_context_limit("custom-vllm", "tb-model", 10) is False


OLD_BACKEND = ("http://gpu-a:8000/v1", 128000, None)
NEW_BACKEND = ("http://gpu-b:8000/v1", 128000, None)


def test_window_learned_under_another_backend_does_not_apply():
    context_limits.record_context_limit("custom-vllm", "tb-model", 8192, basis=OLD_BACKEND)

    assert context_limits.learned_context_limit("custom-vllm", "tb-model", basis=NEW_BACKEND) is None
    # A larger window under the new backend is its own, not capped by the old one.
    assert context_limits.record_context_limit(
        "custom-vllm", "tb-model", 32768, basis=NEW_BACKEND,
    ) is True
    assert context_limits.learned_context_limit("custom-vllm", "tb-model", basis=NEW_BACKEND) == 32768


def test_late_refusal_from_the_old_backend_keeps_the_new_window():
    context_limits.record_context_limit("custom-vllm", "tb-model", 81920, basis=NEW_BACKEND)
    # A request sent before the switch is refused after it.
    context_limits.record_context_limit("custom-vllm", "tb-model", 8192, basis=OLD_BACKEND)

    assert context_limits.learned_context_limit("custom-vllm", "tb-model", basis=NEW_BACKEND) == 81920
    assert context_limits.learned_context_limit("custom-vllm", "tb-model", basis=OLD_BACKEND) == 8192


def test_only_a_few_backends_are_remembered_per_model():
    bases = [(f"http://gpu-{index}:8000/v1", 128000, None) for index in range(5)]
    for basis in bases:
        context_limits.record_context_limit("custom-vllm", "tb-model", 8192, basis=basis)

    assert context_limits.learned_context_limit("custom-vllm", "tb-model", basis=bases[0]) is None
    assert all(
        context_limits.learned_context_limit("custom-vllm", "tb-model", basis=basis) == 8192
        for basis in bases[1:]
    )


def _model(context_window, max_tokens=8192, max_input_tokens=None):
    return SimpleNamespace(
        capabilities=SimpleNamespace(context_window=context_window, max_tokens=max_tokens),
        limits=SimpleNamespace(
            max_input_tokens=max_input_tokens,
            context_window=context_window,
            max_output_tokens=max_tokens,
        ),
    )


def _learn(provider_id, model_id, window):
    context_limits.record_context_limit(
        provider_id, model_id, window,
        basis=Provider.context_limit_basis(provider_id, model_id),
    )


def test_resolve_model_info_caps_configured_window_with_learned_one(monkeypatch):
    monkeypatch.setattr(
        Provider, "resolve_model", classmethod(lambda cls, _p, _m: _model(128000, 8192, 120000))
    )
    assert Provider.resolve_model_info("custom-vllm", "tb-model") == (128000, 8192, 120000)

    _learn("custom-vllm", "tb-model", 81920)

    assert Provider.resolve_model_info("custom-vllm", "tb-model") == (81920, 8192, 81920)
    # Other models keep their own window.
    assert Provider.resolve_model_info("custom-vllm", "another") == (128000, 8192, 120000)


def test_resolve_model_info_caps_the_default_window_too(monkeypatch):
    monkeypatch.setattr(Provider, "resolve_model", classmethod(lambda cls, _p, _m: None))
    assert Provider.resolve_model_info("local", "unknown")[0] == FALLBACK_CONTEXT_WINDOW == 1_000_000

    _learn("local", "unknown", 32768)

    assert Provider.resolve_model_info("local", "unknown")[0] == 32768


def test_models_listed_without_a_window_get_the_fallback():
    from flocks.provider.model_catalog import _parse_model_definitions

    [listed] = _parse_model_definitions("p", {"new-model": {"name": "new", "limits": {"max_output_tokens": 8192}}})

    assert listed.limits.context_window == FALLBACK_CONTEXT_WINDOW


def test_every_window_the_catalog_states_is_used_for_a_model_configured_by_name_only():
    from flocks.config.config import ProviderConfig as ProviderSettings
    from flocks.provider.model_catalog import get_raw_catalog

    Provider._ensure_initialized()
    wrong, checked = [], 0
    for provider_id, raw in get_raw_catalog().items():
        stated = {
            model_id: model["limits"]["context_window"] for model_id, model in (raw.get("models") or {}).items()
            if (model.get("limits") or {}).get("context_window")
        }
        # zhipu, moonshot and others get their provider from the configuration.
        provider = type(Provider._providers.get(provider_id) or Provider._providers["openai-compatible"])()
        provider.id = provider_id
        Provider.apply_provider_config(provider, ProviderSettings.model_validate(
            {"models": {model_id: {"name": model_id} for model_id in stated}},
        ))
        listed = {model.id: model.limits.context_window for model in provider.get_model_definitions()}
        wrong += [(provider_id, model_id) for model_id, window in stated.items() if listed.get(model_id) != window]
        checked += len(stated)

    assert checked > 0 and wrong == []


def test_learned_window_never_raises_a_smaller_configured_one(monkeypatch):
    monkeypatch.setattr(
        Provider, "resolve_model", classmethod(lambda cls, _p, _m: _model(32768))
    )
    _learn("custom-vllm", "tb-model", 81920)

    assert Provider.resolve_model_info("custom-vllm", "tb-model")[0] == 32768


def test_reconfigured_model_window_replaces_the_learned_one(monkeypatch):
    configured = {"window": 128000}
    monkeypatch.setattr(
        Provider, "resolve_model",
        classmethod(lambda cls, _p, _m: _model(configured["window"])),
    )
    _learn("custom-vllm", "tb-model", 8192)
    assert Provider.resolve_model_info("custom-vllm", "tb-model")[0] == 8192

    # The server was upgraded and the user set the real window.
    configured["window"] = 131072

    assert Provider.resolve_model_info("custom-vllm", "tb-model")[0] == 131072


def test_model_moved_to_another_endpoint_drops_the_learned_window(monkeypatch):
    monkeypatch.setattr(
        Provider, "resolve_model", classmethod(lambda cls, _p, _m: _model(128000))
    )
    provider = SimpleNamespace(_config=SimpleNamespace(base_url="http://gpu-a:8000/v1"))
    monkeypatch.setitem(Provider._providers, "custom-vllm", provider)
    _learn("custom-vllm", "tb-model", 8192)
    assert Provider.resolve_model_info("custom-vllm", "tb-model")[0] == 8192

    provider._config.base_url = "http://gpu-b:8000/v1"

    assert Provider.resolve_model_info("custom-vllm", "tb-model")[0] == 128000


def test_discovery_reads_vllm_max_model_len():
    model = _normalize_model(
        {"id": "threatbook-model", "object": "model", "max_model_len": 81920},
        "openai",
        set(),
    )

    assert model["context_window"] == 81920
