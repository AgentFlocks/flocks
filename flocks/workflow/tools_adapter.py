"""Adapter: expose flocks ToolRegistry as workflow's tool registry (sync interface)."""

from __future__ import annotations

import asyncio
import copy
import json as _json
import uuid
from concurrent.futures import TimeoutError as _FuturesTimeoutError
from typing import Any, Callable, Dict, List, Mapping, Optional

from flocks.hooks.execution import current_execution_context
from flocks.tool import ToolContext, ToolRegistry, ToolResult
from flocks.workflow.errors import NodeExecutionError, RunCancelledError
from flocks.workflow._async_runtime import (
    run_sync as _run_sync_on_shared_loop,
    run_sync_cancellable as _run_sync_cancellable_on_shared_loop,
)
from flocks.workflow.tools_spec import ToolSpec

# Tools that must not be exposed inside workflow (avoid circular invocation).
WORKFLOW_TOOL_BLOCKLIST = frozenset({"run_workflow"})


class FlocksToolAdapter:
    """Adapts flocks async ToolRegistry to workflow sync tool.run(name, **kwargs).

    - run(name, **kwargs): sync, executes via the shared workflow async loop
    - list(): all tool ids (auto-discovered from flocks), excluding blocklist
    - get(name): stub impl for code_gen signature extraction
    - get_spec(name): ToolSpec for code_gen
    - run_workflow is hidden to avoid workflow-in-workflow circular calls.
    """

    def __init__(self, tool_context: Optional[ToolContext] = None):
        ToolRegistry.init()
        self._ctx = tool_context
        self.cancel_checker: Optional[Callable[[], bool]] = None

    def _blocked(self, name: str) -> bool:
        return (name or "").strip() in WORKFLOW_TOOL_BLOCKLIST

    def with_cancel_checker(
        self,
        cancel_checker: Optional[Callable[[], bool]],
    ) -> "FlocksToolAdapter":
        scoped = copy.copy(self)
        scoped.cancel_checker = cancel_checker
        return scoped

    def with_sandbox(self, sandbox: Dict[str, Any]) -> "FlocksToolAdapter":
        """A copy whose tool calls carry *sandbox*: the one the workflow's code runs in.

        A context that already carries a sandbox (the session's) keeps it.
        """
        extra = dict(getattr(self._ctx, "extra", None) or {})
        if isinstance(extra.get("sandbox"), dict):
            return self
        extra["sandbox"] = dict(sandbox)
        scoped = copy.copy(self)
        if self._ctx is None:
            extra["workflow_no_session"] = True
            scoped._ctx = ToolContext(session_id="workflow", message_id="workflow", extra=extra)
        else:
            scoped._ctx = copy.copy(self._ctx)
            scoped._ctx.extra = extra
        return scoped

    def _tool_context(self) -> ToolContext:
        """Return a per-call workflow context with any neutral parent carrier preserved.

        Every invocation gets its own ``call_id``: audit sinks record the
        attempt under that id (a parent session's id would make every tool
        call inside the workflow collide with the call that started it, and a
        missing id is rejected before the tool runs).
        """
        call_id = f"wf-{uuid.uuid4().hex}"
        if self._ctx is None:
            # Run with no session at all (Kafka's no-session mode): the
            # management tools must not take it for a local CLI call.
            return ToolContext(
                session_id="workflow", message_id="workflow", call_id=call_id,
                extra={"workflow_no_session": True},
            )
        existing = self._ctx.extra.get("execution_context")
        inherited = current_execution_context()
        extra = dict(self._ctx.extra)
        if not isinstance(existing, Mapping) and inherited:
            extra["execution_context"] = inherited
        return ToolContext(
            session_id=self._ctx.session_id,
            message_id=self._ctx.message_id,
            agent=self._ctx.agent,
            call_id=call_id,
            extra=extra,
            abort_event=self._ctx.abort,
            permission_callback=self._ctx._permission_callback,
            metadata_callback=self._ctx._metadata_callback,
            event_publish_callback=self._ctx.event_publish_callback,
        )

    def _execute_tool_async(self, name: str, ctx: ToolContext, kwargs: Dict[str, Any]) -> ToolResult:
        """
        Execute an async tool from a sync context safely.

        All workflow-triggered tool calls are routed through the shared
        workflow async runtime instead of creating an ephemeral event loop
        per parallel node. This keeps loop-bound provider / HTTP resources
        attached to a stable loop and avoids cross-loop Future errors under
        sibling-node concurrency.
        """
        coro = _with_plugin_access_scope(ToolRegistry.execute(name, ctx=ctx, **kwargs), ctx)
        if self.cancel_checker is not None:
            return _run_sync_cancellable_on_shared_loop(coro, self.cancel_checker)
        return _run_sync_on_shared_loop(coro)

    def run(self, name: str, /, **kwargs: Any) -> Any:
        name = (name or "").strip()
        if self.cancel_checker is not None and self.cancel_checker():
            raise RunCancelledError("<tool>")
        if self._blocked(name):
            raise NodeExecutionError(
                node_id="<tool>",
                message=f"Tool {name!r} is not available inside workflow (blocked to avoid circular invocation)",
            )
        tool = ToolRegistry.get(name)
        if tool is None:
            raise NodeExecutionError(node_id="<tool>", message=f"Tool not found: {name!r}")

        ctx = self._tool_context()
        try:
            if self.cancel_checker is not None and self.cancel_checker():
                raise RunCancelledError("<tool>")
            result: ToolResult = self._execute_tool_async(name, ctx, dict(kwargs))
            if self.cancel_checker is not None and self.cancel_checker():
                raise RunCancelledError("<tool>")
        except _FuturesTimeoutError:
            raise
        except RunCancelledError:
            raise
        except asyncio.CancelledError as e:
            raise RunCancelledError("<tool>") from e
        except Exception as e:
            raise NodeExecutionError(
                node_id="<tool>", message=f"Tool {name!r} failed: {e}"
            ) from e

        if not result.success:
            raise NodeExecutionError(
                node_id="<tool>",
                message=result.error or f"Tool {name!r} failed",
            )
        return result.output

    def run_safe(self, name: str, /, **kwargs: Any) -> Dict[str, Any]:
        """Run tool and return a unified envelope dict.

        Returns:
            {
                "success": bool,
                "text": str,   # always a string (safe for prompt / string ops)
                "obj": Any,    # raw output (str | dict | list | None)
                "error": str | None,
            }

        Unlike ``run()`` which raises on failure and returns raw *output*
        (whose type varies per tool), ``run_safe()`` never raises and always
        returns a dict with a guaranteed ``text`` field.
        """
        try:
            raw = self.run(name, **kwargs)
            if isinstance(raw, str):
                text = raw
            elif raw is None:
                text = ""
            else:
                try:
                    text = _json.dumps(raw, ensure_ascii=False, default=str)
                except Exception:
                    text = str(raw)
            return {"success": True, "text": text, "obj": raw, "error": None}
        except _FuturesTimeoutError:
            raise
        except Exception as exc:
            return {"success": False, "text": "", "obj": None, "error": str(exc)}

    def list(self) -> List[str]:
        ToolRegistry.init()
        return [n for n in ToolRegistry.all_tool_ids() if n not in WORKFLOW_TOOL_BLOCKLIST]

    def get(self, name: str) -> Optional[Any]:
        """Return a stub with .run for code_gen signature extraction."""
        if self._blocked(name):
            return None
        tool = ToolRegistry.get(name)
        if tool is None:
            return None
        return _ToolStub(tool)

    def get_spec(self, name: str) -> Optional[ToolSpec]:
        if self._blocked(name):
            return None
        tool = ToolRegistry.get(name)
        if tool is None:
            return None
        info = tool.info
        props: Dict[str, Any] = {}
        required: List[str] = []
        for p in info.parameters:
            props[p.name] = {"type": p.type.value, "description": p.description or ""}
            if p.required:
                required.append(p.name)
        args_schema: Dict[str, Any] = {"type": "object", "properties": props}
        if required:
            args_schema["required"] = required
        sig_parts = [f"{p.name}: {p.type.value}" for p in info.parameters]
        signature = "(" + ", ".join(sig_parts) + ")"
        return ToolSpec(
            name=info.name,
            description=info.description or "",
            args_schema=args_schema,
            signature=signature,
        )


async def _with_plugin_access_scope(coro: Any, ctx: ToolContext) -> Any:
    """Run a node's tool call with the workflow and user its run belongs to.

    The plugin rules' tool gate (flocks.plugin_access.hook) decides with
    them: the call runs on the shared workflow loop, outside the context of
    the code that started the run.
    """
    from flocks.plugin_access.hook import scoped

    extra = getattr(ctx, "extra", None)
    with scoped(extra.get("plugin_access") if isinstance(extra, Mapping) else None):
        return await coro


class _ToolStub:
    """Stub so code_gen can get run() signature from flocks tool."""

    def __init__(self, tool: Any):
        self._tool = tool

    def run(self, **kwargs: Any) -> Any:
        raise NotImplementedError("Use adapter.run()")

    @property
    def __doc__(self) -> str:
        return getattr(self._tool.info, "description", "") or ""
