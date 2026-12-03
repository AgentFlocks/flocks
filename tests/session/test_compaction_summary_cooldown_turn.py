"""A turn whose context is over the threshold while the summary model cools down (BUG-4b1ac481).

A summary call that fails (here the OpenAI SDK's read timeout) puts the
session's summary model in a cooldown.  A turn on a context still over the
compaction threshold used to spend its three compaction attempts on three
identical skips inside that cooldown, then end with ``action="stop"``, no
error and no reply, so the chat route published an empty ``finish="stop"``
completion next to the ``session.error``.

These drive the real ``SessionLoop._run_loop``, ``run_compaction`` and
``SessionCompaction.process``; only storage, the token estimate, the chat
step and the summary provider client are faked.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openai
import pytest

import flocks.session.session_loop as loop_mod
from flocks.provider.provider import Provider
from flocks.session.lifecycle.compaction.compaction import (
    SessionCompaction,
    _get_compaction_history,
    reset_compaction_history,
)
from flocks.session.message import Message
from flocks.session.runner import SessionRunner, StepResult
from flocks.session.session_loop import LoopCallbacks, LoopContext, SessionLoop

WINDOW = 128_000  # 85 % compaction threshold: 108_800 tokens
OVER_THRESHOLD = 108_849  # the incident's estimate
SUMMARY = (
    "## Decisions\n- keep going\n## Current Task\n- answer the question\n"
    "## Open TODOs\n- none\n## Key Files & Identifiers\n- none\n"
)


@pytest.fixture(autouse=True)
def _fresh_compaction_history():
    reset_compaction_history()
    yield
    reset_compaction_history()


def _sdk_read_timeout() -> openai.APITimeoutError:
    return openai.APITimeoutError(
        request=httpx.Request("POST", "http://upstream.invalid/v1/chat/completions"),
    )


class _SummaryClient:
    """The summary provider: each call takes the next outcome."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def chat(self, model_id, messages, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return SimpleNamespace(content=outcome)


def _loop_msg(msg_id: str, role: str, *, finish=None, tokens=None):
    msg = MagicMock()
    msg.id = msg_id
    msg.role = role
    msg.finish = finish
    msg.summary = False
    msg.tokens = tokens
    msg.parentID = None
    msg.time = SimpleNamespace(created=1_000)
    return msg


def _usage(prompt_size):
    return {"input": prompt_size, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}


async def _run_turn(session_id, *, client, context, prune=None, archive=None, messages=None, chat_step=None):
    """One turn on a context of ``context["tokens"]`` (over the threshold)."""
    session = SimpleNamespace(
        id=session_id, agent="rex", directory="/tmp", memory_enabled=False, project_id="proj",
    )
    ctx = LoopContext(session=session, provider_id="test-provider", model_id="test-model", agent_name="rex")
    if messages is None:
        messages = [
            _loop_msg("msg_u", "user"),
            _loop_msg("msg_a", "assistant", finish="tool-calls", tokens=_usage(OVER_THRESHOLD)),
        ]
    ctx.session_ctx = SimpleNamespace(get_messages=AsyncMock(return_value=messages))
    events = AsyncMock()
    on_error = AsyncMock()
    callbacks = LoopCallbacks(event_publish_callback=events, on_error=on_error)
    if chat_step is None:
        chat_step = AsyncMock(return_value=StepResult(action="stop"))

    async def observed_tokens(*_args, **_kwargs):
        return context["tokens"], 0, 0

    async def list_with_parts(_cls, _session_id):
        return [SimpleNamespace(
            info=SimpleNamespace(id="msg_u", role="user"),
            parts=[SimpleNamespace(type="text", text="请把上一轮的排查结论整理一下。" * 40)],
        )]

    with patch.object(loop_mod.Provider, "resolve_model_info", return_value=(WINDOW, 8_192, None)), \
         patch.object(loop_mod, "estimate_observed_context_tokens", observed_tokens), \
         patch.object(loop_mod.Message, "parts", AsyncMock(return_value=[])), \
         patch.object(loop_mod.SessionPrompt, "estimate_full_context_tokens", AsyncMock(return_value=0)), \
         patch.object(loop_mod, "set_context_state", lambda *a, **k: None), \
         patch.object(SessionLoop, "_track_turn_snapshot", AsyncMock(return_value=None)), \
         patch.object(SessionLoop, "_record_step_patch", AsyncMock(return_value=None)), \
         patch.object(SessionLoop, "_record_turn_diffs", AsyncMock(return_value=None)), \
         patch.object(SessionCompaction, "truncate_oversized_tool_outputs", AsyncMock(return_value=0)), \
         patch.object(SessionCompaction, "prune", AsyncMock(side_effect=prune)), \
         patch.object(SessionCompaction, "_todo_list_text", AsyncMock(return_value="")), \
         patch.object(SessionCompaction, "_dispatch_memory_flush", AsyncMock(return_value=None)), \
         patch.object(SessionCompaction, "_archive_and_write_summary", AsyncMock(side_effect=archive)), \
         patch.object(Provider, "get", classmethod(lambda _cls, _provider_id: client)), \
         patch.object(Provider, "apply_config", AsyncMock(return_value=None)), \
         patch.object(Message, "list_with_parts", classmethod(list_with_parts)), \
         patch.object(SessionRunner, "_process_step", chat_step):
        result = await SessionLoop._run_loop(ctx, callbacks)

    published = [(c.args[0], c.args[1]) for c in events.await_args_list]
    return SimpleNamespace(
        result=result,
        ctx=ctx,
        on_error=on_error,
        chat_step=chat_step,
        notices=[data for name, data in published if name == "session.notice"],
    )


@pytest.mark.asyncio
async def test_first_summary_timeout_ends_the_turn_as_an_error_after_one_attempt():
    """The failed call starts the cooldown; the turn ends as an error right away."""
    client = _SummaryClient(_sdk_read_timeout())
    run = await _run_turn("ses_cooldown_first_failure", client=client, context={"tokens": OVER_THRESHOLD})

    assert client.calls == 1
    run.chat_step.assert_not_awaited()
    assert run.ctx.overflow_compaction_attempts == 1
    assert run.result.action == "error"
    assert run.result.last_message is None
    assert "Request timed out." in run.result.error
    assert "before calling the chat model" in run.result.error
    run.on_error.assert_awaited_once_with(run.result.error)
    notice = run.notices[-1]
    assert notice["level"] == "warning"
    assert 55 <= notice["details"]["cooldownRemainingSeconds"] <= 60
    assert "本轮在调用对话模型前停止" in notice["message"]


@pytest.mark.asyncio
async def test_message_sent_during_cooldown_gets_an_error_not_three_skips():
    """Ten seconds into the cooldown: one cleanup attempt, no summary or chat call, an error naming the wait."""
    history = _get_compaction_history("ses_cooldown_followup")
    history.summary_cooldown_until = time.monotonic() + 50
    history.summary_last_error = "Request timed out."
    client = _SummaryClient()

    run = await _run_turn("ses_cooldown_followup", client=client, context={"tokens": OVER_THRESHOLD})

    assert client.calls == 0
    run.chat_step.assert_not_awaited()
    assert run.ctx.overflow_compaction_attempts == 1
    assert run.result.action == "error"
    assert run.result.metadata["stop_reason"] == run.result.error
    assert "Request timed out." in run.result.error
    assert "~50s" in run.result.error or "~49s" in run.result.error
    run.on_error.assert_awaited_once_with(run.result.error)
    assert 49 <= run.notices[-1]["details"]["cooldownRemainingSeconds"] <= 50


@pytest.mark.asyncio
async def test_cleanup_that_gets_under_the_threshold_still_calls_the_chat_model_in_cooldown():
    """Pruning alone can make room: the cooldown then does not stop the turn."""
    history = _get_compaction_history("ses_cooldown_pruned")
    history.summary_cooldown_until = time.monotonic() + 50
    history.summary_last_error = "Request timed out."
    context = {"tokens": OVER_THRESHOLD}

    async def prune(*_args, **_kwargs):
        context["tokens"] = 60_000

    client = _SummaryClient()
    run = await _run_turn("ses_cooldown_pruned", client=client, context=context, prune=prune)

    assert client.calls == 0
    run.chat_step.assert_awaited_once()
    assert run.result.action == "stop"
    assert run.result.error is None
    run.on_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_after_the_cooldown_the_next_turn_summarizes_and_calls_the_chat_model():
    history = _get_compaction_history("ses_cooldown_expired")
    history.summary_cooldown_until = time.monotonic() - 2
    history.summary_last_error = "Request timed out."
    context = {"tokens": OVER_THRESHOLD}

    async def archive(**_kwargs):
        context["tokens"] = 30_000
        return "continue"

    client = _SummaryClient(SUMMARY)
    run = await _run_turn("ses_cooldown_expired", client=client, context=context, archive=archive)

    assert client.calls == 1
    run.chat_step.assert_awaited_once()
    assert run.result.action == "stop"
    run.on_error.assert_not_awaited()
    assert history.summary_cooldown_until == 0.0
    assert history.summary_last_error == ""


@pytest.mark.asyncio
async def test_queued_message_that_cannot_be_compacted_still_hands_back_the_earlier_reply():
    """One message answered, a queued one taken next and no room made for it: the run ends as an
    error and still hands back the finished reply, which a channel delivers from ``last_message``
    (the chat routes give the failure a completion of its own)."""
    history = _get_compaction_history("ses_cooldown_queued")
    history.summary_cooldown_until = time.monotonic() + 50
    history.summary_last_error = "Request timed out."
    messages = [_loop_msg("msg_u1", "user")]
    reply = _loop_msg("msg_a1", "assistant", finish="stop", tokens=_usage(OVER_THRESHOLD))
    reply.parentID = "msg_u1"

    async def answer_then_queue(*_args, **_kwargs):
        messages.extend([reply, _loop_msg("msg_u2", "user")])
        return StepResult(action="stop")

    chat_step = AsyncMock(side_effect=answer_then_queue)
    run = await _run_turn(
        "ses_cooldown_queued", client=_SummaryClient(), context={"tokens": OVER_THRESHOLD},
        messages=messages, chat_step=chat_step,
    )

    chat_step.assert_awaited_once()
    assert run.result.action == "error"
    assert "Retry in" in run.result.error
    assert run.result.last_message is reply


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, error", [
    ("stop", "Compaction failed"),
    (RuntimeError("store unavailable"), "Compaction error: store unavailable"),
])
async def test_failed_pending_compaction_ends_the_turn_as_an_error(outcome, error):
    """A requested compaction that fails ends the turn as an error, not as a normal stop."""
    session = SimpleNamespace(
        id="ses_pending_compaction", agent="rex", directory="/tmp", memory_enabled=False, project_id="proj",
    )
    ctx = LoopContext(session=session, provider_id="test-provider", model_id="test-model", agent_name="rex")
    ctx.session_ctx = SimpleNamespace(get_messages=AsyncMock(return_value=[_loop_msg("msg_u", "user")]))
    on_error = AsyncMock()
    if isinstance(outcome, BaseException):
        run_compaction = AsyncMock(side_effect=outcome)
    else:
        run_compaction = AsyncMock(return_value=outcome)

    with patch.object(loop_mod.Message, "parts", AsyncMock(return_value=[SimpleNamespace(type="compaction", auto=False)])), \
         patch.object(loop_mod.Provider, "resolve_model_info", return_value=(WINDOW, 8_192, None)), \
         patch.object(loop_mod, "run_compaction", run_compaction), \
         patch.object(SessionRunner, "_process_step", AsyncMock(side_effect=AssertionError("no chat call"))):
        result = await SessionLoop._run_loop(ctx, LoopCallbacks(on_error=on_error))

    run_compaction.assert_awaited_once()
    assert result.action == "error"
    assert result.error == error
    on_error.assert_awaited_once_with(error)
