"""Persist model activity at stream boundaries, never on token/timer ticks."""

from contextlib import asynccontextmanager
import time
from typing import Any, Awaitable, Callable, Optional

from flocks.session.message import Message, PartTime, StepStartPart
from flocks.utils.log import Log

log = Log.create(service="session.model_activity")


class ModelActivity:
    def __init__(
        self,
        session_id: str,
        message_id: str,
        publish: Optional[Callable[[str, dict[str, Any]], Awaitable[None]]],
    ):
        self.session_id = session_id
        self.message_id = message_id
        self.publish = publish
        self.current: Optional[StepStartPart] = None
        self.request_part: Optional[StepStartPart] = None
        self.first_output: Optional[int] = None
        self.last_output: Optional[int] = None

    async def _save(self, part: StepStartPart) -> None:
        # Timing is observational: failures must not fail/replay a model/tool call.
        try:
            await Message.store_part(self.session_id, self.message_id, part)
        except Exception as exc:
            log.warn("persist_failed", {"error": str(exc)})
        try:
            if self.publish:
                await self.publish("message.part.updated", {
                    "part": part.model_dump(mode="json", exclude_none=True, exclude={"requestInput"}),
                })
        except Exception as exc:
            log.warn("publish_failed", {"error": str(exc)})

    async def start(self, request_input: Optional[dict[str, Any]] = None) -> None:
        if self.current is not None:
            return
        started = int(time.time() * 1000)
        opens_request = self.request_part is None
        self.current = StepStartPart(
            sessionID=self.session_id,
            messageID=self.message_id,
            time=PartTime(start=started),
            requestInput=request_input,
            # The request is told by its timing from the first write: its input
            # may not be kept (sealed agent, failed capture, a runtime's choice).
            modelTiming=({"requestStart": started, "firstOutput": None, "lastOutput": None, "finished": False}
                         if opens_request else None),
        )
        if opens_request:
            self.request_part = self.current
        await self._save(self.current)

    async def note_output(self) -> None:
        """Content-bearing chunks only; no writes on subsequent token ticks."""
        if self.request_part is None:
            return
        now = max(self.request_part.time.start, int(time.time() * 1000))
        self.last_output = max(self.last_output or now, now)
        if self.first_output is None:
            self.first_output = now
            await self._save_request_timing(False)

    async def _save_request_timing(self, finished: bool) -> None:
        if self.request_part is None:
            return
        self.request_part = self.request_part.model_copy(update={"modelTiming": {
            "requestStart": self.request_part.time.start,
            "firstOutput": self.first_output,
            "lastOutput": self.last_output,
            "finished": finished,
        }})
        if self.current is not None and self.current.id == self.request_part.id:
            self.current = self.request_part
        await self._save(self.request_part)

    async def finish_request(self) -> None:
        await self._save_request_timing(True)

    async def stop(self) -> None:
        part = self.current
        if part is None:
            return
        # Do not mutate the cached open part before Message.store_part sees it.
        closed = part.model_copy(update={
            "time": PartTime(start=part.time.start, end=max(part.time.start, int(time.time() * 1000))),
        })
        await self._save(closed)
        if self.request_part is not None and self.request_part.id == closed.id:
            self.request_part = closed
        self.current = None

    @asynccontextmanager
    async def suspend(self):
        """Synchronous tool execution/approval is not model-stream activity."""
        resume = self.current is not None
        await self.stop()
        yield
        # Exceptions/cancellation unwind to the runner; never reopen on failure.
        if resume:
            await self.start()
