"""The reasoning effort picked in the chat composer reaches the model call.

The web UI sends the level with each message (the user message's ``variant``);
every step of that turn sends it, including the steps after a message the
system appends (a resend request, a compaction or goal follow-up, a report).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import flocks.session.runner as runner_mod
from flocks.config.config import Config
from flocks.provider.provider import ChatMessage
from flocks.session.message import Message, MessageRole
from flocks.session.runner import SessionRunner, StepResult
from flocks.session.session import SessionInfo
from flocks.session.session_loop import LoopCallbacks, LoopContext, SessionLoop


def _session() -> SessionInfo:
    return SessionInfo.model_construct(
        id="ses_turn_effort",
        projectID="project",
        directory="/tmp/project",
        agent="rex",
        provider="openai",
        model="gpt-5.4",
        memory_enabled=False,
    )


def _user(message_id: str, variant=None, mode: str = "build"):
    return SimpleNamespace(
        id=message_id,
        role=MessageRole.USER,
        agent="rex",
        model={"providerID": "openai", "modelID": "gpt-5.4"},
        provider="openai",
        executionMode=mode,
        variant=variant,
    )


def _parts(kinds):
    """Message.parts stand-in: 'user' for text the user wrote, else the synthetic text's metadata."""
    async def parts(message_id, _session_id):
        kind = kinds.get(message_id)
        if kind is None:  # the assistant reply
            return []
        if kind == "user":
            return [SimpleNamespace(type="text", synthetic=None, metadata=None)]
        return [SimpleNamespace(type="text", synthetic=True, metadata=kind)]
    return parts


def _step_choice(monkeypatch, kinds):
    """Run SessionRunner._process_step; the model call records the turn's choice."""
    seen = []
    provider = MagicMock()
    provider.is_configured.return_value = True

    class _Recorded(Exception):
        pass

    async def call_llm(runner, *_args, **_kwargs):
        seen.append(runner._turn_reasoning_effort)
        raise _Recorded()  # the step ends here: only its choice matters

    monkeypatch.setattr(
        "flocks.session.runner.Agent.get",
        AsyncMock(return_value=SimpleNamespace(name="rex", steps=None, mode="primary", prompt="", tools=[])),
    )
    monkeypatch.setattr("flocks.session.runner.Provider.get", lambda _provider_id: provider)
    monkeypatch.setattr("flocks.session.runner.Provider.apply_config", AsyncMock())
    monkeypatch.setattr("flocks.session.runner.SessionPrompt.build_system_prompts", AsyncMock(return_value=[]))
    monkeypatch.setattr(SessionRunner, "_build_callable_tool_schema", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        SessionRunner, "_to_chat_messages",
        AsyncMock(return_value=[SimpleNamespace(role="user", content="hello")]),
    )
    monkeypatch.setattr(Message, "get_text_content", AsyncMock(return_value="hello"))
    monkeypatch.setattr(Message, "parts", _parts(kinds))
    monkeypatch.setattr(Message, "create", AsyncMock(return_value=SimpleNamespace(id="msg_assistant")))
    monkeypatch.setattr(Message, "update", AsyncMock())
    monkeypatch.setattr(SessionRunner, "_call_llm", call_llm)

    async def run(messages):
        runner = SessionRunner(session=_session(), provider_id="openai", model_id="gpt-5.4")
        await runner._process_step(messages, messages[-1])
        return seen[-1]

    return run


@pytest.mark.asyncio
async def test_a_step_runs_with_the_level_of_the_message_the_user_wrote(monkeypatch):
    run = _step_choice(monkeypatch, {"msg_user": "user"})
    assert await run([_user("msg_user", variant="XHigh")]) == "xhigh"


@pytest.mark.asyncio
async def test_a_message_without_a_level_keeps_the_models_setting(monkeypatch):
    run = _step_choice(monkeypatch, {"msg_user": "user", "msg_other": "user"})
    assert await run([_user("msg_user")]) is None
    assert await run([_user("msg_other", variant="turbo")]) is None


@pytest.mark.asyncio
async def test_steps_after_a_system_message_keep_the_users_level(monkeypatch):
    # The follow-ups the system writes do not carry the level.
    run = _step_choice(monkeypatch, {
        "msg_user": "user",
        "msg_resend": {"textToolCallRetry": True},
        "msg_report": {"kind": "background_task_result"},
    })
    messages = [_user("msg_user", variant="low"), _user("msg_resend"), _user("msg_report")]
    assert await run(messages) == "low"


@pytest.mark.asyncio
async def test_a_message_queued_with_its_own_level_wins_over_the_older_turns(monkeypatch):
    run = _step_choice(monkeypatch, {
        "msg_first": "user",
        "msg_queued": "user",
        "msg_resend": {"textToolCallRetry": True},  # the first turn's, written after the queued one
    })
    messages = [_user("msg_first", variant="low"), _user("msg_queued", variant="max"), _user("msg_resend", variant="low")]
    assert await run(messages) == "max"


@pytest.mark.asyncio
async def test_the_approved_plans_build_turn_keeps_the_plans_level(monkeypatch):
    run = _step_choice(monkeypatch, {
        "msg_plan": "user",
        "msg_approved": {"planImplementation": True},
    })
    messages = [_user("msg_plan", variant="high", mode="plan"), _user("msg_approved", variant="high")]
    assert await run(messages) == "high"


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    config_dir = tmp_path / "home" / ".flocks" / "config"
    config_dir.mkdir(parents=True)
    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(config_dir))
    (config_dir / "flocks.json").write_text(json.dumps({}), encoding="utf-8")
    Config._global_config = None
    Config._cached_config = None
    yield
    Config._global_config = None
    Config._cached_config = None


class _Processor:
    def __init__(self, **_kwargs):
        self.tool_calls = {}
        self._langfuse_generation = None

    async def process_event(self, _event) -> None:
        return None

    def get_text_content(self) -> str:
        return "done"

    def get_reasoning_content(self) -> str:
        return ""

    def get_finish_reason(self):
        return "stop"

    async def drain_parallel_tool_calls(self, *, execute_deferred: bool = True) -> None:
        return None


class _Accumulator:
    def __init__(self, _processor):
        pass

    async def feed_chunk(self, _tool_call) -> None:
        return None

    async def flush_remaining(self, _finish_reason, *, output_limit=None, raised_output_limit=None) -> None:
        return None


async def _sent_request(monkeypatch, turn_reasoning_effort):
    """What the provider is asked to send for gpt-5.4 with this turn's choice."""
    monkeypatch.setattr(runner_mod, "StreamProcessor", _Processor)
    monkeypatch.setattr(runner_mod.HookPipeline, "has_stage_handlers", AsyncMock(return_value=False))
    monkeypatch.setattr(runner_mod.SessionRunner, "_end_observability", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr("flocks.session.streaming.tool_accumulator.ToolCallAccumulator", _Accumulator)
    monkeypatch.setattr(runner_mod.Message, "update", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod, "trace_scope", lambda **kwargs: SimpleNamespace(observation=None))
    monkeypatch.setattr(runner_mod, "generation_scope", lambda **kwargs: SimpleNamespace(observation=None))
    sent = []

    class _Provider:
        def chat_stream(self, **kwargs):
            sent.append(kwargs)

            async def stream():
                yield SimpleNamespace(delta="done", reasoning=None, tool_calls=None,
                                      event_type=None, finish_reason="stop", usage=None)
            return stream()

    runner = SessionRunner(session=_session(), provider_id="openai", model_id="gpt-5.4")
    if turn_reasoning_effort is not None:
        runner._turn_reasoning_effort = turn_reasoning_effort
    result = await runner._call_llm(
        provider=_Provider(), messages=[ChatMessage(role="user", content="hi")],
        tools=[], assistant_msg=SimpleNamespace(id="msg_assistant"),
        agent=SimpleNamespace(name="rex", tools=[]),
    )
    assert result.action == "stop"
    return sent[-1]


@pytest.mark.asyncio
async def test_the_model_call_sends_the_turns_level(isolated_config, monkeypatch):
    assert (await _sent_request(monkeypatch, "low"))["reasoningEffort"] == "low"


@pytest.mark.asyncio
async def test_without_a_choice_the_model_call_sends_the_configured_level(isolated_config, monkeypatch):
    assert (await _sent_request(monkeypatch, None))["reasoningEffort"] == "high"


@pytest.mark.asyncio
async def test_goal_follow_up_carries_the_turns_level(monkeypatch):
    # plan_exit's switch to Build copies the level from the newest user message.
    from flocks.session.goal import GoalDecision

    ctx = LoopContext(session=_session(), provider_id="openai", model_id="gpt-5.4", agent_name="rex")
    user = _user("msg_user", variant="xhigh", mode="plan")
    final = SimpleNamespace(id="msg_final", role=MessageRole.ASSISTANT, parentID=user.id, finish="stop", error=None)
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
    monkeypatch.setattr("flocks.session.lifecycle.title.SessionTitle.ensure_title", AsyncMock())
    monkeypatch.setattr(
        "flocks.session.session_loop.GoalManager.evaluate_after_turn",
        AsyncMock(return_value=GoalDecision(
            status="active", verdict="continue", should_continue=True,
            continuation_prompt="keep going", objective="triage",
        )),
    )

    await SessionLoop._run_loop(ctx, LoopCallbacks(on_error=AsyncMock()))

    follow_ups = [kwargs for kwargs in created if kwargs.get("content") == "keep going"]
    assert follow_ups and follow_ups[0]["variant"] == "xhigh"
