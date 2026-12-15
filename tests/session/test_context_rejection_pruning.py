"""After a provider refusal, cleanup keeps saved-output paths and frees room."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from flocks.provider import context_limits
from flocks.session.lifecycle.compaction import SessionCompaction
from flocks.session.message import Message, MessageRole, ToolPart, ToolStateCompleted
from flocks.session.session import SessionInfo
from flocks.session.session_loop import LoopCallbacks, LoopContext, SessionLoop

SAVED = "/ws/process/tool-output/tool_1700000000000"


async def _session_with_cut_output(session_id: str, output: str, metadata: dict | None = None):
    user = await Message.create(
        session_id=session_id,
        role=MessageRole.USER,
        content="看看这批告警",
        agent="rex",
        model={"providerID": "custom-vllm", "modelID": "tb-model"},
    )
    assistant = await Message.create(
        session_id=session_id,
        role=MessageRole.ASSISTANT,
        content="",
        parent_id=user.id,
        model_id="tb-model",
        provider_id="custom-vllm",
        finish="tool-calls",
    )
    await Message.store_part(
        session_id,
        assistant.id,
        ToolPart(
            sessionID=session_id,
            messageID=assistant.id,
            callID=f"call_{assistant.id}",
            tool="bash",
            state=ToolStateCompleted(
                input={"command": "cat alerts.log"},
                output=output,
                title="bash",
                metadata=metadata if metadata is not None else {"truncated": True, "output_path": SAVED},
                time={"start": 1, "end": 2},
            ),
        ),
    )
    return user, assistant


async def _tool_output(session_id: str, message_id: str) -> str:
    parts = await Message.parts(message_id, session_id)
    return next(part for part in parts if part.type == "tool").state.output


@pytest.fixture(autouse=True)
def _window_of_128k(monkeypatch):
    """The models here are unknown; size the outputs below against a 128K window."""
    monkeypatch.setattr("flocks.provider.provider.FALLBACK_CONTEXT_WINDOW", 128_000)


@pytest.mark.asyncio
async def test_cutting_an_oversized_output_keeps_its_saved_path():
    session_id = "ses_prune_keeps_path"
    # The tool's own cut ends with the path; a head-only re-cut used to drop it.
    output = "告警详情：主机外连。" * 6000 + f"\n\nFull output saved to: {SAVED}"
    _user, assistant = await _session_with_cut_output(session_id, output)

    count = await SessionCompaction.truncate_oversized_tool_outputs(session_id, 32768)

    kept = await _tool_output(session_id, assistant.id)
    assert count == 1
    assert len(kept) < len(output)
    assert f"Full output saved to: {SAVED}" in kept


@pytest.mark.asyncio
async def test_placeholder_for_a_removed_output_keeps_its_saved_path():
    session_id = "ses_prune_placeholder_path"
    output = "x" * 20000 + f"\n\nFull output saved to: {SAVED}"
    assistants = [
        (await _session_with_cut_output(session_id, output))[1] for _ in range(4)
    ]

    # A 4K window: after each is cut to its share, four of them still pass
    # the total tool budget, so the oldest becomes a placeholder.
    await SessionCompaction.truncate_oversized_tool_outputs(session_id, 4096)

    oldest = await _tool_output(session_id, assistants[0].id)
    assert oldest.startswith("[compacted: tool output removed to free context]")
    assert SAVED in oldest


def _ctx(session_id: str) -> LoopContext:
    session = SessionInfo.model_construct(
        id=session_id, projectID="p", directory="/tmp/p", agent="rex",
        provider="custom-vllm", model="tb-model", memory_enabled=False,
    )
    return LoopContext(session=session, provider_id="custom-vllm", model_id="tb-model", agent_name="rex")


@pytest.mark.asyncio
@pytest.mark.parametrize(("compaction", "freed"), [("continue", "compacted"), ("skipped", None), ("stop", None)])
async def test_freeing_room_reports_whether_anything_was_removed(monkeypatch, compaction, freed):
    context_limits.reset()
    session_id = f"ses_free_room_{compaction}"
    user, _assistant = await _session_with_cut_output(session_id, "short output")
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value=compaction),
    )
    published = []

    async def publish(event, payload):
        published.append(event)

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(event_publish_callback=publish), user,
    )

    assert result == freed
    assert ("context.compacted" in published) is (freed == "compacted")


@pytest.mark.asyncio
async def test_cutting_a_json_output_keeps_its_saved_path_inside_the_json():
    session_id = "ses_prune_json_path"
    output = json.dumps(
        {"alerts": [{"id": index, "detail": "告警详情：主机外连。" * 20} for index in range(400)]},
        ensure_ascii=False,
    )
    _user, assistant = await _session_with_cut_output(session_id, output)

    count = await SessionCompaction.truncate_oversized_tool_outputs(session_id, 32768)

    kept = json.loads(await _tool_output(session_id, assistant.id))
    assert count == 1
    assert SAVED in kept["__note__"]


@pytest.mark.asyncio
async def test_placeholders_already_in_place_are_not_counted_again():
    session_id = "ses_prune_placeholders_once"
    placeholder = f"[compacted: tool output removed to free context] Full output saved to: {SAVED}"
    assistants = [
        (await _session_with_cut_output(session_id, placeholder))[1] for _ in range(45)
    ]

    # 45 placeholders pass a 1K window's tool budget; replacing each with
    # itself frees nothing and must not be reported as cleanup.
    count = await SessionCompaction.truncate_oversized_tool_outputs(session_id, 1024)

    assert count == 0
    assert await _tool_output(session_id, assistants[0].id) == placeholder


@pytest.mark.asyncio
async def test_cutting_what_the_runner_already_cuts_frees_nothing(monkeypatch):
    context_limits.reset()
    session_id = "ses_free_room_same_request"
    # Over a tool result's share of the window: the stored copy is cut, but
    # the runner already sent it cut to that share, so the request is the same.
    output = "告警详情：主机外连。" * 6000 + f"\n\nFull output saved to: {SAVED}"
    user, assistant = await _session_with_cut_output(session_id, output)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user,
    )

    assert result is None
    assert len(await _tool_output(session_id, assistant.id)) < len(output)


@pytest.mark.asyncio
async def test_freeing_room_counts_outputs_dropped_for_the_total_budget(monkeypatch):
    context_limits.reset()
    session_id = "ses_free_room_by_total_budget"
    # Four results, each within its share (38400 of the 128000 window), are
    # together over the tool budget (96000): the oldest become placeholders.
    output = "告警详情：主机外连。" * 3000
    users = [(await _session_with_cut_output(session_id, output))[0] for _ in range(4)]
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), users[-1],
    )

    assert result == "resized"


@pytest.mark.asyncio
async def test_freeing_room_counts_the_regular_prune_too(monkeypatch):
    from flocks.session.lifecycle.compaction.pruning import _persist_changed_parts
    from flocks.session.prompt import SessionPrompt

    context_limits.reset()
    session_id = "ses_free_room_by_prune"
    # Within a tool result's share, so only the regular prune can clear it.
    user, assistant = await _session_with_cut_output(session_id, "scan output line\n" * 2000)

    async def prune_expired_output(prune_session_id, policy=None):
        # What SessionCompaction.prune does to an expired tool output.
        parts = await Message.parts(assistant.id, prune_session_id)
        part = next(part for part in parts if part.type == "tool")
        part.state.time["compacted"] = 1
        await _persist_changed_parts(prune_session_id, assistant.id)
        SessionPrompt.invalidate_message_cache({assistant.id})

    monkeypatch.setattr(SessionCompaction, "prune", prune_expired_output)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user,
    )

    # The model gets ~10 tokens instead of ~8500: the retry is worth sending.
    assert result == "resized"


def _learn_window(window):
    from flocks.provider.provider import Provider

    context_limits.record_context_limit(
        "custom-vllm", "tb-model", window,
        basis=Provider.context_limit_basis("custom-vllm", "tb-model"),
    )


@pytest.mark.asyncio
async def test_same_request_against_a_smaller_window_is_not_sent_again(monkeypatch):
    context_limits.reset()
    session_id = "ses_refused_same_request"
    user, _assistant = await _session_with_cut_output(session_id, "short output")
    _learn_window(30000)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )
    # 35000 tokens sized for the default 128000; the server holds 30000. No
    # history to cut and no room for any output limit: it would go out as is.
    # Limits in order: max_completion_tokens, max_tokens, then the same in extra_body.
    refused = {"request_tokens": 35000, "configured_output_limits": [0, 8192, 0, 0], "output_limits": [0, 8192, 0, 0], "thinking_budget": None, "context_window": 128000}

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user, refused,
    )

    assert result is None


@pytest.mark.asyncio
async def test_request_that_fits_with_a_smaller_output_limit_is_sent_again(monkeypatch):
    context_limits.reset()
    session_id = "ses_refused_output_limit"
    user, _assistant = await _session_with_cut_output(session_id, "short output")
    _learn_window(81920)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )
    # vLLM counts prompt plus output: 70000 + 16000 passes 81920, 70000 + 7824 fits.
    refused = {"request_tokens": 70000, "configured_output_limits": [0, 16000, 0, 0], "output_limits": [0, 16000, 0, 0], "thinking_budget": None, "context_window": 128000}

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user, refused,
    )

    assert result == "resized"


@pytest.mark.asyncio
async def test_limit_the_server_reads_unchanged_means_no_retry(monkeypatch):
    context_limits.reset()
    session_id = "ses_refused_extra_body_limit"
    user, _assistant = await _session_with_cut_output(session_id, "short output")
    _learn_window(81920)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )
    # The top-level 8192 would come down to 824, but extra_body's 512, which
    # the SDK merges over it, stays: the request body would not change.
    refused = {"request_tokens": 70000, "configured_output_limits": [0, 8192, 0, 512], "output_limits": [0, 8192, 0, 512], "thinking_budget": None, "context_window": 128000}

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user, refused,
    )

    assert result is None


@pytest.mark.asyncio
async def test_rebuilt_thinking_budget_that_blocks_the_fit_means_no_retry(monkeypatch):
    context_limits.reset()
    session_id = "ses_refused_thinking_budget"
    user, _assistant = await _session_with_cut_output(session_id, "short output")
    _learn_window(8192)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )
    # Sent with 2500 (thinking already cut to 1250); the next request starts
    # from the configured 8192 and 4096 again, and with 1180 of room thinking
    # cannot keep its 1024 minimum, so 8192 goes out unchanged.
    refused = {"request_tokens": 6500, "configured_output_limits": [0, 8192, 0, 0], "output_limits": [0, 2500, 0, 0], "thinking_budget": 4096, "context_window": 8192}

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user, refused,
    )

    assert result is None


@pytest.mark.asyncio
async def test_history_cut_for_a_window_learned_meanwhile_is_sent_again(monkeypatch):
    context_limits.reset()
    session_id = "ses_refused_window_learned_meanwhile"
    # A 35000-token result went out whole, cut for the 128000 the request was
    # converted with; another session has since learned 30000.
    output = "告警详情：主机外连。" * 3500
    user, _assistant = await _session_with_cut_output(session_id, output)
    _learn_window(30000)
    monkeypatch.setattr(
        "flocks.session.session_loop.run_compaction", AsyncMock(return_value="skipped"),
    )
    refused = {"request_tokens": 40000, "configured_output_limits": [0, 8192, 0, 0], "output_limits": [0, 8192, 0, 0], "thinking_budget": None, "context_window": 128000}

    result = await SessionLoop._free_context_after_rejection(
        _ctx(session_id), LoopCallbacks(), user, refused,
    )

    # Cut to 30000's share the next request is far smaller.
    assert result == "resized"
