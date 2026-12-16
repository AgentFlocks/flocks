"""Resend / regenerate from a message that compaction archived (INC-966222E6).

Compaction marks old messages as archived and puts a summary behind them; the
model reads the summary and what follows it. The chat still shows the archived
messages, and they can be edited and resent like any other.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import status
from httpx import AsyncClient

from flocks.server.routes import session as session_routes
from flocks.session.features.todo import Todo, TodoInfo
from flocks.session.lifecycle.compaction import compaction
from flocks.session.lifecycle.revert import SessionRevert
from flocks.session.message import Message, MessageRole, PatchPart, ToolPart, ToolStateCompleted
from flocks.session.session_loop import SessionLoop
from flocks.task.background import BackgroundTask, get_background_manager


@pytest.fixture
def replay(monkeypatch: pytest.MonkeyPatch) -> list:
    """Run a replay in the request, without a model; returns what each run would read."""
    runs: list = []

    async def _instance_provide(*, directory, init, fn):
        return await fn()

    async def _runtime(session_id, user_message):
        return {"agent_name": "rex", "provider_id": "openai", "model_id": "gpt-4-turbo-preview"}

    async def _run(session_id, session, user_message, working_directory, runtime=None):
        await SessionRevert.cleanup(session)
        runs.append([await Message.get_text_content(message) for message in await Message.list(session_id)])

    async def _publish(*args, **kwargs):
        return None

    monkeypatch.setattr("flocks.project.instance.Instance.provide", _instance_provide)
    monkeypatch.setattr(session_routes, "_prepare_replay_runtime", _runtime)
    monkeypatch.setattr(session_routes, "_run_existing_user_message", _run)
    monkeypatch.setattr("flocks.server.routes.event.publish_event", _publish)
    scheduled: list = []
    monkeypatch.setattr(session_routes, "_schedule_background_coro", lambda coro, **kwargs: scheduled.append(coro))
    runs.append(scheduled)
    return runs


async def _turn(session_id: str, text: str) -> tuple:
    user = await Message.create(session_id, MessageRole.USER, text, agent="rex")
    reply = await Message.create(
        session_id, MessageRole.ASSISTANT, f"reply to {text}", parent_id=user.id, finish="stop",
    )
    return user, reply


async def _compact(session_id: str, name: str, *, keep: int = 0) -> None:
    """What CompactionProcess leaves behind: all but the last ``keep`` messages archived, then a summary."""
    active = await Message.list(session_id)
    for message in active[: len(active) - keep]:
        await Message.archive(session_id, message.id)
    await Message.create(
        session_id, MessageRole.ASSISTANT, name, parent_id=active[-1].id, summary=True, finish="summary",
    )
    compaction._store_iterative_summary_state(session_id, name, 1)


async def _replay(client: AsyncClient, session_id: str, replay: list, message, text: str | None) -> list:
    """Resend ``message`` as ``text``, or regenerate it with None; returns what the run would read."""
    url = f"/api/session/{session_id}/message/{message.id}"
    if text is None:
        resp = await client.post(f"{url}/regenerate")
    else:
        resp = await client.post(f"{url}/resend", json={"text": text})
    assert resp.status_code == status.HTTP_202_ACCEPTED, resp.text
    [coro] = replay[0]
    replay[0].clear()
    await coro
    return replay[-1]


async def _all_texts(session_id: str) -> list:
    return [
        await Message.get_text_content(message)
        for message in await Message.list(session_id, include_archived=True)
    ]


async def test_resend_of_an_archived_message_drops_what_followed_and_runs_the_new_text(
    client: AsyncClient, session_id: str, replay: list,
) -> None:
    await _turn(session_id, "q1")
    second, _ = await _turn(session_id, "q2")
    await _turn(session_id, "q3")
    await _compact(session_id, "S1")
    await _turn(session_id, "q4")

    read = await _replay(client, session_id, replay, second, "q2 edited")

    assert read == ["q1", "reply to q1", "q2 edited"]
    assert await _all_texts(session_id) == read


async def test_compaction_after_a_replay_does_not_build_on_the_removed_summary(
    client: AsyncClient, session_id: str, replay: list, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, _ = await _turn(session_id, "q1")
    await _compact(session_id, "S1")
    await _replay(client, session_id, replay, first, "q1 edited")
    await Message.create(session_id, MessageRole.ASSISTANT, "new reply", parent_id=first.id, finish="stop")
    # The worker that wrote S1 still has it cached, whichever worker replayed.
    assert compaction._get_iterative_summary_state(session_id) == ("S1", 1)
    asked: list = []

    async def _summarize(*args, previous_summary=None, **kwargs):
        asked.append(previous_summary)
        return "S2"

    provider = SimpleNamespace(is_configured=lambda: True)

    async def _apply_config(*args, **kwargs):
        return None

    monkeypatch.setattr(compaction.summary, "summarize_single_pass", _summarize)
    monkeypatch.setattr("flocks.provider.provider.Provider.get", lambda *args, **kwargs: provider)
    monkeypatch.setattr("flocks.provider.provider.Provider.apply_config", _apply_config)
    await compaction.SessionCompaction.process(
        session_id=session_id, parent_id=first.id, messages=[], model_id="m", provider_id="p", auto=False,
    )

    assert asked == [None]


async def test_replay_in_a_fork_from_before_the_summary_restores_its_history(
    client: AsyncClient, session_id: str, replay: list,
) -> None:
    await _turn(session_id, "q1")
    _, reply = await _turn(session_id, "q2")
    await _turn(session_id, "q3")
    await _compact(session_id, "S1")
    resp = await client.post(f"/api/session/{session_id}/fork", json={"messageID": reply.id})
    assert resp.status_code == status.HTTP_200_OK, resp.text
    fork_id = resp.json()["id"]
    copied = [m for m in await Message.list(fork_id, include_archived=True) if m.role == MessageRole.USER]

    read = await _replay(client, fork_id, replay, copied[1], "q2 edited")

    assert read == ["q1", "reply to q1", "q2 edited"]


async def test_regenerate_of_an_archived_reply_runs_its_question_again(
    client: AsyncClient, session_id: str, replay: list,
) -> None:
    _, reply = await _turn(session_id, "q1")
    await _turn(session_id, "q2")
    await _compact(session_id, "S1")

    assert await _replay(client, session_id, replay, reply, None) == ["q1"]


async def test_replay_between_two_compactions_keeps_the_first_summary(
    client: AsyncClient, session_id: str, replay: list,
) -> None:
    await _turn(session_id, "q1")
    await _compact(session_id, "S1")
    second, _ = await _turn(session_id, "q2")
    await _compact(session_id, "S2")

    # S1 stands for q1, which stays archived; S2 goes with what it summarised.
    assert await _replay(client, session_id, replay, second, "q2 edited") == ["S1", "q2 edited"]
    assert await _all_texts(session_id) == ["q1", "reply to q1", "S1", "q2 edited"]


async def test_resend_of_a_message_compaction_kept_restores_the_history_before_it(
    client: AsyncClient, session_id: str, replay: list,
) -> None:
    await _turn(session_id, "q1")
    second, _ = await _turn(session_id, "q2")
    await _compact(session_id, "S1", keep=2)

    assert await _replay(client, session_id, replay, second, "q2 edited") == ["q1", "reply to q1", "q2 edited"]


async def test_replay_after_the_summary_leaves_the_archive_alone(
    client: AsyncClient, session_id: str, replay: list,
) -> None:
    await _turn(session_id, "q1")
    await _compact(session_id, "S1")
    second, _ = await _turn(session_id, "q2")

    assert await _replay(client, session_id, replay, second, "q2 edited") == ["S1", "q2 edited"]


async def test_resend_of_an_archived_message_undoes_later_file_changes_and_todos(
    client: AsyncClient, session_id: str, replay: list, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, reply = await _turn(session_id, "q1")
    await Message.store_part(session_id, reply.id, PatchPart(
        sessionID=session_id, messageID=reply.id, hash="abc", files=["a.txt"],
    ))
    await Message.store_part(session_id, reply.id, ToolPart(
        sessionID=session_id, messageID=reply.id, callID="c1", tool="todo",
        state=ToolStateCompleted(
            input={}, output="", title="", metadata={"action": "write", "oldTodos": []}, time={"start": 1, "end": 2},
        ),
    ))
    await Todo.update(session_id, [TodoInfo(id="1", content="old plan", status="in_progress", priority="high")])
    await _compact(session_id, "S1")
    reverted: list = []

    async def _track(*args, **kwargs):
        return "snap"

    async def _revert(project_id, worktree, patches):
        reverted.extend(patch.files for patch in patches)

    async def _diff(*args, **kwargs):
        return ""

    monkeypatch.setattr("flocks.session.lifecycle.revert.Snapshot.track", _track)
    monkeypatch.setattr("flocks.session.lifecycle.revert.Snapshot.revert", _revert)
    monkeypatch.setattr("flocks.session.lifecycle.revert.Snapshot.diff", _diff)

    assert await _replay(client, session_id, replay, first, "q1 edited") == ["q1 edited"]
    assert reverted == [["a.txt"]]
    assert await Todo.get(session_id) == []


async def test_replay_waits_for_cancelled_background_runs_to_report(
    client: AsyncClient, session_id: str, replay: list, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The receipt of a cancelled run belongs to the dropped history, not to the new one."""
    first, _ = await _turn(session_id, "q1")
    manager = get_background_manager()
    inject = manager._inject_parent_completion
    started = asyncio.Event()

    async def _endless_loop(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    async def _slow_inject(task: BackgroundTask) -> None:
        await asyncio.sleep(0.2)  # a busy database
        await inject(task)

    monkeypatch.setattr(SessionLoop, "run", _endless_loop)
    monkeypatch.setattr(manager, "_inject_parent_completion", _slow_inject)
    task = await manager.run_existing_session(
        "ses_worker", "audit worker", "rex", parent_session_id=session_id,
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    read = await _replay(client, session_id, replay, first, "q1 edited")
    await asyncio.sleep(0.4)

    assert read == ["q1 edited"]
    assert await _all_texts(session_id) == ["q1 edited"]
    assert task.status == "cancelled" and task.completion_injected
