from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from flocks.session.message import MessageWithParts
from flocks.session.trajectory import project_records, read_trajectory


def message(**overrides):
    info = dict(
        id="msg_a",
        sessionID="ses_test",
        role="assistant",
        time={"created": 1000, "completed": 4000},
        parentID="msg_u",
        modelID="test",
        providerID="test",
        mode="build",
        agent="rex",
        path={"cwd": "", "root": ""},
        tokens={"input": 10, "output": 20, "reasoning": 5},
        compacted=True,
    )
    info.update(overrides)
    return MessageWithParts.model_validate(
        {
            "info": info,
            "parts": [
                {
                    "id": "prt_think",
                    "sessionID": "ses_test",
                    "messageID": "msg_a",
                    "type": "reasoning",
                    "text": "analysis",
                    "time": {"start": 1100, "end": 1200},
                },
                {
                    "id": "prt_tool",
                    "sessionID": "ses_test",
                    "messageID": "msg_a",
                    "type": "tool",
                    "tool": "example",
                    "callID": "call_1",
                    "state": {
                        "status": "error",
                        "input": {"query": "a\nb"},
                        "error": "failed\n",
                        "time": {"start": 1300, "end": 1600},
                    },
                },
                {"id": "prt_text", "sessionID": "ses_test", "messageID": "msg_a", "type": "text", "text": "answer\n"},
            ],
        }
    )


def test_projection_preserves_archived_content_errors_usage_and_real_timing():
    source = message()
    before = source.model_dump()
    records = project_records([source])
    assert [r["kind"] for r in records] == ["assistant", "reasoning", "tool"]
    assert records[0]["text"] == "answer\n"
    assert records[0]["tokens"]["input"] == 10
    assert all(r["archived"] and r["turnID"] == "msg_u" for r in records)
    assert records[2]["durationMs"] == 300
    assert records[2]["error"] == "failed\n"
    assert records[2]["input"] == {"query": "a\nb"}
    assert source.model_dump() == before


def test_missing_or_invalid_completion_is_not_invented():
    assert project_records([message(time={"created": 1000})])[0]["durationMs"] is None
    assert project_records([message(time={"created": 1000})])[0]["status"] == "pending"
    assert project_records([message(time={"created": 1000, "completed": 900})])[0]["durationMs"] is None


@pytest.mark.asyncio
async def test_page_includes_compacted_history_and_preserves_cursor(monkeypatch):
    from flocks.session.message import Message

    load = AsyncMock(return_value=([message()], True, "msg_a", False, None))
    monkeypatch.setattr(Message, "list_page_with_parts", load)
    monkeypatch.setattr(Message, "list", AsyncMock(return_value=[
        message(id="msg_previous", parentID="user_previous", time={"created": 10}).info,
        message().info,
    ]))
    result = await read_trajectory("ses_test", before="msg_b", limit=20)
    load.assert_awaited_once_with("ses_test", limit=20, before="msg_b", include_archived=True)
    assert result["before"] == "msg_a"
    assert result["hasOlder"] is True
    assert all(record["turnNumber"] == 2 for record in result["records"])


@pytest.mark.asyncio
@pytest.mark.parametrize("exists,allowed,code", [(False, False, 404), (True, False, 403), (True, True, 200)])
async def test_route_checks_session_access_before_reading(monkeypatch, exists, allowed, code):
    from flocks.server.routes import session as routes
    import flocks.session.trajectory as trajectory

    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(
        routes,
        "_get_session_by_id_unfiltered",
        AsyncMock(return_value=SimpleNamespace(id="ses_test") if exists else None),
    )
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: allowed)
    reader = AsyncMock(return_value={"records": []})
    monkeypatch.setattr(trajectory, "read_trajectory", reader)
    request = Request({"type": "http", "method": "GET", "path": "/"})
    if code == 200:
        assert await routes.get_session_trajectory("ses_test", request, before=None, limit=50) == {"records": []}
        reader.assert_awaited_once()
    else:
        with pytest.raises(HTTPException) as error:
            await routes.get_session_trajectory("ses_test", request, before=None, limit=50)
        assert error.value.status_code == code
        reader.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_page_cursor_is_a_client_error(monkeypatch):
    from flocks.server.routes import session as routes
    import flocks.session.trajectory as trajectory

    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(routes, "_get_session_by_id_unfiltered", AsyncMock(return_value=SimpleNamespace(id="ses_test")))
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: True)
    monkeypatch.setattr(trajectory, "read_trajectory", AsyncMock(side_effect=LookupError()))
    with pytest.raises(HTTPException) as error:
        await routes.get_session_trajectory("ses_test", Request({"type": "http"}), before="other_session", limit=50)
    assert error.value.status_code == 400


def test_projection_exposes_recorded_request_and_model_error():
    from flocks.session.message import StepStartPart
    source = message(error={"name": "APIError", "message": "stream failed"})
    snapshot = {"version": 1, "payload": {"messages": [{"role": "user", "content": "original input"}]}}
    source.parts.append(StepStartPart(sessionID="ses_test", messageID="msg_a", requestInput={"version": 1}))
    row = project_records([source], kept_requests=frozenset({source.parts[-1].id}))[0]
    assert row["input"] is None
    assert row["requestRef"] == {"messageID": "msg_a", "partID": source.parts[-1].id}
    assert project_records([source])[0]["requestRef"] is None  # no longer kept: not offered
    assert row["error"]["message"] == "stream failed"
    assert row["status"] == "error"
    assert project_records([message()])[0]["input"] is None


def test_retry_uses_final_request_pair_and_list_omits_large_snapshots():
    import json
    from flocks.session.message import StepStartPart, PartTime
    source = message()
    for index in range(2):
        source.parts.append(StepStartPart(
            id=f"attempt_{index}", sessionID="ses_test", messageID="msg_a",
            time=PartTime(start=1000 + index * 2000, end=2000 + index * 3000),
            requestInput={"payload": {"messages": [{"content": "x" * 900000}]}},
            modelTiming={"requestStart": 1000 + index * 2000,
                         "firstOutput": 3500 if index else None,
                         "lastOutput": 4500 if index else None, "finished": True},
        ))
    rows = project_records([source], kept_requests=frozenset({"attempt_0", "attempt_1"}))
    assert rows[0]["requestRef"]["partID"] == "attempt_1"
    assert rows[0]["modelTiming"]["firstOutput"] == 3500
    assert len(json.dumps(rows)) < 10000
    # While the retry is waiting for its first token, never reuse old timing.
    source.parts[-1].modelTiming = None
    assert project_records([source])[0]["modelTiming"] == {
        "requestStart": 3000, "firstOutput": None, "lastOutput": None, "finished": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_request_detail_authorization_and_exact_part(monkeypatch, allowed):
    from flocks.server.routes import session as routes
    from flocks.session.message import Message, StepStartPart
    from flocks.session import request_snapshots
    source = message()
    snapshot = {"version": 1, "recordedAt": 2000, "payload": {"messages": [{"content": "original"}]}}
    described = await request_snapshots.save("ses_test", "request_2", snapshot)
    source.parts.append(StepStartPart(id="request_2", sessionID="ses_test", messageID="msg_a", requestInput=described))
    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(routes, "_get_session_by_id_unfiltered", AsyncMock(return_value=SimpleNamespace(id="ses_test")))
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: allowed)
    reader = AsyncMock(return_value=source)
    monkeypatch.setattr(Message, "get_with_parts_lazy", reader)
    request = Request({"type": "http"})
    if not allowed:
        with pytest.raises(HTTPException) as error:
            await routes.get_trajectory_request("ses_test", "msg_a", "request_2", request)
        assert error.value.status_code == 403
        reader.assert_not_awaited()
    else:
        assert await routes.get_trajectory_request("ses_test", "msg_a", "request_2", request) == snapshot
        reader.assert_awaited_once_with("ses_test", "msg_a")
        with pytest.raises(HTTPException) as error:
            await routes.get_trajectory_request("ses_test", "msg_a", "missing", request)
        assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_request_detail_reads_only_the_requested_message(monkeypatch):
    # Opening one request in a 64-message session used to hydrate every
    # message's parts, each with its own recorded request, into the cache.
    from flocks.server.routes import session as routes
    from flocks.session.message import Message, MessageRole, PartTime, StepStartPart

    session_id = "ses_trajectory_detail"
    wanted = None
    for index in range(32):
        asked = await Message.create(session_id, MessageRole.USER, f"question {index}", id=f"msg_{index:02d}_q")
        reply = await Message.create(session_id, MessageRole.ASSISTANT, "", id=f"msg_{index:02d}_r", parentID=asked.id)
        from flocks.session import request_snapshots
        part = StepStartPart(sessionID=session_id, messageID=reply.id, time=PartTime(start=1000 + index))
        part.requestInput = await request_snapshots.save(session_id, part.id, {
            "recordedAt": 1000 + index, "payload": {"messages": [{"content": f"request {index}"}]}})
        await Message.store_part(session_id, reply.id, part)
        if index == 7:
            wanted = part
    Message.invalidate_cache(session_id)
    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(routes, "_get_session_by_id_unfiltered", AsyncMock(return_value=SimpleNamespace(id=session_id)))
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: True)

    detail = await routes.get_trajectory_request(session_id, wanted.messageID, wanted.id, Request({"type": "http"}))

    assert detail == {"recordedAt": 1007, "payload": {"messages": [{"content": "request 7"}]}}
    assert list(Message._parts_cache.get(session_id, {})) == [wanted.messageID]


@pytest.mark.asyncio
async def test_a_request_without_a_recorded_input_is_still_the_latest_request(monkeypatch):
    # A sealed agent's request keeps no input (nor does a runtime that keeps no
    # snapshots); while a retry waits for its first output, the trajectory must
    # show the retry's own start, not the earlier attempt's finished timing.
    from flocks.session.message import Message
    from flocks.session.streaming.model_activity import ModelActivity

    clock = [1.0]
    monkeypatch.setattr("flocks.session.streaming.model_activity.time.time", lambda: clock[0])
    saved = {}

    async def store(_session, _message, part):
        saved[part.id] = part

    monkeypatch.setattr(Message, "store_part", store)
    first = ModelActivity("ses_test", "msg_a", None)
    await first.start()
    clock[0] = 2.0
    await first.note_output()
    await first.finish_request()
    await first.stop()
    clock[0] = 5.0
    retry = ModelActivity("ses_test", "msg_a", None)
    await retry.start()
    async with retry.suspend():  # a tool ran; the model resumes, no new request
        clock[0] = 6.0
    source = message()
    source.parts.extend(saved.values())

    row = project_records([source])[0]

    assert row["requestRef"] is None
    assert row["modelTiming"] == {"requestStart": 5000, "firstOutput": None, "lastOutput": None, "finished": False}
    assert [part.modelTiming is not None for part in saved.values()] == [True, True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("sealed", [True, False])
async def test_a_sealed_agents_earlier_request_is_neither_listed_nor_served(monkeypatch, sealed):
    # Requests recorded before capture skipped sealed agents still hold their
    # prompt; the agent API refuses that prompt, so the trajectory does too.
    from flocks.agent.registry import Agent
    from flocks.server.routes import session as routes
    from flocks.session import request_snapshots
    from flocks.session.message import Message, StepStartPart

    source = message()  # agent "rex"
    snapshot = {"version": 1, "recordedAt": 3000,
                "payload": {"messages": [{"role": "system", "content": "SEALED-PROMPT-TEXT"}]}}
    described = await request_snapshots.save("ses_test", "request_old", snapshot)
    source.parts.append(StepStartPart(id="request_old", sessionID="ses_test", messageID="msg_a", requestInput=described))
    monkeypatch.setattr(Agent, "list", AsyncMock(return_value=[SimpleNamespace(name="rex", prompt_protected=sealed)]))
    monkeypatch.setattr(Message, "list_page_with_parts", AsyncMock(return_value=([source], False, None, False, None)))
    monkeypatch.setattr(Message, "list", AsyncMock(return_value=[source.info]))
    monkeypatch.setattr(Message, "get_with_parts_lazy", AsyncMock(return_value=source))
    monkeypatch.setattr(routes, "require_user", lambda request: object())
    monkeypatch.setattr(routes, "_get_session_by_id_unfiltered", AsyncMock(return_value=SimpleNamespace(id="ses_test")))
    monkeypatch.setattr(routes.SessionPolicy, "can_read", lambda session, user: True)

    listed = (await read_trajectory("ses_test"))["records"][0]
    if sealed:
        assert listed["requestRef"] is None
        with pytest.raises(HTTPException) as error:
            await routes.get_trajectory_request("ses_test", "msg_a", "request_old", Request({"type": "http"}))
        assert error.value.status_code == 404
    else:
        assert listed["requestRef"] == {"messageID": "msg_a", "partID": "request_old"}
        assert await routes.get_trajectory_request("ses_test", "msg_a", "request_old", Request({"type": "http"})) == snapshot
