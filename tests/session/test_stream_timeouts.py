"""Tests for adaptive LLM stream timeout resolution."""

from types import SimpleNamespace

import pytest

from flocks.session.streaming.timeouts import resolve_llm_stream_timeouts


def _provider(
    *,
    provider_id: str = "openai",
    base_url: str = "https://api.example.com/v1",
    provider_settings: dict | None = None,
    model_settings: dict | None = None,
):
    model = SimpleNamespace(
        id="test-model",
        custom_settings=model_settings or {},
    )
    return SimpleNamespace(
        id=provider_id,
        _base_url=base_url,
        _config=SimpleNamespace(
            base_url=base_url,
            custom_settings=provider_settings or {},
        ),
        get_models=lambda: [model],
    )


def test_cloud_provider_uses_safe_defaults(monkeypatch):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)
    monkeypatch.delenv("FLOCKS_LLM_STREAM_ONGOING_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(_provider(), "test-model")

    assert timeouts.first_chunk_s == 120.0
    assert timeouts.ongoing_chunk_s == 300.0
    assert timeouts.is_local is False


def test_local_provider_gets_long_prefill_budget(monkeypatch):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(
        _provider(base_url="http://127.0.0.1:11434/v1"),
        "test-model",
    )

    assert timeouts.first_chunk_s == 1800.0
    assert timeouts.is_local is True


def test_private_network_endpoint_is_treated_as_local(monkeypatch):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(
        _provider(base_url="http://192.168.1.20:8000/v1"),
        "test-model",
    )

    assert timeouts.first_chunk_s == 1800.0
    assert timeouts.is_local is True


def test_environment_overrides_default(monkeypatch):
    monkeypatch.setenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", "240")
    monkeypatch.setenv("FLOCKS_LLM_STREAM_ONGOING_CHUNK_TIMEOUT_S", "420")

    timeouts = resolve_llm_stream_timeouts(_provider(), "test-model")

    assert timeouts.first_chunk_s == 240.0
    assert timeouts.ongoing_chunk_s == 420.0


def test_provider_config_overrides_environment(monkeypatch):
    monkeypatch.setenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", "240")
    provider = _provider(
        provider_settings={"stream_first_chunk_timeout_s": 360},
    )

    timeouts = resolve_llm_stream_timeouts(provider, "test-model")

    assert timeouts.first_chunk_s == 360.0


def test_model_config_overrides_provider_config(monkeypatch):
    monkeypatch.setenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", "240")
    provider = _provider(
        provider_settings={"stream_first_chunk_timeout_s": 360},
        model_settings={
            "stream_first_chunk_timeout_s": 480,
            "stream_ongoing_chunk_timeout_s": 600,
        },
    )

    timeouts = resolve_llm_stream_timeouts(provider, "test-model")

    assert timeouts.first_chunk_s == 480.0
    assert timeouts.ongoing_chunk_s == 600.0


def test_invalid_overrides_fall_back_to_defaults(monkeypatch):
    monkeypatch.setenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", "invalid")
    provider = _provider(
        provider_settings={"stream_first_chunk_timeout_s": -1},
        model_settings={"stream_first_chunk_timeout_s": 0},
    )

    timeouts = resolve_llm_stream_timeouts(provider, "test-model")

    assert timeouts.first_chunk_s == 120.0


def test_long_prompt_to_remote_endpoint_gets_more_time_for_first_chunk(monkeypatch):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    # 75K prompt tokens at the assumed 500 tokens/s prefill: 120 + 150 s.
    timeouts = resolve_llm_stream_timeouts(_provider(), "test-model", request_tokens=75_000)

    assert timeouts.first_chunk_s == 270.0
    assert timeouts.ongoing_chunk_s == 300.0
    assert timeouts.is_local is False


def test_prompt_scaled_first_chunk_timeout_is_capped(monkeypatch):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(_provider(), "test-model", request_tokens=5_000_000)

    assert timeouts.first_chunk_s == 1800.0


def test_configured_first_chunk_timeout_is_not_scaled(monkeypatch):
    monkeypatch.setenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", "90")

    timeouts = resolve_llm_stream_timeouts(_provider(), "test-model", request_tokens=75_000)

    assert timeouts.first_chunk_s == 90.0


def test_local_endpoint_keeps_its_budget_for_any_prompt(monkeypatch):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(
        _provider(base_url="http://10.0.0.8:8000/v1"), "test-model", request_tokens=75_000,
    )

    assert timeouts.first_chunk_s == 1800.0


@pytest.mark.parametrize(
    "base_url",
    [
        "http://vllm:8000/v1",
        "http://gpu-server:8000/v1",
        "http://llm.lan:8000/v1",
        "http://model.internal/v1",
        "http://ai.corp:8080/v1",
        "http://box.home.arpa/v1",
        "http://100.101.2.3:11434/v1",
        "http://[fd12:3456::1]:8000/v1",
    ],
)
def test_private_network_names_are_treated_as_local(monkeypatch, base_url):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(_provider(base_url=base_url), "test-model")

    assert timeouts.is_local is True
    assert timeouts.first_chunk_s == 1800.0


@pytest.mark.parametrize(
    "base_url",
    [
        "https://llm.threatbook.cn/v1",
        "https://api.example.com/v1",
        "http://8.8.8.8/v1",
        "http://corp.example.com/v1",
    ],
)
def test_public_endpoints_stay_remote(monkeypatch, base_url):
    monkeypatch.delenv("FLOCKS_LLM_STREAM_FIRST_CHUNK_TIMEOUT_S", raising=False)

    timeouts = resolve_llm_stream_timeouts(_provider(base_url=base_url), "test-model")

    assert timeouts.is_local is False
    assert timeouts.first_chunk_s == 120.0
