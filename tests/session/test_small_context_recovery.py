"""Small-context models: a "prompt too long" rejection, an unparseable text tool
call and a limit that no longer fits must not end the turn."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from flocks.provider import context_limits
from flocks.session.message import Message, MessageRole
from flocks.session.runner import SessionRunner, StepResult
from flocks.session.session import SessionInfo
from flocks.session.session_loop import (
    MAX_CONTEXT_OVERFLOW_RECOVERIES,
    MAX_TEXT_TOOL_CALL_RECOVERIES,
    LoopCallbacks,
    LoopContext,
    SessionLoop,
)
from flocks.session.streaming.stream_processor import TextToolCallError

VLLM_REJECTION = (
    "Error code: 400 - {'object': 'error', 'message': \"This model's maximum context "
    "length is 81920 tokens. However, you requested 82957 tokens (74765 in the "
    "messages, 8192 in the completion). Please reduce the length of the messages or "
    "completion.\", 'type': 'BadRequestError', 'param': None, 'code': 400}"
)


@pytest.fixture(autouse=True)
def _reset_learned_limits():
    context_limits.reset()
    yield
    context_limits.reset()


def _session() -> SessionInfo:
    return SessionInfo.model_construct(
        id="ses_small_ctx",
        projectID="project",
        directory="/tmp/project",
        agent="rex",
        provider="custom-vllm",
        model="tb-model",
        memory_enabled=False,
    )


def _ctx() -> LoopContext:
    return LoopContext(
        session=_session(),
        provider_id="custom-vllm",
        model_id="tb-model",
        agent_name="rex",
    )


class _BadRequest(Exception):
    status_code = 400


def _learned():
    from flocks.provider.provider import Provider

    return context_limits.learned_context_limit(
        "custom-vllm",
        "tb-model",
        basis=Provider.context_limit_basis("custom-vllm", "tb-model"),
    )


def _patch_runner_step(monkeypatch, call_llm):
    """Run SessionRunner._process_step with the model call replaced."""
    provider = MagicMock()
    provider.is_configured.return_value = True
    created = []

    async def create_message(**kwargs):
        created.append(kwargs)
        return SimpleNamespace(id=f"msg_created_{len(created)}")

    monkeypatch.setattr(
        "flocks.session.runner.Agent.get",
        AsyncMock(return_value=SimpleNamespace(
            name="rex", steps=None, mode="primary", prompt="", tools=[],
        )),
    )
    monkeypatch.setattr("flocks.session.runner.Provider.get", lambda _provider_id: provider)
    monkeypatch.setattr("flocks.session.runner.Provider.apply_config", AsyncMock())
    monkeypatch.setattr(
        "flocks.session.runner.SessionPrompt.build_system_prompts",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(SessionRunner, "_build_callable_tool_schema", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        SessionRunner,
        "_to_chat_messages",
        AsyncMock(return_value=[SimpleNamespace(role="user", content="hello")]),
    )
    monkeypatch.setattr(Message, "get_text_content", AsyncMock(return_value="hello"))
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(Message, "create", lambda **kwargs: create_message(**kwargs))
    delete = AsyncMock(return_value=True)
    update = AsyncMock()
    monkeypatch.setattr(Message, "delete", delete)
    monkeypatch.setattr(Message, "update", update)
    monkeypatch.setattr(SessionRunner, "_call_llm", call_llm)
    monkeypatch.setattr("flocks.session.runner.SessionRetry.sleep", AsyncMock())
    return created, delete, update


def _last_user(**fields):
    return SimpleNamespace(
        id="msg_user",
        role=MessageRole.USER,
        agent="rex",
        model={"providerID": "custom-vllm", "modelID": "tb-model"},
        provider="custom-vllm",
        **fields,
    )


@pytest.mark.asyncio
async def test_overflow_rejection_learns_window_and_hands_back_for_compaction(monkeypatch):
    calls = []

    async def call_llm(runner, *_args, **_kwargs):
        calls.append(runner)
        raise _BadRequest(VLLM_REJECTION)

    created, delete, update = _patch_runner_step(monkeypatch, call_llm)
    events = []

    async def publish(event, payload):
        events.append((event, payload))

    ctx = _ctx()
    user = _last_user()
    result = await SessionLoop._process_step_with_failover(
        ctx, LoopCallbacks(event_publish_callback=publish), [user], user,
    )

    assert result.context_overflow_recovery is True
    assert result.context_window == 81920
    assert result.error is None
    assert len(calls) == 1  # a 400 is not retried as it is
    assert _learned() == 81920
    # The empty attempt is removed instead of left as an error card.
    delete.assert_awaited_once_with("ses_small_ctx", "msg_created_1")
    assert ("message.removed", {"sessionID": "ses_small_ctx", "messageID": "msg_created_1"}) in events
    assert not any(call.kwargs.get("finish") == "error" for call in update.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(("refusal", "status", "configured", "learned"), [
    # Zhipu names no window: the refused request bounds the fallback.
    ("Prompt exceeds max length", 400, None, 190_000 + 8_192),
    ("Prompt exceeds max length", 400, 1_000_000, 190_000 + 8_192),  # as large, so it is bounded too
    ("Prompt exceeds max length", 400, 200_000, None),
    # Bytes, not tokens.
    ("Prompt exceeds max length", 413, None, None),
    ("Request Entity Too Large", 400, None, None),
])
async def test_overflow_rejection_without_a_window_bounds_one_as_large_as_the_fallback(
    monkeypatch, refusal, status, configured, learned,
):
    from flocks.provider.provider import Provider

    if configured:
        monkeypatch.setattr(Provider, "resolve_model", classmethod(
            lambda cls, _p, _m: SimpleNamespace(
                capabilities=SimpleNamespace(context_window=configured, max_tokens=8_192), limits=None,
            ),
        ))

    async def call_llm(runner, *_args, **_kwargs):
        runner._sent_request = {"request_tokens": 190_000, "counted_in_full": True, "output_limits": [8_192]}
        error = _BadRequest(refusal)
        error.status_code = status
        raise error

    _patch_runner_step(monkeypatch, call_llm)
    user = _last_user()
    result = await SessionLoop._process_step_with_failover(_ctx(), LoopCallbacks(), [user], user)

    assert result.context_overflow_recovery is True
    assert result.context_window is None  # what the user is told: no window was named
    assert _learned() == learned


@pytest.mark.parametrize(("content", "uncounted"), [
    ("text", False),
    ([{"type": "text", "text": "a"}], False),
    ([{"type": "text", "text": "a"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}], True),
])
def test_images_keep_a_refusal_from_bounding_the_window(content, uncounted):
    assert SessionRunner._has_uncounted_content([{"role": "user", "content": content}]) is uncounted


@pytest.mark.asyncio
async def test_overflow_rejection_after_recoveries_reports_the_error(monkeypatch):
    async def call_llm(_runner, *_args, **_kwargs):
        raise _BadRequest(VLLM_REJECTION)

    _created, delete, update = _patch_runner_step(monkeypatch, call_llm)
    ctx = _ctx()
    ctx.context_overflow_recoveries = MAX_CONTEXT_OVERFLOW_RECOVERIES
    user = _last_user()

    result = await SessionLoop._process_step_with_failover(ctx, LoopCallbacks(), [user], user)

    assert result.context_overflow_recovery is False
    assert result.action == "stop"
    assert "maximum context length is 81920" in result.error
    delete.assert_not_awaited()
    assert any(call.kwargs.get("finish") == "error" for call in update.await_args_list)
    # The window is still learned, so the rest of the session is sized right.
    assert _learned() == 81920


@pytest.mark.asyncio
async def test_overflow_rejection_is_reported_when_the_empty_attempt_cannot_be_removed(monkeypatch):
    async def call_llm(_runner, *_args, **_kwargs):
        raise _BadRequest(VLLM_REJECTION)

    _created, delete, _update = _patch_runner_step(monkeypatch, call_llm)
    delete.return_value = False
    user = _last_user()

    result = await SessionLoop._process_step_with_failover(_ctx(), LoopCallbacks(), [user], user)

    assert result.context_overflow_recovery is False
    assert "maximum context length" in result.error


@pytest.mark.asyncio
async def test_unparseable_text_tool_call_asks_the_model_to_resend(monkeypatch):
    async def call_llm(_runner, *_args, **_kwargs):
        error = TextToolCallError("模型返回了不完整或无效的 DSML 工具调用，本段调用未执行。", kind="malformed")
        error.finish_reason = "length"
        error.output_limit = 8192
        raise error

    created, _delete, update = _patch_runner_step(monkeypatch, call_llm)
    user = _last_user()

    result = await SessionLoop._process_step_with_failover(_ctx(), LoopCallbacks(), [user], user)

    assert result.text_tool_call_recovery is True
    assert result.action == "continue"
    assert result.error is None
    # The reply ends normally; a hidden user message tells the model what failed.
    assert update.await_args_list[-1].kwargs == {"finish": "stop"}
    retry = created[-1]
    assert retry["role"] == MessageRole.USER
    assert retry["synthetic"] is True
    assert retry["part_metadata"]["textToolCallRetry"] is True
    assert "NOT executed" in retry["content"]
    assert "cut off by the output limit (8192 tokens)" in retry["content"]
    assert "split it into several smaller calls" in retry["content"]


@pytest.mark.asyncio
async def test_unparseable_text_tool_call_after_recoveries_reports_the_error(monkeypatch):
    async def call_llm(_runner, *_args, **_kwargs):
        raise TextToolCallError("模型将 DSML 工具调用写入了 reasoning，调用未执行。", kind="reasoning")

    created, _delete, update = _patch_runner_step(monkeypatch, call_llm)
    ctx = _ctx()
    ctx.text_tool_call_recoveries = MAX_TEXT_TOOL_CALL_RECOVERIES
    user = _last_user()

    result = await SessionLoop._process_step_with_failover(ctx, LoopCallbacks(), [user], user)

    assert result.text_tool_call_recovery is False
    assert "DSML" in result.error
    assert not any(kwargs.get("synthetic") for kwargs in created)
    assert any(call.kwargs.get("finish") == "error" for call in update.await_args_list)


def test_reasoning_retry_prompt_names_the_reasoning_channel():
    prompt = SessionRunner._text_tool_call_retry_prompt(
        TextToolCallError("x", kind="reasoning")
    )
    assert "inside its reasoning" in prompt
    assert "cut off" not in prompt


def _loop_messages(ctx, user):
    final = SimpleNamespace(
        id="msg_final", role=MessageRole.ASSISTANT, parentID=user.id, finish="error",
    )
    ctx.session_ctx = SimpleNamespace(
        get_messages=AsyncMock(side_effect=lambda: [user])
    )
    return final


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flag", "attr", "maximum", "notice", "kind"),
    [
        (
            "context_overflow_recovery", "_context_overflow_recovery",
            MAX_CONTEXT_OVERFLOW_RECOVERIES, "81920", "context-overflow-retry",
        ),
        (
            "text_tool_call_recovery", "_text_tool_call_recovery",
            MAX_TEXT_TOOL_CALL_RECOVERIES, "工具调用", "text-tool-call-retry",
        ),
    ],
)
async def test_loop_runs_the_step_again_until_the_recovery_budget_is_spent(
    monkeypatch, flag, attr, maximum, notice, kind,
):
    ctx = _ctx()
    user = _last_user()
    _loop_messages(ctx, user)
    allowed = []

    async def process_step(runner, _messages, _last_user):
        allowed.append(getattr(runner, attr))
        if len(allowed) <= maximum:
            return StepResult(
                action="continue" if flag == "text_tool_call_recovery" else "stop",
                context_window=81920 if flag == "context_overflow_recovery" else None,
                **{flag: True},
            )
        return StepResult(action="stop", error="still failing")

    monkeypatch.setattr(SessionRunner, "_process_step", process_step)
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        "flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock()
    )
    free = AsyncMock(return_value="compacted")
    monkeypatch.setattr(SessionLoop, "_free_context_after_rejection", free)
    published = []

    async def publish(event, payload):
        published.append((event, payload))

    result = await SessionLoop._run_loop(
        ctx, LoopCallbacks(on_error=AsyncMock(), event_publish_callback=publish),
    )

    assert allowed == [True] * maximum + [False]
    assert result.error == "still failing"
    notices = [payload for event, payload in published if event == "session.notice"]
    assert len(notices) == maximum
    assert all(notice in payload["message"] for payload in notices)
    assert all(payload["kind"] == kind for payload in notices)
    if flag == "context_overflow_recovery":
        assert all(payload["details"]["contextWindow"] == 81920 for payload in notices)
        # Room is made right after each refusal, before the step runs again.
        assert free.await_count == maximum


@pytest.mark.asyncio
async def test_a_step_that_gets_through_restores_the_recovery_budget(monkeypatch):
    ctx = _ctx()
    user = _last_user()
    _loop_messages(ctx, user)
    allowed = []
    results = [
        StepResult(action="stop", context_overflow_recovery=True, context_window=81920),
        StepResult(action="stop", context_overflow_recovery=True, context_window=81920),
        StepResult(action="continue"),
        StepResult(action="stop", context_overflow_recovery=True, context_window=81920),
        StepResult(action="stop", error="done"),
    ]

    async def process_step(runner, _messages, _last_user):
        allowed.append(runner._context_overflow_recovery)
        return results[len(allowed) - 1]

    monkeypatch.setattr(SessionRunner, "_process_step", process_step)
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        SessionLoop, "_detect_queued_user_message", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock()
    )
    monkeypatch.setattr(
        SessionLoop, "_free_context_after_rejection", AsyncMock(return_value="compacted")
    )

    await SessionLoop._run_loop(ctx, LoopCallbacks(on_error=AsyncMock()))

    assert allowed == [True, True, False, True, True]


def _runner(monkeypatch, window=81920):
    monkeypatch.setattr(
        "flocks.session.runner.Provider.resolve_model_info",
        lambda _provider_id, _model_id: (window, 8192, None),
    )
    return SessionRunner(session=_session(), provider_id="custom-vllm", model_id="tb-model")


def test_output_limit_is_lowered_to_what_the_window_leaves(monkeypatch):
    runner = _runner(monkeypatch)
    options = {"max_tokens": 8192}

    runner._fit_output_limit_to_context(options, 70000)

    # 81920 - 70000 - 5% margin (4096)
    assert options["max_tokens"] == 7824


def test_output_limit_that_fits_is_left_alone(monkeypatch):
    runner = _runner(monkeypatch)
    options = {"max_tokens": 8192}

    runner._fit_output_limit_to_context(options, 60000)

    assert options == {"max_tokens": 8192}


def test_output_limit_without_useful_room_is_left_for_the_provider(monkeypatch):
    runner = _runner(monkeypatch)
    options = {"max_tokens": 8192}

    # 81920 - 77700 - 4096 leaves 124 tokens, too few for an answer.
    runner._fit_output_limit_to_context(options, 77700)

    assert options == {"max_tokens": 8192}


def test_output_limit_with_a_little_room_is_fitted_to_it(monkeypatch):
    runner = _runner(monkeypatch, window=8192)
    options = {"max_tokens": 8192}

    runner._fit_output_limit_to_context(options, 6900)

    # 8192 - 6900 - 512 margin: a short answer still fits, the full limit never did.
    assert options == {"max_tokens": 780}


def test_output_limit_in_extra_body_is_fitted_too(monkeypatch):
    runner = _runner(monkeypatch)
    options = {"max_tokens": 8192, "extra_body": {"max_completion_tokens": 16000}}

    runner._fit_output_limit_to_context(options, 70000)

    # The SDK merges extra_body over the top-level fields.
    assert options == {"max_tokens": 7824, "extra_body": {"max_completion_tokens": 7824}}


def test_fitted_limit_keeps_the_thinking_budget_below_it(monkeypatch):
    runner = _runner(monkeypatch)
    options = {"max_tokens": 16000, "thinking": {"type": "enabled", "budget_tokens": 10000}}

    runner._fit_output_limit_to_context(options, 70000)

    assert options["max_tokens"] == 7824
    assert options["thinking"] == {"type": "enabled", "budget_tokens": 3912}


def test_no_limit_or_no_estimate_changes_nothing(monkeypatch):
    runner = _runner(monkeypatch)
    for options, estimate in (({}, 70000), ({"max_tokens": 8192}, None), ({"max_tokens": True}, 70000)):
        before = dict(options)
        runner._fit_output_limit_to_context(options, estimate)
        assert options == before


def test_classifier_treats_llama_cpp_context_size_as_overflow():
    decision = SessionRunner.classify_failover_error({
        "name": "APIError",
        "data": {
            "statusCode": 400,
            "message": "the request exceeds the available context size, try increasing it",
        },
    })

    assert decision.reason == "context_overflow"
    assert decision.eligible is False


@pytest.mark.asyncio
async def test_resend_request_keeps_a_plan_turn_in_plan_mode(monkeypatch):
    async def call_llm(_runner, *_args, **_kwargs):
        raise TextToolCallError("模型返回了不完整或无效的 DSML 工具调用，本段调用未执行。", kind="malformed")

    created, _delete, _update = _patch_runner_step(monkeypatch, call_llm)
    user = _last_user(executionMode="plan", variant="concise")

    result = await SessionLoop._process_step_with_failover(_ctx(), LoopCallbacks(), [user], user)

    assert result.text_tool_call_recovery is True
    # The next step reads the mode from this message; Build would let the
    # resent write through the Plan gate.
    assert created[-1]["executionMode"] == "plan"
    assert created[-1]["variant"] == "concise"


@pytest.mark.asyncio
async def test_resend_request_records_the_reply_usage(monkeypatch):
    usage = {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500}

    async def call_llm(_runner, *_args, **_kwargs):
        error = TextToolCallError("模型返回了不完整或无效的 DSML 工具调用，本段调用未执行。", kind="malformed")
        error.usage = usage
        raise error

    _created, _delete, update = _patch_runner_step(monkeypatch, call_llm)
    record = AsyncMock()
    monkeypatch.setattr(SessionRunner, "_record_usage_if_available", record)
    user = _last_user()

    await SessionLoop._process_step_with_failover(_ctx(), LoopCallbacks(), [user], user)

    finished = update.await_args_list[-1].kwargs
    assert finished["finish"] == "stop"
    assert finished["tokens"]["output"] == 300
    record.assert_awaited_once()
    assert record.await_args.args[0] is usage


@pytest.mark.asyncio
async def test_refusal_with_nothing_to_free_ends_the_turn_with_an_actionable_error(monkeypatch):
    ctx = _ctx()
    user = _last_user()
    _loop_messages(ctx, user)
    calls = []

    async def process_step(runner, _messages, _last_user):
        calls.append(runner._context_overflow_recovery)
        return StepResult(action="stop", context_overflow_recovery=True, context_window=81920)

    monkeypatch.setattr(SessionRunner, "_process_step", process_step)
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        "flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock()
    )
    monkeypatch.setattr(
        SessionLoop, "_free_context_after_rejection", AsyncMock(return_value=None)
    )
    error_card = AsyncMock()
    monkeypatch.setattr(SessionRunner, "_create_error_assistant_message", error_card)
    monkeypatch.setattr(
        "flocks.agent.registry.Agent.get",
        AsyncMock(return_value=SimpleNamespace(name="rex")),
    )
    published = []

    async def publish(event, payload):
        published.append((event, payload))

    on_error = AsyncMock()
    result = await SessionLoop._run_loop(
        ctx, LoopCallbacks(on_error=on_error, event_publish_callback=publish),
    )

    # The same request is not sent again only to be refused again.
    assert calls == [True]
    assert "81920" in result.error and "缩短" in result.error
    error_card.assert_awaited_once()
    assert error_card.await_args.kwargs["error_dict"]["name"] == "ContextOverflowError"
    on_error.assert_awaited_with(result.error)
    # No "retrying" notice when nothing was retried.
    assert not [payload for event, payload in published if event == "session.notice"]


def test_exhausted_overflow_error_says_what_to_do():
    from flocks.session.runner import context_overflow_message

    message = context_overflow_message(81920, "This model's maximum context length is 81920 tokens")

    assert "81920" in message and "缩短" in message and "模型设置" in message
    assert message.endswith("This model's maximum context length is 81920 tokens")


def test_output_limit_of_a_small_window_is_fitted_below_the_default_floor(monkeypatch):
    runner = _runner(monkeypatch, window=8192)
    options = {"max_tokens": 8192}

    runner._fit_output_limit_to_context(options, 6500)

    # 8192 - 6500 - 512 margin; an eighth of the window (1024) is enough.
    assert options["max_tokens"] == 1180


def test_output_limit_fit_covers_max_completion_tokens(monkeypatch):
    runner = _runner(monkeypatch)
    options = {"max_tokens": 8192, "max_completion_tokens": 16000}

    runner._fit_output_limit_to_context(options, 70000)

    # OpenAI-style adapters send max_completion_tokens when a hook set it.
    assert options == {"max_tokens": 7824, "max_completion_tokens": 7824}


def test_output_limit_is_left_when_thinking_cannot_keep_its_minimum(monkeypatch):
    runner = _runner(monkeypatch, window=8192)
    options = {"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 4096}}

    runner._fit_output_limit_to_context(options, 6500)

    assert options == {"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 4096}}


@pytest.mark.asyncio
async def test_process_dir_is_left_out_for_a_sandboxed_session(monkeypatch):
    runner = _runner(monkeypatch)
    monkeypatch.setattr(
        SessionRunner, "_build_sandbox_prompt", AsyncMock(return_value="## Sandbox Runtime")
    )
    monkeypatch.setattr(SessionRunner, "_build_channel_context_prompt", AsyncMock(return_value=None))
    monkeypatch.setattr(SessionRunner, "_build_device_asset_hint", AsyncMock(return_value=None))
    monkeypatch.setattr(SessionRunner, "_build_tool_catalog_prompt", lambda _self, _agent: None)

    async def keep(_self, source, **_kwargs):
        return source

    monkeypatch.setattr(SessionRunner, "_add_turn_prompt_tail", keep)
    agent = SimpleNamespace(name="rex", prompt_profile="standard")

    sandboxed = await runner._build_turn_prompt_context(
        agent=agent, messages=[], last_user=_last_user(), tools=[],
    )
    monkeypatch.setattr(SessionRunner, "_build_sandbox_prompt", AsyncMock(return_value=None))
    on_host = await runner._build_turn_prompt_context(
        agent=agent, messages=[], last_user=_last_user(), tools=[],
    )

    assert sandboxed.process_dir is None
    assert on_host.process_dir and on_host.process_dir.endswith("ses_small_ctx")


@pytest.mark.asyncio
async def test_goal_continuation_keeps_a_plan_turn_in_plan_mode(monkeypatch):
    from flocks.session.goal import GoalDecision

    ctx = _ctx()
    user = _last_user(executionMode="plan")
    final = SimpleNamespace(
        id="msg_final", role=MessageRole.ASSISTANT, parentID=user.id, finish="stop", error=None,
    )
    loads = []

    async def get_messages():
        loads.append(1)
        return [user] if len(loads) == 1 else [user, final]

    ctx.session_ctx = SimpleNamespace(get_messages=get_messages)
    created = []

    async def create_message(**kwargs):
        created.append(kwargs)
        return SimpleNamespace(id="msg_goal")

    steps = iter([StepResult(action="stop"), StepResult(action="stop", error="end")])

    async def process_step(_runner, _messages, _last_user):
        return next(steps)

    monkeypatch.setattr(SessionRunner, "_process_step", process_step)
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(Message, "create", lambda **kwargs: create_message(**kwargs))
    monkeypatch.setattr(Message, "get_text_content", AsyncMock(return_value="done"))
    monkeypatch.setattr(SessionLoop, "_detect_queued_user_message", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock()
    )
    monkeypatch.setattr(
        "flocks.session.session_loop.GoalManager.evaluate_after_turn",
        AsyncMock(return_value=GoalDecision(
            status="active", verdict="continue", should_continue=True,
            continuation_prompt="keep going", objective="triage",
        )),
    )

    await SessionLoop._run_loop(ctx, LoopCallbacks(on_error=AsyncMock()))

    goal_messages = [kwargs for kwargs in created if kwargs.get("content") == "keep going"]
    assert goal_messages and goal_messages[0]["executionMode"] == "plan"


@pytest.mark.asyncio
async def test_continuation_after_a_queued_plan_message_runs_in_plan_mode(monkeypatch):
    runner = _runner(monkeypatch)
    build_turn = SimpleNamespace(id="msg_build", role=MessageRole.USER, executionMode="build")
    # Sent while the Build turn was still running...
    queued_plan = SimpleNamespace(id="msg_plan", role=MessageRole.USER, executionMode="plan")
    # ...then the Build turn appended its resend request after it.
    resend = SimpleNamespace(id="msg_resend", role=MessageRole.USER, executionMode="build")

    async def parts(message_id, _session_id):
        marker = {"textToolCallRetry": True} if message_id == "msg_resend" else {}
        return [SimpleNamespace(type="text", synthetic=bool(marker), metadata=marker)]

    monkeypatch.setattr(Message, "parts", parts)

    from flocks.session.execution_mode import SessionExecutionMode

    mode = await runner._step_execution_mode(resend, [build_turn, queued_plan, resend])
    assert mode == SessionExecutionMode.PLAN
    # A message the user sent decides for itself.
    assert await runner._step_execution_mode(queued_plan, [build_turn, queued_plan]) == (
        SessionExecutionMode.PLAN
    )


def _refused_step_loop(monkeypatch, ctx, results):
    calls = []

    async def process_step(_runner, _messages, _last_user):
        calls.append(1)
        return results[len(calls) - 1]

    monkeypatch.setattr(SessionRunner, "_process_step", process_step)
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        SessionLoop, "_detect_queued_user_message", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock()
    )
    return calls


@pytest.mark.asyncio
async def test_stop_pressed_as_a_refused_step_ends_frees_nothing(monkeypatch):
    ctx = _ctx()
    _loop_messages(ctx, _last_user())
    calls = _refused_step_loop(monkeypatch, ctx, [
        StepResult(action="stop", context_overflow_recovery=True, context_window=81920),
        StepResult(action="stop", error="should not run"),
    ])
    free = AsyncMock(return_value="compacted")
    monkeypatch.setattr(SessionLoop, "_free_context_after_rejection", free)

    async def stop(_step):
        ctx.signal_abort()

    await SessionLoop._run_loop(ctx, LoopCallbacks(on_error=AsyncMock(), on_step_end=stop))

    free.assert_not_awaited()
    assert calls == [1]


@pytest.mark.asyncio
async def test_stop_during_the_compaction_after_a_refusal_lets_it_finish(monkeypatch):
    import asyncio

    ctx = _ctx()
    _loop_messages(ctx, _last_user())
    calls = _refused_step_loop(monkeypatch, ctx, [
        StepResult(action="stop", context_overflow_recovery=True, context_window=81920),
        StepResult(action="stop", error="should not run"),
    ])
    reached = []

    async def free(_ctx, _callbacks, _last_user, _refused=None):
        reached.append(1)
        ctx.signal_abort()  # the Stop button, while the summary is written
        await asyncio.sleep(0.05)
        # Archiving and the summary are written together; a cancel here
        # would leave archived messages without their summary.
        reached.append(2)
        return "compacted"

    monkeypatch.setattr(SessionLoop, "_free_context_after_rejection", free)

    await asyncio.wait_for(
        SessionLoop._run_loop(ctx, LoopCallbacks(on_error=AsyncMock())), timeout=5,
    )

    assert reached == [1, 2]
    assert calls == [1]  # and nothing is sent after it


@pytest.mark.asyncio
async def test_a_request_resized_to_the_known_window_is_sent_again(monkeypatch):
    ctx = _ctx()
    _loop_messages(ctx, _last_user())
    refused = {"request_tokens": 70000, "configured_output_limits": [0, 16000, 0, 0], "output_limits": [0, 16000, 0, 0], "thinking_budget": None, "context_window": 128000}
    calls = _refused_step_loop(monkeypatch, ctx, [
        StepResult(
            action="stop",
            context_overflow_recovery=True,
            context_window=81920,
            refused_request=refused,
        ),
        StepResult(action="stop", error="done"),
    ])
    free = AsyncMock(return_value="resized")
    monkeypatch.setattr(SessionLoop, "_free_context_after_rejection", free)
    end_turn = AsyncMock()
    monkeypatch.setattr(SessionLoop, "_end_turn_on_context_overflow", end_turn)
    published = []

    async def publish(event, payload):
        published.append((event, payload))

    await SessionLoop._run_loop(
        ctx, LoopCallbacks(on_error=AsyncMock(), event_publish_callback=publish),
    )

    # The output limit is fitted to the window it now knows; nothing to summarise.
    assert calls == [1, 1]
    assert free.await_args.args[3] == refused
    end_turn.assert_not_awaited()
    notice = next(payload for event, payload in published if event == "session.notice")
    assert "缩短请求" in notice["message"] and notice["details"]["compacted"] is False


def _user_message(message_id, mode):
    return SimpleNamespace(id=message_id, role=MessageRole.USER, executionMode=mode)


def _parts_by_message(kinds):
    """Message.parts stand-in: 'user', 'synthetic' or a part metadata dict."""
    async def parts(message_id, _session_id):
        kind = kinds[message_id]
        if kind == "user":
            return [SimpleNamespace(type="text", synthetic=None, metadata=None)]
        if kind == "attachment":
            return [SimpleNamespace(type="file", metadata=None)]
        return [SimpleNamespace(type="text", synthetic=True, metadata=kind)]
    return parts


@pytest.mark.asyncio
async def test_sub_agent_report_after_a_queued_plan_message_runs_in_plan_mode(monkeypatch):
    from flocks.session.execution_mode import SessionExecutionMode

    runner = _runner(monkeypatch)
    messages = [
        _user_message("msg_build", "build"),
        _user_message("msg_plan", "plan"),  # queued while the Build turn ran
        _user_message("msg_resend", "build"),  # that turn's resend request
        _user_message("msg_report", "build"),  # a sub-agent's report, mode copied
    ]
    monkeypatch.setattr(Message, "parts", _parts_by_message({
        "msg_build": "user",
        "msg_plan": "user",
        "msg_resend": {"textToolCallRetry": True},
        "msg_report": {"communication": {"source_type": "agent"}},
    }))

    assert await runner._step_execution_mode(messages[-1], messages) == SessionExecutionMode.PLAN


@pytest.mark.asyncio
async def test_background_task_report_keeps_a_plan_session_in_plan(monkeypatch):
    from flocks.session.execution_mode import SessionExecutionMode

    runner = _runner(monkeypatch)
    # A background result is written without a mode (Build by default).
    messages = [_user_message("msg_plan", "plan"), _user_message("msg_result", "build")]
    monkeypatch.setattr(Message, "parts", _parts_by_message({
        "msg_plan": "attachment",
        "msg_result": {"kind": "background_task_result"},
    }))

    assert await runner._step_execution_mode(messages[-1], messages) == SessionExecutionMode.PLAN


@pytest.mark.asyncio
async def test_approved_plan_switches_the_turn_to_build(monkeypatch):
    from flocks.session.execution_mode import SessionExecutionMode

    runner = _runner(monkeypatch)
    messages = [
        _user_message("msg_plan", "plan"),
        _user_message("msg_approved", "build"),  # plan_exit after the user approved
        _user_message("msg_continue", "build"),  # a compaction follow-up after it
    ]
    monkeypatch.setattr(Message, "parts", _parts_by_message({
        "msg_plan": "user",
        "msg_approved": {"planImplementation": True},
        "msg_continue": {"compactionContinuation": True},
    }))

    assert await runner._step_execution_mode(messages[1], messages) == SessionExecutionMode.BUILD
    assert await runner._step_execution_mode(messages[2], messages) == SessionExecutionMode.BUILD


def test_next_output_limits_match_what_the_runner_sends(monkeypatch):
    from flocks.session.runner import fitted_output_limit, next_output_limits

    runner = _runner(monkeypatch)
    for configured, budget in (
        ({"max_tokens": 8192, "extra_body": {"max_tokens": 512}}, None),
        ({"max_tokens": 16000, "max_completion_tokens": 8192}, None),
        ({"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 4096}}, 4096),
    ):
        options = {**configured, "extra_body": dict(configured.get("extra_body") or {})}
        before = SessionRunner._output_limits(options)
        runner._fit_output_limit_to_context(options, 70000)
        assert next_output_limits(81920, 70000, before, thinking_budget=budget) == (
            SessionRunner._output_limits(options),
            SessionRunner._thinking_budget(options),
        )

    # 81920 - 70000 - 4096 margin
    assert fitted_output_limit(81920, 70000, 8192) == 7824
    assert fitted_output_limit(81920, 60000, 8192) == 8192
    assert fitted_output_limit(30000, 35000, 8192) is None  # no room at all
    # Extended thinking cannot keep its 1024 minimum below 1180.
    assert fitted_output_limit(8192, 6500, 8192, thinking_budget=4096) is None


def test_window_of_a_refusal_belongs_to_the_instance_that_sent_it(monkeypatch):
    from flocks.provider.provider import Provider

    monkeypatch.setattr(
        Provider, "_resolve_configured_model_info",
        classmethod(lambda cls, _p, _m: (128000, 8192, None)),
    )
    old = SimpleNamespace(_config=SimpleNamespace(base_url="http://gpu-a:8000/v1"))
    new = SimpleNamespace(_config=SimpleNamespace(base_url="http://gpu-b:8000/v1"))
    # The provider was deleted and added again while a request waited for a
    # slot; the request still went out from the old instance.
    monkeypatch.setitem(Provider._providers, "custom-vllm", new)
    sent_with = Provider.context_limit_basis("custom-vllm", "tb-model", provider=old)
    context_limits.record_context_limit("custom-vllm", "tb-model", 8192, basis=sent_with)

    assert sent_with[0] == "http://gpu-a:8000/v1"
    assert Provider.resolve_model_info("custom-vllm", "tb-model")[0] == 128000


def test_output_limit_fit_leaves_a_hooks_dict_alone(monkeypatch):
    runner = _runner(monkeypatch)
    shared = {"max_completion_tokens": 16000}
    options = {"max_tokens": 8192, "extra_body": shared}

    runner._fit_output_limit_to_context(options, 70000)

    assert options["extra_body"] == {"max_completion_tokens": 7824}
    # The dict a hook may hand to every request keeps its value.
    assert shared == {"max_completion_tokens": 16000}


@pytest.mark.asyncio
async def test_no_reply_message_with_files_does_not_decide_the_mode(monkeypatch):
    from flocks.session.execution_mode import SessionExecutionMode

    runner = _runner(monkeypatch)
    messages = [
        _user_message("msg_plan", "plan"),
        # Sent with noReply and an attachment, without a mode (Build).
        _user_message("msg_quiet", "build"),
    ]

    async def parts(message_id, _session_id):
        if message_id == "msg_plan":
            return [SimpleNamespace(type="text", synthetic=None, metadata=None)]
        return [
            SimpleNamespace(type="text", synthetic=True, metadata=None),
            SimpleNamespace(type="file", metadata=None),
        ]

    monkeypatch.setattr(Message, "parts", parts)

    assert await runner._step_execution_mode(messages[-1], messages) == SessionExecutionMode.PLAN


def test_compacted_placeholder_drops_a_path_too_long_for_a_tiny_window(monkeypatch):
    from flocks.utils.token_estimate import estimate_tokens

    runner = _runner(monkeypatch)
    long_path = "/工作区/过程文件/" * 70 + "tool_1"
    part = SimpleNamespace(state=SimpleNamespace(
        output="x" * 50000,
        metadata={"output_path": long_path},
        time={"compacted": 1},
        status="completed",
    ))

    small, _cut, placeholder = runner._build_tool_output_text(part, "bash", 1024)
    large, _cut, _placeholder = runner._build_tool_output_text(part, "bash", 128000)

    assert placeholder is True
    assert long_path not in small and estimate_tokens(small) <= 307
    assert long_path in large  # kept wherever it fits


def test_compacted_placeholder_keeps_the_path_only_when_all_of_it_fits(monkeypatch):
    from flocks.utils.token_estimate import estimate_tokens

    runner = _runner(monkeypatch)
    # The path note alone (~146 tokens) is under half the 307-token share,
    # the placeholder with it (~173 + 146) is over the share.
    path = "/工作区/过程文件/" * 18 + "tool_1"
    part = SimpleNamespace(state=SimpleNamespace(
        output="x",
        metadata={"output_path": path, "context_compact_placeholder": "[压缩：" + "告警" * 85 + "]"},
        time={"compacted": 1},
        status="completed",
    ))

    text, _cut, _placeholder = runner._build_tool_output_text(part, "bash", 1024)

    assert path not in text and estimate_tokens(text) <= 307


def test_retry_never_sends_more_output_than_the_refused_request(monkeypatch):
    runner = SessionRunner(
        session=_session(),
        provider_id="custom-vllm",
        model_id="tb-model",
        output_limit_caps=[0, 7824, 0, 0],
    )
    monkeypatch.setattr(
        "flocks.session.runner.Provider.resolve_model_info",
        lambda _provider_id, _model_id: (81920, 8192, None),
    )
    options = {"max_tokens": 16000, "extra_body": {"max_tokens": 16000}}

    # 5000 tokens of history saved: the fit alone would allow 12824 again.
    runner._fit_output_limit_to_context(options, 65000)
    runner._cap_output_limits(options)

    assert options["max_tokens"] == 7824
    assert options["extra_body"]["max_tokens"] == 12824  # no cap for that place


@pytest.mark.asyncio
async def test_loop_holds_retries_to_the_refused_output_limits(monkeypatch):
    ctx = _ctx()
    _loop_messages(ctx, _last_user())
    seen = []
    results = [
        StepResult(
            action="stop",
            context_overflow_recovery=True,
            context_window=81920,
            refused_request={"output_limits": [0, 7824, 0, 0]},
        ),
        StepResult(action="continue"),
        StepResult(action="stop", error="done"),
    ]

    async def process_step(runner, _messages, _last_user):
        seen.append(runner._output_limit_caps)
        return results[len(seen) - 1]

    monkeypatch.setattr(SessionRunner, "_process_step", process_step)
    monkeypatch.setattr(Message, "parts", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        SessionLoop, "_detect_queued_user_message", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock()
    )
    monkeypatch.setattr(
        SessionLoop, "_free_context_after_rejection", AsyncMock(return_value="resized")
    )

    await SessionLoop._run_loop(ctx, LoopCallbacks(on_error=AsyncMock()))

    # The retry is capped; once a step gets through the cap is gone.
    assert seen == [None, [0, 7824, 0, 0], None]


def _capped_runner(monkeypatch, caps, window=81920):
    monkeypatch.setattr(
        "flocks.session.runner.Provider.resolve_model_info",
        lambda _provider_id, _model_id: (window, 8192, None),
    )
    return SessionRunner(
        session=_session(),
        provider_id="custom-vllm",
        model_id="tb-model",
        output_limit_caps=caps,
    )


def test_every_capped_limit_is_held_including_both_in_extra_body(monkeypatch):
    runner = _capped_runner(monkeypatch, [0, 7824, 7824, 7824])
    shared = {"max_completion_tokens": 16000, "max_tokens": 16000}
    options = {"max_tokens": 16000, "extra_body": shared}

    runner._fit_output_limit_to_context(options, 65000)
    runner._cap_output_limits(options)

    assert options["max_tokens"] == 7824
    assert options["extra_body"] == {"max_completion_tokens": 7824, "max_tokens": 7824}
    assert shared == {"max_completion_tokens": 16000, "max_tokens": 16000}


def test_capped_limit_keeps_thinking_below_it(monkeypatch):
    runner = _capped_runner(monkeypatch, [0, 2500, 0, 0])
    options = {"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 4096}}

    runner._fit_output_limit_to_context(options, 60000)  # 8192 fits as configured
    runner._cap_output_limits(options)

    # Anthropic wants 1024 <= budget < max_tokens.
    assert options == {"max_tokens": 2500, "thinking": {"type": "enabled", "budget_tokens": 1250}}

    too_small = _capped_runner(monkeypatch, [0, 1000, 0, 0])
    options = {"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 4096}}
    too_small._cap_output_limits(options)
    assert options == {"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 4096}}


def test_limit_an_adapter_ignores_does_not_lift_the_cap(monkeypatch):
    from flocks.session.runner import capped_output_limits, next_output_limits

    # Anthropic sends only the top-level max_tokens; a hook's extra_body
    # max_tokens of 512 travels unread and must not stop the cap.
    caps = [0, 7824, 0, 512]
    runner = _capped_runner(monkeypatch, caps)
    options = {
        "max_tokens": 16000,
        "extra_body": {"max_tokens": 512},
        "thinking": {"type": "enabled", "budget_tokens": 4096},
    }
    configured = SessionRunner._output_limits(options)

    runner._fit_output_limit_to_context(options, 65000)  # alone: 12824
    runner._cap_output_limits(options)

    assert options["max_tokens"] == 7824
    assert options["extra_body"] == {"max_tokens": 512}
    assert options["thinking"]["budget_tokens"] == 4096  # still below 7824
    # The loop predicts the retry with the same functions.
    assert next_output_limits(
        81920, 65000, configured, thinking_budget=4096, caps=caps,
    ) == ([0, 7824, 0, 512], 4096)
    # A cap below the budget takes the budget down with it.
    assert capped_output_limits([0, 12824, 0, 512], [0, 2500, 0, 512], 4096) == (
        [0, 2500, 0, 512], 1250,
    )
    assert capped_output_limits([0, 1500, 0, 0], [0, 1000, 0, 0], 4096) == ([0, 1500, 0, 0], 4096)


def test_top_level_limit_anthropic_ignores_does_not_lift_the_cap(monkeypatch):
    from flocks.session.runner import capped_output_limits

    # Anthropic sends max_tokens only; a top-level max_completion_tokens of
    # 512 next to it must not count as the limit thinking goes with.
    caps = [512, 7824, 0, 0]
    runner = _capped_runner(monkeypatch, caps)
    options = {
        "max_completion_tokens": 512,
        "max_tokens": 16000,
        "thinking": {"type": "enabled", "budget_tokens": 4096},
    }

    runner._fit_output_limit_to_context(options, 65000)  # alone: 12824
    runner._cap_output_limits(options)

    assert options["max_tokens"] == 7824
    assert options["max_completion_tokens"] == 512
    assert options["thinking"]["budget_tokens"] == 4096
    assert capped_output_limits([512, 12824, 0, 0], [512, 2500, 0, 0], 4096) == (
        [512, 2500, 0, 0], 1250,
    )
