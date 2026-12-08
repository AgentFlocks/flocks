"""HTTP read timeout for the request behind one model stream.

The session runner gives each stream its own first-chunk and between-chunk
deadlines (flocks.session.streaming.timeouts), which can be minutes for a long
prompt.  The shared OpenAI-style HTTP client reads with a fixed 180 s timeout,
so without this it would end the request first, before the runner's deadline
and with a less helpful error.  The runner sets the value for the duration of
one stream; :func:`apply_stream_read_timeout`, a request hook on the client,
raises the request's read timeout to it.  Other requests keep the default.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Iterator, Optional

_READ_TIMEOUT: ContextVar[Optional[float]] = ContextVar(
    "flocks_llm_stream_read_timeout",
    default=None,
)


def set_stream_read_timeout(seconds: Optional[float]) -> Token:
    """Let requests made from here on wait ``seconds`` between reads.

    Pass the returned token to :func:`reset_stream_read_timeout`.
    """
    return _READ_TIMEOUT.set(seconds if seconds and seconds > 0 else None)


def reset_stream_read_timeout(token: Token) -> None:
    _READ_TIMEOUT.reset(token)


@contextmanager
def stream_read_timeout(seconds: Optional[float]) -> Iterator[None]:
    """Let requests made inside the block wait ``seconds`` between reads."""
    token = set_stream_read_timeout(seconds)
    try:
        yield
    finally:
        reset_stream_read_timeout(token)


def current_stream_read_timeout() -> Optional[float]:
    return _READ_TIMEOUT.get()


async def apply_stream_read_timeout(request: Any) -> None:
    """httpx request hook: raise the read timeout to the stream's deadline.

    Never lowers it, and leaves "no read timeout" (None) alone.
    """
    seconds = _READ_TIMEOUT.get()
    if not seconds:
        return
    extensions = getattr(request, "extensions", None)
    if not isinstance(extensions, dict):
        return
    timeout = extensions.get("timeout")
    if not isinstance(timeout, dict):
        return
    current = timeout.get("read")
    if current is not None and current < seconds:
        extensions["timeout"] = {**timeout, "read": seconds}


__all__ = [
    "apply_stream_read_timeout",
    "current_stream_read_timeout",
    "reset_stream_read_timeout",
    "set_stream_read_timeout",
    "stream_read_timeout",
]
