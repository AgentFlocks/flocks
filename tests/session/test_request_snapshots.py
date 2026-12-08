"""Recorded model requests live apart from the message parts (request_snapshots)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from flocks.session import request_snapshots
from flocks.session.message import Message, MessageRole, StepStartPart
from flocks.session.session import Session
from flocks.session.streaming.model_activity import ModelActivity
from flocks.session.trajectory import read_trajectory
from flocks.storage.storage import Storage

BIG = "x" * 300_000


def _snapshot(recorded_at: int, text: str = "hello") -> dict:
    return {
        "version": 1, "boundary": "provider.chat_stream", "recordedAt": recorded_at,
        "providerID": "p", "modelID": "m", "truncated": False, "redacted": False,
        "payload": {"messages": [{"role": "user", "content": text}], "tools": [], "options": {}},
    }


async def _detail(monkeypatch, session_id: str, message_id: str, part_id: str):
    from flocks.server.routes import session as routes

    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(routes, "_get_session_by_id_unfiltered", AsyncMock(return_value=SimpleNamespace(id=session_id)))
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: True)
    return await routes.get_trajectory_request(session_id, message_id, part_id, Request({"type": "http"}))


@pytest.mark.asyncio
async def test_a_request_is_kept_apart_and_the_parts_stay_small(monkeypatch):
    sid = "ses_snapshot_apart"
    asked = await Message.create(sid, MessageRole.USER, "q", id="msg_q")
    reply = await Message.create(sid, MessageRole.ASSISTANT, "", id="msg_r", parentID=asked.id)
    activity = ModelActivity(sid, reply.id, None)
    await activity.start(request_input=_snapshot(5000, BIG))
    await activity.note_output()
    await activity.finish_request()
    await activity.stop()
    Message.invalidate_cache(sid)

    assert BIG not in str(await Storage.get(Message._parts_item_key(sid, reply.id)))
    [step] = [p for p in (await Message.get_with_parts_lazy(sid, reply.id)).parts if p.type == "step-start"]
    assert "payload" not in step.requestInput and step.requestInput["recordedAt"] == 5000
    [record] = [r for r in (await read_trajectory(sid))["records"] if r["kind"] == "assistant"]
    assert record["requestRef"] == {"messageID": reply.id, "partID": step.id}
    detail = await _detail(monkeypatch, sid, reply.id, step.id)
    assert detail["payload"]["messages"][0]["content"] == BIG
    assert detail["modelID"] == "m"


@pytest.mark.asyncio
async def test_a_session_keeps_its_newest_requests(monkeypatch):
    sid = "ses_snapshot_cap"
    monkeypatch.setattr(request_snapshots, "MAX_PER_SESSION", 3)
    stubs = [await request_snapshots.save(sid, f"prt_{i}", _snapshot(1000 + i, f"request {i}")) for i in range(5)]

    assert await request_snapshots.kept(sid) == {"prt_2", "prt_3", "prt_4"}
    assert await request_snapshots.load(sid, "prt_0", stubs[0]) is None
    assert (await request_snapshots.load(sid, "prt_4", stubs[4]))["payload"]["messages"][0]["content"] == "request 4"

    # A request no longer kept is not offered, and asking for it is a 404.
    reply = await Message.create(sid, MessageRole.ASSISTANT, "", id="msg_evicted")
    await Message.store_part(sid, reply.id, StepStartPart(id="prt_0", sessionID=sid, messageID=reply.id,
                                                          requestInput=stubs[0]))
    [record] = [r for r in (await read_trajectory(sid))["records"] if r["kind"] == "assistant"]
    assert record["requestRef"] is None
    with pytest.raises(HTTPException) as gone:
        await _detail(monkeypatch, sid, reply.id, "prt_0")
    assert gone.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("removal", ["delete", "delete_selected", "remove_part", "clear", "session"])
async def test_removing_a_message_takes_the_requests_that_may_hold_it(tmp_path, removal):
    session = await Session.create(project_id="p", directory=str(tmp_path), agent="rex")
    sid = session.id
    await Message.create(sid, MessageRole.USER, "early", time={"created": 1000})
    late = await Message.create(sid, MessageRole.USER, "late, to be removed", time={"created": 3000})
    for recorded_at, part_id in ((2000, "prt_before"), (4000, "prt_after")):
        await request_snapshots.save(sid, part_id, _snapshot(recorded_at))

    if removal == "delete":
        assert await Message.delete(sid, late.id)
    elif removal == "delete_selected":  # what retention runs
        assert await Message.delete_selected(sid, lambda stored, _session: [late.id]) == 1
    elif removal == "remove_part":
        [text] = (await Message.get_with_parts_lazy(sid, late.id)).parts
        assert await Message.remove_part(sid, late.id, text.id)
    elif removal == "clear":
        await Message.clear(sid)
    else:
        assert await Session.delete(session.project_id, sid)

    # Recorded before the removed message existed, a request cannot hold it.
    expected = set() if removal in ("clear", "session") else {"prt_before"}
    assert await request_snapshots.kept(sid) == expected


@pytest.mark.asyncio
async def test_a_request_that_cannot_be_stored_leaves_the_call_alone(monkeypatch):
    saved = []

    async def store(_session, _message, part):
        saved.append(part)

    monkeypatch.setattr(Message, "store_part", store)
    monkeypatch.setattr(request_snapshots, "save", AsyncMock(side_effect=RuntimeError("storage unavailable")))
    activity = ModelActivity("ses_snapshot_fail", "msg_x", None)
    await activity.start(request_input=_snapshot(1000))

    assert "payload" not in saved[0].requestInput
    assert saved[0].modelTiming["finished"] is False
    assert await request_snapshots.kept("ses_snapshot_fail") == set()  # described, never offered


@pytest.mark.asyncio
async def test_a_request_whose_part_is_refused_is_not_stored(monkeypatch):
    # The session went away while the request waited (its parts are refused):
    # its request must not be left behind as a document nobody deletes.
    monkeypatch.setattr(Message, "store_part", AsyncMock(side_effect=RuntimeError("session deleted")))
    activity = ModelActivity("ses_snapshot_refused", "msg_x", None)
    await activity.start(request_input=_snapshot(1000))

    assert await request_snapshots.kept("ses_snapshot_refused") == set()


@pytest.mark.asyncio
async def test_a_request_recorded_inline_before_is_not_served(monkeypatch):
    # 11-29/30 dev builds put the payload in the part; removals do not reach it there.
    sid = "ses_snapshot_inline"
    reply = await Message.create(sid, MessageRole.ASSISTANT, "", id="msg_inline")
    await Message.store_part(sid, reply.id, StepStartPart(id="prt_inline", sessionID=sid, messageID=reply.id,
                                                          requestInput=_snapshot(1000, "expired text")))
    [record] = [r for r in (await read_trajectory(sid))["records"] if r["kind"] == "assistant"]
    assert record["requestRef"] is None
    with pytest.raises(HTTPException) as gone:
        await _detail(monkeypatch, sid, reply.id, "prt_inline")
    assert gone.value.status_code == 404


@pytest.mark.asyncio
async def test_a_fork_keeps_the_requests_of_what_it_copies(monkeypatch, tmp_path):
    session = await Session.create(project_id="p", directory=str(tmp_path), agent="rex")
    asked = await Message.create(session.id, MessageRole.USER, "q")
    reply = await Message.create(session.id, MessageRole.ASSISTANT, "", parentID=asked.id)
    activity = ModelActivity(session.id, reply.id, None)
    await activity.start(request_input=_snapshot(5000, "forked request"))
    await activity.stop()

    fork = await Session.fork(session.project_id, session.id)

    [copied] = [m for m in await Message.list(fork.id) if m.role == "assistant"]
    [record] = [r for r in (await read_trajectory(fork.id))["records"] if r["kind"] == "assistant"]
    assert record["requestRef"] is not None
    detail = await _detail(monkeypatch, fork.id, copied.id, record["requestRef"]["partID"])
    assert detail["payload"]["messages"][0]["content"] == "forked request"


@pytest.mark.asyncio
async def test_a_side_question_keeps_its_requests_to_itself(monkeypatch, tmp_path):
    # /btw quotes its (perhaps private) main session in every request.
    from flocks.server.routes import session as routes
    from flocks.session.trajectory import withholds_requests

    side = SimpleNamespace(id="ses_btw", metadata={"contextSource": {"sessionID": "ses_main", "mode": "live"}})
    assert withholds_requests(side) and not withholds_requests(SimpleNamespace(metadata={}))
    reply = await Message.create(side.id, MessageRole.ASSISTANT, "", id="msg_btw")
    part = StepStartPart(id="prt_btw", sessionID=side.id, messageID=reply.id,
                         requestInput=await request_snapshots.save(side.id, "prt_btw", _snapshot(1000, "main session text")))
    await Message.store_part(side.id, reply.id, part)
    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(routes, "_get_session_by_id_unfiltered", AsyncMock(return_value=side))
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: True)

    listed = await routes.get_session_trajectory(side.id, Request({"type": "http"}), before=None, limit=50)
    assert [r["requestRef"] for r in listed["records"] if r["kind"] == "assistant"] == [None]
    with pytest.raises(HTTPException) as refused:
        await routes.get_trajectory_request(side.id, reply.id, "prt_btw", Request({"type": "http"}))
    assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_removing_a_forked_message_takes_the_copied_requests_that_may_hold_it(tmp_path):
    session = await Session.create(project_id="p", directory=str(tmp_path), agent="rex")
    asked = await Message.create(session.id, MessageRole.USER, "secret question", time={"created": 1000})
    reply = await Message.create(session.id, MessageRole.ASSISTANT, "", parentID=asked.id, time={"created": 2000})
    activity = ModelActivity(session.id, reply.id, None)
    await activity.start(request_input=_snapshot(2500, "secret question"))
    await activity.stop()
    fork = await Session.fork(session.project_id, session.id)
    [forked_question] = [m for m in await Message.list(fork.id) if m.role == "user"]
    assert len(await request_snapshots.kept(fork.id)) == 1

    assert await Message.delete(fork.id, forked_question.id)

    assert await request_snapshots.kept(fork.id) == set()
    assert len(await request_snapshots.kept(session.id)) == 1  # the source keeps its own


@pytest.mark.asyncio
async def test_a_fork_of_a_side_question_does_not_reveal_its_requests(tmp_path):
    side = await Session.create(project_id="p", directory=str(tmp_path), agent="rex",
                                metadata={"contextSource": {"sessionID": "ses_main", "mode": "live"}})
    asked = await Message.create(side.id, MessageRole.USER, "q")
    reply = await Message.create(side.id, MessageRole.ASSISTANT, "", parentID=asked.id)
    part = StepStartPart(sessionID=side.id, messageID=reply.id)
    part.requestInput = await request_snapshots.save(side.id, part.id, _snapshot(5000, "main session text"))
    await Message.store_part(side.id, reply.id, part)

    fork = await Session.fork(side.project_id, side.id)

    assert await request_snapshots.kept(fork.id) == set()
    [record] = [r for r in (await read_trajectory(fork.id))["records"] if r["kind"] == "assistant"]
    assert record["requestRef"] is None


@pytest.mark.asyncio
async def test_a_full_fork_keeps_a_request_recorded_after_a_later_inserted_message(tmp_path):
    # /insert can give a later message an earlier time than a request before it.
    session = await Session.create(project_id="p", directory=str(tmp_path), agent="rex")
    asked = await Message.create(session.id, MessageRole.USER, "q", time={"created": 1000})
    reply = await Message.create(session.id, MessageRole.ASSISTANT, "", parentID=asked.id, time={"created": 2000})
    part = StepStartPart(sessionID=session.id, messageID=reply.id)
    part.requestInput = await request_snapshots.save(session.id, part.id, _snapshot(4000))
    await Message.store_part(session.id, reply.id, part)
    await Message.create(session.id, MessageRole.USER, "inserted", time={"created": 3000})

    fork = await Session.fork(session.project_id, session.id)

    assert len(await request_snapshots.kept(fork.id)) == 1


@pytest.mark.asyncio
async def test_an_export_carries_a_request_only_as_its_description(tmp_path, monkeypatch, capsys):
    from flocks.cli.commands import export

    monkeypatch.setattr(export.Storage, "init", AsyncMock())
    session = await Session.create(project_id="p", directory=str(tmp_path), agent="rex")
    reply = await Message.create(session.id, MessageRole.ASSISTANT, "")
    await Message.store_part(session.id, reply.id, StepStartPart(
        sessionID=session.id, messageID=reply.id, requestInput=_snapshot(1000, "expired text")))

    await export._export_session(session.id, None, False)

    out = capsys.readouterr().out
    assert "expired text" not in out and '"recordedAt": 1000' in out


@pytest.mark.asyncio
async def test_a_fork_does_not_carry_a_request_recorded_inline_before(tmp_path):
    session = await Session.create(project_id="p", directory=str(tmp_path), agent="rex")
    reply = await Message.create(session.id, MessageRole.ASSISTANT, "")
    await Message.store_part(session.id, reply.id, StepStartPart(
        sessionID=session.id, messageID=reply.id, requestInput=_snapshot(1000, "expired text")))

    fork = await Session.fork(session.project_id, session.id)

    [copied] = [m for m in await Message.list(fork.id) if m.role == "assistant"]
    assert "expired text" not in str(await Storage.get(Message._parts_item_key(fork.id, copied.id)))
    assert await request_snapshots.kept(fork.id) == set()
