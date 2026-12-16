"""Streamed text over /api/event?text_delta=1 goes out as appends.

Every streaming ``message.part.updated`` used to carry the whole text so far:
a 30,000-character reply cost each subscriber about 31 MB.
"""

import asyncio
import copy
import json
import random

import pytest
from starlette.requests import Request

from flocks.auth.context import AuthUser
from flocks.server.routes import event as event_routes
from flocks.server.routes.event import EventQueue, TextDeltaEncoder


def _snapshot(text, part_id="part-1", part_type="text", delta=None, end=None):
    part = {
        "id": part_id,
        "messageID": "message-1",
        "sessionID": "session-1",
        "type": part_type,
        "text": text,
        "time": {"start": 1} if end is None else {"start": 1, "end": end},
    }
    properties = {"part": part}
    if delta is not None:
        properties["delta"] = delta
    return {"type": "message.part.updated", "properties": properties}


class _ClientDecoder:
    """What webui/src/hooks/sseTextDelta.ts does with the encoded events."""

    def __init__(self, max_parts=1024):
        self.texts = {}
        self.max_parts = max_parts

    def decode(self, event):
        part = event["properties"]["part"]
        key = (part["sessionID"], part["messageID"], part["id"])
        if isinstance(part.get("text"), str):
            self.texts.pop(key, None)
            if not part.get("time", {}).get("end"):
                self._remember(key, part["text"])
            return part["text"]
        held = self.texts.pop(key)
        assert len(held.encode("utf-16-le", "surrogatepass")) // 2 == event["properties"]["textBase"]
        text = held + event["properties"]["textAppend"]
        self._remember(key, text)
        return text

    def _remember(self, key, text):
        self.texts[key] = text
        while len(self.texts) > self.max_parts:
            self.texts.pop(next(iter(self.texts)))


def test_text_after_the_first_snapshot_goes_out_as_appends():
    encoder = TextDeltaEncoder()
    first = _snapshot("Hello", delta="Hello")
    second = _snapshot("Hello, wor", delta=", wor")
    third = _snapshot("Hello, world", delta="ld")
    second_before = copy.deepcopy(second)

    assert encoder.encode(first) is first
    slim = encoder.encode(second)
    assert "text" not in slim["properties"]["part"]
    assert "delta" not in slim["properties"]
    assert slim["properties"]["textAppend"] == ", wor"
    assert slim["properties"]["textBase"] == 5
    assert slim["properties"]["part"]["id"] == "part-1"
    # The queued event is shared by every subscriber: never modified.
    assert second == second_before

    slim = encoder.encode(third)
    assert slim["properties"]["textAppend"] == "ld"
    assert slim["properties"]["textBase"] == 10


def test_rewrites_and_final_snapshots_go_out_whole():
    encoder = TextDeltaEncoder()
    encoder.encode(_snapshot("Answer <to"))
    shrunk = _snapshot("Answer ")
    assert encoder.encode(shrunk) is shrunk

    final = _snapshot("Answer done", end=2)
    assert encoder.encode(final) is final
    # The finished part is forgotten: anything later for it starts whole.
    again = _snapshot("Answer done!")
    assert encoder.encode(again) is again


def test_text_base_counts_utf16_units_like_the_browser():
    encoder = TextDeltaEncoder()
    encoder.encode(_snapshot("😀a"))
    slim = encoder.encode(_snapshot("😀ab"))
    assert slim["properties"]["textBase"] == 3
    slim = encoder.encode(_snapshot("😀ab😀"))
    assert slim["properties"]["textBase"] == 4
    slim = encoder.encode(_snapshot("😀ab😀c"))
    assert slim["properties"]["textBase"] == 6


def test_other_events_are_untouched():
    encoder = TextDeltaEncoder()
    tool = {
        "type": "message.part.updated",
        "properties": {"part": {
            "id": "part-t", "messageID": "message-1", "sessionID": "session-1",
            "type": "tool", "state": {"status": "running"},
        }},
    }
    session = {"type": "session.updated", "properties": {"id": "session-1"}}
    no_text = _snapshot(None)
    assert encoder.encode(tool) is tool
    assert encoder.encode(session) is session
    assert encoder.encode(no_text) is no_text


def test_client_rebuilds_every_text_through_rewrites_finals_and_forgotten_parts():
    rng = random.Random(20261205)
    encoder = TextDeltaEncoder(max_parts=3)
    client = _ClientDecoder(max_parts=8)
    texts = {}
    for _ in range(3000):
        part_id = f"part-{rng.randrange(6)}"
        current = texts.get(part_id, "")
        roll = rng.random()
        if roll < 0.75:
            current += rng.choice(["a", "bc", "😀", "\n", "中文", "<"])
        elif roll < 0.85 and current:
            current = current[: rng.randrange(len(current))]
        texts[part_id] = current
        finished = roll >= 0.95
        sent = encoder.encode(_snapshot(current, part_id=part_id, end=2 if finished else None))
        wire = json.loads(json.dumps(sent))
        assert client.decode(wire) == current
        if finished:
            texts.pop(part_id)


class _ConnectedRequest:
    async def is_disconnected(self):
        return False


async def _sent_payloads(events, **kwargs):
    queue = EventQueue()
    for event in events:
        queue.put_nowait(event)
    stream = event_routes.sse_generator(queue, _ConnectedRequest(), user=None, **kwargs)
    payloads = []
    try:
        for _ in range(len(events) + 1):
            chunk = await asyncio.wait_for(stream.__anext__(), timeout=5)
            payloads.append(json.loads(chunk.removeprefix("data: ").strip()))
    finally:
        await stream.aclose()
    return payloads[1:]  # after server.connected


@pytest.mark.asyncio
async def test_stream_sends_appends_only_to_clients_that_ask():
    events = [_snapshot("Hello", delta="Hello"), _snapshot("Hello, world", delta=", world")]

    plain = await _sent_payloads(events)
    assert plain == events

    slim = await _sent_payloads(events, text_delta=True)
    assert slim[0] == events[0]
    assert slim[1]["properties"]["textAppend"] == ", world"
    assert "text" not in slim[1]["properties"]["part"]


@pytest.mark.asyncio
@pytest.mark.parametrize("query, expected", [(b"text_delta=1", True), (b"", False), (b"text_delta=0", False)])
async def test_event_route_reads_the_text_delta_parameter(monkeypatch, query, expected):
    seen = {}

    async def fake_generator(queue, request, directory=None, *, user=None, text_delta=False):
        seen["text_delta"] = text_delta
        yield "data: {}\n\n"

    monkeypatch.setattr(event_routes, "sse_generator", fake_generator)
    broadcaster = event_routes.EventBroadcaster()
    monkeypatch.setattr(event_routes.EventBroadcaster, "get", classmethod(lambda cls: broadcaster))
    request = Request({
        "type": "http", "method": "GET", "path": "/api/event", "headers": [], "query_string": query,
    })
    request.state.auth_user = AuthUser(id="user-alice", username="alice", role="member")

    response = await event_routes.subscribe_events(request)
    async for _ in response.body_iterator:
        break
    await response.body_iterator.aclose()

    assert seen["text_delta"] is expected
