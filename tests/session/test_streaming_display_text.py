"""Streaming display text is worked out when it is read, not for every chunk.

The sanitizer reads the whole text: running it on every chunk made a reply
that arrives in thousands of chunks quadratic (100,000 characters in 8-character
chunks took 20 seconds of CPU).
"""

import time
from unittest.mock import AsyncMock

import pytest

from flocks.agent.agent import AgentInfo
from flocks.session.message import AssistantMessageInfo, MessagePath, TokenUsage
from flocks.session.streaming import stream_processor as sp
from flocks.session.streaming.stream_events import (
    ReasoningDeltaEvent,
    ReasoningStartEvent,
    TextDeltaEvent,
    TextStartEvent,
)
from flocks.session.streaming.stream_processor import StreamProcessor


class _Clock:
    """Stands in for the module's ``time``: only ``time()`` is under test control."""

    def __init__(self):
        self.now = 1_000.0

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(sp, "_time", fake)
    monkeypatch.setattr(sp.Message, "store_part", AsyncMock())
    return fake


@pytest.fixture
def sanitize_calls(monkeypatch):
    calls = []
    original = StreamProcessor._sanitize_streaming_text_for_display

    def counting(text, *, final=False):
        calls.append(len(text))
        return original(text, final=final)

    monkeypatch.setattr(StreamProcessor, "_sanitize_streaming_text_for_display", staticmethod(counting))
    return calls


def _processor(published, **callbacks):
    async def publish(event_type, properties):
        published.append((event_type, properties))

    message = AssistantMessageInfo(
        id="message-1",
        sessionID="session-1",
        role="assistant",
        parentID="",
        modelID="test-model",
        providerID="test",
        mode="standard",
        agent="test-agent",
        path=MessagePath(cwd="./"),
        tokens=TokenUsage(),
        time={"created": 1},
    )
    return StreamProcessor(
        session_id="session-1",
        assistant_message=message,
        agent=AgentInfo(name="test", prompt="", permission=[]),
        event_publish_callback=publish,
        **callbacks,
    )


def _text_updates(published, part_type="text"):
    return [
        properties for event_type, properties in published
        if event_type == "message.part.updated"
        and properties["part"]["type"] == part_type
        and "delta" in properties
    ]


async def test_text_is_sanitized_once_per_published_event(clock, sanitize_calls):
    published = []
    processor = _processor(published)
    await processor._handle_text_start(TextStartEvent(metadata={}))

    for index in range(2_000):
        if index % 100 == 0:
            clock.now += 0.06  # one publish window every 100 chunks
        await processor._handle_text_delta(TextDeltaEvent(text="chunk-8 ", metadata={}))

    updates = _text_updates(published)
    assert len(sanitize_calls) == len(updates)
    assert len(updates) < 40
    assert updates[-1]["part"]["text"] == processor.current_text_part.text[: len(updates[-1]["part"]["text"])]
    assert "".join(update["delta"] for update in updates) == updates[-1]["part"]["text"]


async def test_cli_text_callback_still_gets_every_chunk(clock, sanitize_calls):
    received = []

    async def on_text(delta):
        received.append(delta)

    published = []
    processor = _processor(published, text_delta_callback=on_text)
    await processor._handle_text_start(TextStartEvent(metadata={}))
    for word in ["Hello", ", ", "world", "<to", "ol_use>", "x", "</tool_use>", " done"]:
        await processor._handle_text_delta(TextDeltaEvent(text=word, metadata={}))

    assert received[:3] == ["Hello", ",", " world"]  # display text is right-stripped
    assert "".join(received).startswith("Hello, world")
    assert "tool_use" not in "".join(received)


async def test_reasoning_event_delta_covers_everything_since_the_last_event(clock, sanitize_calls):
    published = []
    processor = _processor(published)
    await processor._handle_reasoning_start(ReasoningStartEvent(id="r1", metadata={}))

    for index in range(400):
        if index % 10 == 0:
            clock.now += 0.06
        await processor._handle_reasoning_delta(
            ReasoningDeltaEvent(id="r1", text=f"step{index} ", metadata={})
        )

    updates = _text_updates(published, part_type="reasoning")
    assert len(updates) < 80
    assert len(sanitize_calls) == len(updates)
    assert "".join(update["delta"] for update in updates) == updates[-1]["part"]["text"]


async def test_cli_reasoning_callback_gets_each_chunk_once(clock, sanitize_calls):
    received = []

    async def on_reasoning(delta):
        received.append(delta)

    published = []
    processor = _processor(published, reasoning_delta_callback=on_reasoning)
    await processor._handle_reasoning_start(ReasoningStartEvent(id="r1", metadata={}))
    for word in ["Think", "ing ", "about ", "it"]:
        await processor._handle_reasoning_delta(ReasoningDeltaEvent(id="r1", text=word, metadata={}))

    assert received == ["Think", "ing", " about", " it"]
    # One sanitize per chunk for the callback (it used to be two).
    assert len(sanitize_calls) == 4
