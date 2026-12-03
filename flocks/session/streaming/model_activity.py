"""Persist model activity at stream boundaries, never on token/timer ticks."""

from contextlib import asynccontextmanager
import time
from typing import Any, Awaitable, Callable, Optional

from flocks.session import request_snapshots
from flocks.session.message import Message, PartTime, StepStartPart
from flocks.utils.id import Identifier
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

    async def _save(self, part: StepStartPart) -> bool:
        # Timing is observational: failures must not fail/replay a model/tool call.
        stored = True
        try:
            await Message.store_part(self.session_id, self.message_id, part)
        except Exception as exc:
            stored = False
            log.warn("persist_failed", {"error": str(exc)})
        try:
            if self.publish:
                await self.publish("message.part.updated", {
                    "part": part.model_dump(mode="json", exclude_none=True, exclude={"requestInput"}),
                })
        except Exception as exc:
            log.warn("publish_failed", {"error": str(exc)})
        return stored

    async def _keep_request(self, part_id: str, request_input: dict[str, Any]) -> None:
        # The request goes to its own document (request_snapshots), after its
        # part: a part refused (its session gone) leaves no request behind.
        try:
            await request_snapshots.save(self.session_id, part_id, request_input)
        except Exception as exc:
            log.warn("request_snapshot.save_failed", {"error": str(exc)})

    async def start(self, request_input: Optional[dict[str, Any]] = None) -> None:
        if self.current is not None:
            return
        started = int(time.time() * 1000)
        opens_request = self.request_part is None
        part_id = Identifier.ascending("part")
        self.current = StepStartPart(
            id=part_id,
            sessionID=self.session_id,
            messageID=self.message_id,
            time=PartTime(start=started),
            requestInput=request_snapshots.describe(request_input),
            # The request is told by its timing from the first write: its input
            # may not be kept (sealed agent, failed capture, a runtime's choice).
            modelTiming=({"requestStart": started, "firstOutput": None, "lastOutput": None, "finished": False}
                         if opens_request else None),
        )
        if opens_request:
            self.request_part = self.current
        if await self._save(self.current) and request_input is not None:
            await self._keep_request(part_id, request_input)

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
