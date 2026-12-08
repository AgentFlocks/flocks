"""Claude Opus 4.7 and later get requests they accept (INC-0DE3D05E).

Every Anthropic call without extended thinking used to carry
``temperature=0.7``, and the model test (and workflow nodes) run without
thinking, so Claude Opus 4.7 / 4.8 and the whole 5.x family failed with 400
"`temperature` is deprecated for this model.".  Sessions with reasoning on
sent ``thinking={"type": "enabled", "budget_tokens": N}``, which the same
models refuse in favour of ``{"type": "adaptive"}``.  Claude 4.6 and older,
and non-Claude models behind Anthropic-compatible endpoints, keep their
requests.
"""

from types import SimpleNamespace

import pytest

from flocks.provider import options as provider_options
from flocks.provider.claude_models import is_claude_4_7_or_later
from flocks.provider.provider import ChatMessage
from flocks.provider.sdk.anthropic import AnthropicProvider

NEW_SURFACE_MODELS = [
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-sonnet-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    "claude-fable-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-2",
    "claude-mythos-preview",
    "Claude-Opus-5-5",
    "anthropic.claude-opus-4-7",
    "global.anthropic.claude-fable-5-2",
    "anthropic/claude-opus-4.7",
    "openrouter/anthropic/claude-sonnet-5-5",
    "claude-opus-4-7@default",
]

OLD_SURFACE_CLAUDE_MODELS = [
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
    "claude-haiku-4-5-20251001",
    "claude-sonnet-4-5-20250929",
    "claude-opus-4-1-20250805",
    "claude-sonnet-4-20250514",
    "claude-opus-4-0",
    "claude-3-5-sonnet-20241022",
    "claude-3-7-sonnet-latest",
    "claude-3-opus-20240229",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "claude-opus-4-5@20251101",
    "anthropic/claude-sonnet-4.5",
]

NON_CLAUDE_MODELS = [
    "kimi-k2-0905-preview",
    "deepseek-chat",
    "glm-4.6",
    "MiniMax-M2",
    "",
    # A gateway namespace that looks like a Claude name is not the model.
    "claude-gateway-5/kimi-k2-0905-preview",
]


class TestModelIdParsing:
    @pytest.mark.parametrize("model_id", NEW_SURFACE_MODELS)
    def test_claude_4_7_and_later(self, model_id):
        assert is_claude_4_7_or_later(model_id) is True

    @pytest.mark.parametrize("model_id", OLD_SURFACE_CLAUDE_MODELS + NON_CLAUDE_MODELS)
    def test_older_claude_and_other_models(self, model_id):
        assert is_claude_4_7_or_later(model_id) is False

    @pytest.mark.parametrize("model_id", [None, 42, "claude", "claude-2.1", "my-claude-proxy"])
    def test_unreadable_ids_keep_todays_requests(self, model_id):
        assert is_claude_4_7_or_later(model_id) is False


def _provider_recording(sent: list) -> AnthropicProvider:
    """An Anthropic provider whose client records the request instead of sending it."""

    async def create(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            id="msg_1",
            model=kwargs["model"],
            content=[SimpleNamespace(type="text", text="Paris")],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=12, output_tokens=1),
        )

    class _Stream:
        def __init__(self, **kwargs):
            sent.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def __aiter__(self):
            async def gen():
                yield SimpleNamespace(type="message_stop")

            return gen()

    messages = SimpleNamespace(create=create, stream=lambda **kw: _Stream(**kw))
    provider = AnthropicProvider()
    provider._client = SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages))
    return provider


_QUESTION = [ChatMessage(role="user", content="What is the capital of France?")]


class TestAnthropicSamplingParams:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("model_id", ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
                                          "claude-fable-5-2", "claude-opus-4-7"])
    async def test_model_test_call_sends_no_temperature(self, model_id):
        """The provider test page calls chat(model, messages, max_tokens=20)."""
        sent: list = []
        response = await _provider_recording(sent).chat(model_id, _QUESTION, max_tokens=20)
        assert response.content == "Paris"
        assert "temperature" not in sent[0]
        assert sent[0]["max_tokens"] == 20

    @pytest.mark.asyncio
    async def test_explicit_temperature_is_dropped_for_new_models(self):
        """Workflow nodes pass temperature=0.2; these models refuse any value."""
        sent: list = []
        await _provider_recording(sent).chat("claude-opus-5-5", _QUESTION, temperature=0.2)
        assert "temperature" not in sent[0]

    @pytest.mark.asyncio
    async def test_stream_sends_no_temperature(self):
        sent: list = []
        chunks = [c async for c in _provider_recording(sent).chat_stream("claude-sonnet-5-5", _QUESTION)]
        assert chunks
        assert "temperature" not in sent[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model_id", ["claude-sonnet-4-6", "claude-opus-4-6", "claude-sonnet-4-20250514",
                                          "kimi-k2-0905-preview"])
    async def test_older_and_compatible_models_keep_temperature(self, model_id):
        sent: list = []
        provider = _provider_recording(sent)
        await provider.chat(model_id, _QUESTION)
        await provider.chat(model_id, _QUESTION, temperature=0.2)
        [_ async for _ in provider.chat_stream(model_id, _QUESTION)]
        assert [request["temperature"] for request in sent] == [0.7, 0.2, 0.7]

    @pytest.mark.asyncio
    async def test_thinking_requests_stay_without_temperature(self):
        sent: list = []
        thinking = {"type": "adaptive", "display": "summarized"}
        await _provider_recording(sent).chat("claude-opus-5-5", _QUESTION, thinking=thinking, max_tokens=64000)
        assert sent[0]["thinking"] == thinking
        assert sent[0]["max_tokens"] == 64000
        assert "temperature" not in sent[0]


class TestAnthropicThinkingOptions:
    """Sessions build Anthropic thinking in build_provider_options."""

    @pytest.mark.parametrize("model_id", ["claude-opus-5-5", "claude-sonnet-5", "claude-haiku-5-5",
                                          "claude-fable-5-2", "claude-opus-4-7"])
    def test_new_models_get_adaptive_thinking(self, model_id):
        options = provider_options.build_provider_options(
            "anthropic", model_id, reasoning_enabled=True, resolve_max_tokens=False,
        )
        assert options["thinking"] == {"type": "adaptive", "display": "summarized"}
        assert options["max_tokens"] > 0

    def test_default_session_path_reaches_adaptive_thinking(self):
        """No explicit switch: reasoning is on by default for Anthropic models."""
        options = provider_options.build_provider_options(
            "anthropic", "claude-opus-5-5", resolve_max_tokens=False,
        )
        assert options["thinking"] == {"type": "adaptive", "display": "summarized"}

    @pytest.mark.parametrize("model_id", ["claude-sonnet-4-6", "claude-opus-4-6", "claude-sonnet-4-20250514"])
    def test_older_models_keep_budgeted_thinking(self, model_id):
        options = provider_options.build_provider_options(
            "anthropic", model_id, reasoning_enabled=True, resolve_max_tokens=False,
        )
        assert options["thinking"]["type"] == "enabled"
        assert options["thinking"]["budget_tokens"] > 0

    def test_reasoning_off_sends_no_thinking(self):
        options = provider_options.build_provider_options(
            "anthropic", "claude-opus-5-5", reasoning_enabled=False, resolve_max_tokens=False,
        )
        assert "thinking" not in options

    def test_vertex_claude_gets_adaptive_thinking(self):
        options = provider_options.build_provider_options(
            "google-vertex-anthropic", "claude-opus-4-7", reasoning_enabled=True, resolve_max_tokens=False,
        )
        assert options["thinking"] == {"type": "adaptive", "display": "summarized"}
