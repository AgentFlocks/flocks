"""The HTTP read timeout follows the stream deadlines the runner sets."""

from __future__ import annotations

import httpx
import pytest

from flocks.provider.sdk.openai_base import DEFAULT_HTTP_TIMEOUT, create_openai_http_client
from flocks.provider.stream_deadline import (
    apply_stream_read_timeout,
    current_stream_read_timeout,
    stream_read_timeout,
)


async def _sent_timeouts(client: httpx.AsyncClient) -> dict:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.extensions.get("timeout") or {})
        return httpx.Response(200, json={})

    client._transport = httpx.MockTransport(handler)
    await client.get("http://vllm.example/v1/models")
    return seen


@pytest.mark.asyncio
async def test_stream_raises_the_read_timeout_of_the_shared_openai_client():
    client = create_openai_http_client(trust_env=False, verify=True)
    try:
        # 75K-token prompt to a remote server: first chunk may take 270 s,
        # beyond the client's 180 s read timeout.
        with stream_read_timeout(300.0):
            inside = await _sent_timeouts(client)
        outside = await _sent_timeouts(client)
    finally:
        await client.aclose()

    assert DEFAULT_HTTP_TIMEOUT.read == 180.0
    assert inside["read"] == 300.0
    assert inside["connect"] == DEFAULT_HTTP_TIMEOUT.connect  # nothing else changes
    assert outside["read"] == 180.0


@pytest.mark.asyncio
async def test_stream_read_timeout_never_lowers_or_adds_a_limit():
    client = create_openai_http_client(
        trust_env=False,
        verify=True,
        timeout=httpx.Timeout(connect=5.0, read=600.0, write=5.0, pool=5.0),
    )
    unlimited = create_openai_http_client(
        trust_env=False,
        verify=True,
        timeout=httpx.Timeout(connect=5.0, read=None, write=5.0, pool=5.0),
    )
    try:
        with stream_read_timeout(300.0):
            longer = await _sent_timeouts(client)
            none = await _sent_timeouts(unlimited)
    finally:
        await client.aclose()
        await unlimited.aclose()

    assert longer["read"] == 600.0
    assert none["read"] is None


@pytest.mark.asyncio
async def test_stream_deadline_is_not_in_effect_while_a_chunk_is_handled():
    from flocks.session.runner import _iter_with_chunk_timeout

    while_reading = []

    async def stream():
        while_reading.append(current_stream_read_timeout())
        yield "a"
        while_reading.append(current_stream_read_timeout())
        yield "b"

    while_handling = []
    async for _chunk in _iter_with_chunk_timeout(stream(), 5, 5, read_timeout_s=300.0):
        # A tool run between chunks keeps the client's own timeouts.
        while_handling.append(current_stream_read_timeout())

    assert while_reading == [300.0, 300.0]
    assert while_handling == [None, None]


def test_local_provider_client_follows_the_stream_deadline():
    from flocks.provider.sdk.local import LocalProvider

    client = LocalProvider()._get_client()

    assert apply_stream_read_timeout in client._client.event_hooks["request"]
