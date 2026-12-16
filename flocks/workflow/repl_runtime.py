"""Runtime abstraction for executing workflow nodes."""

from __future__ import annotations

import contextlib
import io
import json
import os
import queue
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor as _ThreadPoolExecutor
from concurrent.futures import TimeoutError as _FuturesTimeoutError
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Dict, Optional, TextIO, Tuple

from .errors import NodeExecutionError, RunCancelledError
from .llm import get_lazy_llm, llm_hook_context_from_registry
from .tools import ToolFacade, get_tool_registry


class Runtime:
    def execute(self, code: str, inputs: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError


_RPC_MAX_BYTES = 4 * 1024 * 1024
_HOST_PROCESS_RPC_MAX_BYTES = 64 * 1024 * 1024
_HOST_PROCESS_RPC_MAX_INFLIGHT_BYTES = 64 * 1024 * 1024
_HOST_PROCESS_RPC_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_HOST_PROCESS_RPC_MAX_WORKERS = 32
_HOST_PROCESS_RPC_MIN_FRAME_BYTES = 512
_HOST_PROCESS_RPC_QUEUE_SIZE = 4
_HOST_PROCESS_STDERR_MAX_BYTES = 1024 * 1024
_WORKFLOW_SITE_PACKAGES = "/workspace/.flocks/workflow/site-packages"
_TOOL_CANCEL_CHECKER_INSTALL_LOCK = threading.Lock()
_CANCEL_TRACE_INTERVAL_SECONDS = 0.05


class _RPCFrameTooLarge(ValueError):
    pass


class _InflightByteBudget:
    def __init__(self, limit: Optional[int]):
        self._limit = limit
        self._used = 0
        self._condition = threading.Condition()

    def acquire(self, size: int, stop: threading.Event) -> bool:
        if self._limit is None:
            return True
        if size > self._limit:
            return False
        with self._condition:
            while self._used + size > self._limit:
                if stop.is_set():
                    return False
                self._condition.wait(timeout=0.05)
            self._used += size
            return True

    def release(self, size: int) -> None:
        if self._limit is None:
            return
        with self._condition:
            self._used = max(0, self._used - size)
            self._condition.notify_all()

    def wake(self) -> None:
        with self._condition:
            self._condition.notify_all()


def _utf8_size_exceeds(text: str, limit: int) -> bool:
    if len(text) > limit:
        return True
    if text.isascii():
        return False
    size = 0
    for char in text:
        codepoint = ord(char)
        size += 1 if codepoint < 0x80 else 2 if codepoint < 0x800 else 3 if codepoint < 0x10000 else 4
        if size > limit:
            return True
    return False


def _contains_oversized_scalar(value: Any, limit: int, seen: Optional[set[int]] = None) -> bool:
    if isinstance(value, str):
        return _utf8_size_exceeds(value, limit)
    if isinstance(value, (bytes, bytearray)):
        return len(value) > limit
    if isinstance(value, dict):
        seen = seen or set()
        marker = id(value)
        if marker in seen:
            return False
        seen.add(marker)
        try:
            return any(
                _contains_oversized_scalar(key, limit, seen)
                or _contains_oversized_scalar(item, limit, seen)
                for key, item in value.items()
            )
        finally:
            seen.remove(marker)
    if isinstance(value, (list, tuple)):
        seen = seen or set()
        marker = id(value)
        if marker in seen:
            return False
        seen.add(marker)
        try:
            return any(_contains_oversized_scalar(item, limit, seen) for item in value)
        finally:
            seen.remove(marker)
    return False


def _json_line_with_limit(payload: Dict[str, Any], max_bytes: Optional[int]) -> str:
    if max_bytes is None:
        return json.dumps(payload, ensure_ascii=False, default=str) + "\n"
    if _contains_oversized_scalar(payload, max_bytes):
        raise _RPCFrameTooLarge(f"RPC message exceeds configured limit ({max_bytes} bytes)")
    buffer = io.StringIO()
    size = 1  # trailing newline
    encoder = json.JSONEncoder(ensure_ascii=False, default=str)
    for chunk in encoder.iterencode(payload):
        remaining = max_bytes - size
        if remaining < 0 or _utf8_size_exceeds(chunk, remaining):
            raise _RPCFrameTooLarge(f"RPC message exceeds configured limit ({max_bytes} bytes)")
        buffer.write(chunk)
        size += len(chunk) if chunk.isascii() else len(chunk.encode("utf-8"))
    buffer.write("\n")
    return buffer.getvalue()


def _drain_text_stream(
    stream: TextIO,
    chunks: list[str],
    max_bytes: int = _HOST_PROCESS_STDERR_MAX_BYTES,
) -> None:
    tail: deque[tuple[str, int]] = deque()
    retained_bytes = 0
    truncated = False
    try:
        while True:
            chunk = stream.read(8192)
            if chunk == "":
                break
            chunk_bytes = len(chunk.encode("utf-8", errors="replace"))
            tail.append((chunk, chunk_bytes))
            retained_bytes += chunk_bytes
            while retained_bytes > max_bytes and tail:
                _, removed_bytes = tail.popleft()
                retained_bytes -= removed_bytes
                truncated = True
    except Exception:
        pass
    if truncated:
        chunks.append(f"[stderr truncated to last {max_bytes} bytes]\n")
    chunks.extend(chunk for chunk, _ in tail)


class _ThreadScopedCancelChecker:
    def __init__(self, fallback: Optional[Callable[[], bool]]):
        self._fallback = fallback
        self._local = threading.local()

    def __call__(self) -> bool:
        stack = getattr(self._local, "stack", None)
        checker = stack[-1] if stack else self._fallback
        return bool(checker and checker())

    @contextlib.contextmanager
    def scope(self, checker: Optional[Callable[[], bool]]):
        stack = getattr(self._local, "stack", None)
        if stack is None:
            stack = []
            self._local.stack = stack
        stack.append(checker)
        try:
            yield
        finally:
            stack.pop()
            if not stack:
                del self._local.stack


def _legacy_registry_cancel_scope(registry: Any, checker: Optional[Callable[[], bool]]):
    if not hasattr(registry, "cancel_checker"):
        return contextlib.nullcontext()
    try:
        with _TOOL_CANCEL_CHECKER_INSTALL_LOCK:
            scoped_checker = getattr(registry, "cancel_checker", None)
            if not isinstance(scoped_checker, _ThreadScopedCancelChecker):
                scoped_checker = _ThreadScopedCancelChecker(scoped_checker)
                registry.cancel_checker = scoped_checker
        return scoped_checker.scope(checker)
    except Exception:
        return contextlib.nullcontext()


#: Names a node's code always has; a backend's service cannot take one of them.
_NODE_GLOBALS = frozenset({"__builtins__", "inputs", "outputs", "cancelled", "is_cancelled", "llm", "tool", "get_path"})


def _workflow_services(
    cancel_checker: Optional[Callable[[], bool]], response_limit: Optional[int] = None,
) -> Dict[str, Any]:
    """What python nodes are offered by name: the backend's (flocks.coordination.workflow_services)
    and ``scene_data``, the scene data service every installation has (flocks.scene_data).
    *response_limit*: the bytes an isolated node's bridge carries in one answer, where it has a limit."""
    from flocks.coordination import workflow_services
    from flocks.scene_data.client import WorkflowSceneData

    services = {
        name: service
        for name, service in workflow_services(cancel_checker).items()
        if isinstance(name, str) and name.isidentifier() and name not in _NODE_GLOBALS and name != "scene_data"
    }
    services["scene_data"] = WorkflowSceneData(cancel_checker, response_limit=response_limit)
    return services


def _exposed_methods(service: Any) -> Tuple[str, ...]:
    """The methods a node may call on a service: the ones it lists, none private."""
    return tuple(
        method for method in getattr(service, "exposed_methods", ())
        if isinstance(method, str) and method.isidentifier() and not method.startswith("_")
    )


def _service_specs(services: Dict[str, Any]) -> Dict[str, Any]:
    """For an isolated node: each service's name, callable methods, call time limit and whether the
    node checks its arguments are plain JSON before sending them (``rpc_strict_json``)."""
    specs: Dict[str, Any] = {}
    for name, service in services.items():
        timeout = getattr(service, "rpc_timeout_s", None)
        specs[name] = [
            list(_exposed_methods(service)),
            float(timeout) if timeout else None,
            bool(getattr(service, "rpc_strict_json", False)),
        ]
    return specs


@dataclass
class PythonExecRuntime(Runtime):
    """Trusted host-process runtime.

    This class intentionally is not a security sandbox. Untrusted workflow
    execution must use SandboxPythonExecRuntime plus authenticated entrypoints.
    """

    globals: Dict[str, Any] = field(default_factory=dict)
    tool_registry: Optional[Any] = None  # FlocksToolAdapter or compatible
    cancel_checker: Optional[Callable[[], bool]] = None
    cleanup_globals_after_execute: bool = False
    enable_cancel_trace: bool = True
    isolated_rpc_max_bytes: Optional[int] = _HOST_PROCESS_RPC_MAX_BYTES
    isolated_rpc_max_inflight_bytes: Optional[int] = _HOST_PROCESS_RPC_MAX_INFLIGHT_BYTES
    isolated_rpc_max_response_bytes: Optional[int] = _HOST_PROCESS_RPC_MAX_RESPONSE_BYTES
    isolated_rpc_max_workers: int = _HOST_PROCESS_RPC_MAX_WORKERS

    _RUNTIME_GLOBAL_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "__builtins__",
            "cancelled",
            "is_cancelled",
            "llm",
            "tool",
            "get_path",
        }
    )

    def execute(self, code: str, inputs: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        if not isinstance(code, str):
            raise NodeExecutionError(node_id="<runtime>", message=f"Code must be a string, got {type(code).__name__}")
        if not code.strip():
            raise NodeExecutionError(node_id="<runtime>", message="Code cannot be empty or whitespace-only")
        if not isinstance(inputs, dict):
            raise NodeExecutionError(node_id="<runtime>", message=f"Inputs must be a dict, got {type(inputs).__name__}")

        g = self.globals
        g["inputs"] = inputs
        g["outputs"] = {}

        checking = threading.local()

        def _cancel_requested() -> bool:
            # The line tracer below traces the checker too: on a line inside a
            # check the node itself started it would check again, re-entering
            # whatever the checker holds (the ownership lock is not reentrant,
            # and the whole server then waits on it). One check at a time.
            if getattr(checking, "active", False):
                return False
            checking.active = True
            try:
                return bool(self.cancel_checker and self.cancel_checker())
            except Exception:
                return False
            finally:
                checking.active = False

        if _cancel_requested():
            raise RunCancelledError("<runtime>")

        # Expose a cheap cooperative hook for workflow code, and also install
        # a line tracer so simple Python loops can be interrupted by UI stop.
        g["cancelled"] = _cancel_requested
        g["is_cancelled"] = _cancel_requested
        g["llm"] = get_lazy_llm(
            cancel_checker=self.cancel_checker,
            hook_context=llm_hook_context_from_registry(self.tool_registry),
        )
        reg = self.tool_registry or get_tool_registry()
        if hasattr(reg, "cancel_checker"):
            try:
                reg.cancel_checker = self.cancel_checker
            except Exception:
                pass
        g.setdefault("tool", ToolFacade(reg) if not isinstance(reg, ToolFacade) else reg)
        # What python nodes are offered by name: the backend's services and scene_data.
        for name, service in _workflow_services(self.cancel_checker).items():
            g[name] = service

        def get_path(path: str, data: Any = None) -> Any:
            if data is None:
                data = g.get("inputs", {})
            if path is None:
                return None
            p = str(path).strip()
            if not p:
                return None
            if p == "$":
                return data
            if p.startswith("$."):
                p = p[2:]
            cur: Any = data
            for part in p.split("."):
                if isinstance(cur, dict):
                    if part in cur:
                        cur = cur[part]
                    else:
                        return None
                elif isinstance(cur, list):
                    try:
                        idx = int(part)
                    except Exception:
                        return None
                    if 0 <= idx < len(cur):
                        cur = cur[idx]
                    else:
                        return None
                else:
                    return None
            return cur

        g.setdefault("get_path", get_path)

        buf = io.StringIO()
        previous_trace = None
        next_cancel_check = time.monotonic() + _CANCEL_TRACE_INTERVAL_SECONDS

        def _cancel_trace(_frame: Any, event: str, _arg: Any) -> Any:
            nonlocal next_cancel_check
            # Imports and computation can execute millions of Python lines.
            # The checker may cross a process boundary to verify ownership;
            # sample that I/O while keeping explicit tool/node checks immediate.
            if event == "line" and time.monotonic() >= next_cancel_check:
                if _cancel_requested():
                    raise RunCancelledError("<runtime>")
                next_cancel_check = time.monotonic() + _CANCEL_TRACE_INTERVAL_SECONDS
            return _cancel_trace

        try:
            try:
                if self.cancel_checker is not None and self.enable_cancel_trace:
                    previous_trace = sys.gettrace()
                    sys.settrace(_cancel_trace)
                with contextlib.redirect_stdout(buf):
                    exec(code, g, g)
            except SystemExit:
                # Node code called exit() / sys.exit() — treat as early return with
                # whatever has been written to outputs so far.  Do NOT propagate
                # SystemExit; that would kill the asyncio event loop.
                pass
            except RunCancelledError:
                raise
            except _FuturesTimeoutError:
                raise
            except SyntaxError as e:
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Syntax error in code at line {e.lineno}: {e.msg}",
                    stdout=buf.getvalue(),
                    traceback=tb_str,
                ) from e
            except AttributeError as e:
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                error_msg = f"AttributeError: {e}"
                if "'NoneType' object has no attribute" in str(e):
                    attr_name = str(e).split("'")[-2] if "'" in str(e) else "unknown"
                    error_msg += f"\n提示: 对象为 None，无法访问属性 '{attr_name}'。"
                raise NodeExecutionError(
                    node_id="<runtime>", message=error_msg, stdout=buf.getvalue(), traceback=tb_str
                ) from e
            except KeyError as e:
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Missing required input key: {e}",
                    stdout=buf.getvalue(),
                    traceback=tb_str,
                ) from e
            except NameError as e:
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Undefined variable or function: {e}",
                    stdout=buf.getvalue(),
                    traceback=tb_str,
                ) from e
            except TypeError as e:
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                error_msg = f"Type error during execution: {e}"
                raise NodeExecutionError(
                    node_id="<runtime>", message=error_msg, stdout=buf.getvalue(), traceback=tb_str
                ) from e
            except Exception as e:
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                error_msg = f"Runtime error ({type(e).__name__}): {e}"
                raise NodeExecutionError(
                    node_id="<runtime>", message=error_msg, stdout=buf.getvalue(), traceback=tb_str
                ) from e

            out_obj = g.get("outputs", {})
            if out_obj is None:
                out_obj = {}
            if not isinstance(out_obj, dict):
                raise NodeExecutionError(node_id="<runtime>", message="`outputs` must be a dict")
            return dict(out_obj), buf.getvalue()
        finally:
            if self.cancel_checker is not None and self.enable_cancel_trace:
                sys.settrace(previous_trace)
            if self.cleanup_globals_after_execute:
                for key in list(g.keys()):
                    if key not in self._RUNTIME_GLOBAL_KEYS:
                        g.pop(key, None)

    def reset(self) -> None:
        self.globals.clear()


@dataclass
class SandboxPythonExecRuntime(Runtime):
    """Execute workflow python code in sandbox via stdio RPC bridge."""

    sandbox: Dict[str, Any]
    tool_registry: Optional[Any] = None
    cancel_checker: Optional[Callable[[], bool]] = None

    def execute(self, code: str, inputs: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        if not isinstance(code, str):
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Code must be a string, got {type(code).__name__}",
            )
        if not code.strip():
            raise NodeExecutionError(
                node_id="<runtime>",
                message="Code cannot be empty or whitespace-only",
            )
        if not isinstance(inputs, dict):
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Inputs must be a dict, got {type(inputs).__name__}",
            )

        container_name = str(self.sandbox.get("container_name") or "").strip()
        if not container_name:
            raise NodeExecutionError(
                node_id="<runtime>",
                message="Sandbox runtime requires sandbox.container_name",
            )
        container_workdir = str(
            self.sandbox.get("container_workdir") or self.sandbox.get("workspace_dir") or "/workspace"
        ).strip()
        env = self.sandbox.get("env")
        if not isinstance(env, dict):
            env = {}
        token = uuid.uuid4().hex
        # One set of the backend's services for this execution: the node's
        # calls, one after another, reach the same objects.
        services = _workflow_services(self.cancel_checker)
        python_cmd = self._build_python_cmd(code=code, bridge_token=token, services=services)
        from flocks.sandbox.docker import SANDBOX_UMASK_PREFIX
        from flocks.sandbox.engine import resolve_docker_binary

        cmd = [
            resolve_docker_binary(),
            "exec",
            "-i",
            "-w",
            container_workdir,
        ]
        for k, v in env.items():
            cmd.extend(["-e", f"{k}={v}"])
        cmd.extend([container_name, "sh", "-lc", SANDBOX_UMASK_PREFIX + python_cmd])
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env={**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"},
            )
        except Exception as e:
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Sandbox execution failed to start: {e}",
            ) from e

        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            raise NodeExecutionError(node_id="<runtime>", message="Sandbox process stdio is unavailable")

        stderr_chunks: list[str] = []
        stderr_thread = threading.Thread(
            target=_drain_text_stream,
            args=(proc.stderr, stderr_chunks),
            name="wf-sandbox-stderr",
            daemon=True,
        )
        stderr_thread.start()

        final_payload: Optional[Dict[str, Any]] = None
        try:
            self._write_json_line(
                proc.stdin,
                {"type": "init", "token": token, "inputs": inputs},
            )

            while True:
                line = proc.stdout.readline()
                if line == "":
                    break
                if len(line) > _RPC_MAX_BYTES:
                    raise NodeExecutionError(node_id="<runtime>", message="Sandbox RPC message too large")
                msg = self._parse_json_line(line)
                if msg is None:
                    continue
                msg_type = str(msg.get("type") or "").strip().lower()
                if msg_type == "rpc":
                    resp = self._handle_rpc_request(msg=msg, token=token, services=services)
                    self._write_json_line(proc.stdin, resp)
                elif msg_type == "final" and msg.get("token") == token:
                    payload = msg.get("payload")
                    final_payload = payload if isinstance(payload, dict) else {}
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.stdout.close()
            except Exception:
                pass
            exit_code = proc.wait()
            stderr_thread.join(timeout=1.0)

        stderr_text = "".join(stderr_chunks)
        if exit_code != 0:
            msg = stderr_text.strip()
            if not msg:
                msg = f"Sandbox command exited with code {exit_code}"
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Sandbox execution failed: {msg}",
                stdout="",
                traceback=stderr_text,
            )

        if final_payload is None:
            raise NodeExecutionError(
                node_id="<runtime>",
                message="Sandbox execution did not produce final payload",
                stdout="",
                traceback=stderr_text,
            )

        stdout = str(final_payload.get("stdout") or "")
        err = final_payload.get("error")
        if err:
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Runtime error ({err.get('type', 'Exception')}): {err.get('message', '')}",
                stdout=stdout,
                traceback=str(err.get("traceback") or stderr_text or ""),
            )
        out_obj = final_payload.get("outputs", {})
        if out_obj is None:
            out_obj = {}
        if not isinstance(out_obj, dict):
            raise NodeExecutionError(node_id="<runtime>", message="`outputs` must be a dict")
        return out_obj, stdout

    def reset(self) -> None:
        # Stateless runtime; each execute call runs isolated command.
        return

    def _build_python_source(
        self,
        *,
        code: str,
        bridge_token: str,
        rpc_max_bytes: Optional[int] = _RPC_MAX_BYTES,
        extra_site_packages: str = _WORKFLOW_SITE_PACKAGES,
        services: Optional[Dict[str, Any]] = None,
    ) -> str:
        wrapped = f"""
import contextlib
import io
import json
import os
import sys
import threading
import traceback

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

outputs = {{}}
_MAX = {rpc_max_bytes!r}
_TOKEN = {json.dumps(bridge_token, ensure_ascii=False)}
_stdin_pending = bytearray()

def _read_json_line():
    if _MAX is None:
        line = sys.stdin.readline()
        if not line:
            raise RuntimeError("Bridge channel closed")
    else:
        while True:
            newline = _stdin_pending.find(b"\\n")
            if newline >= 0:
                if newline + 1 > _MAX:
                    raise RuntimeError("Bridge payload too large")
                raw_line = bytes(_stdin_pending[: newline + 1])
                del _stdin_pending[: newline + 1]
                break
            if len(_stdin_pending) > _MAX:
                raise RuntimeError("Bridge payload too large")
            chunk = os.read(sys.stdin.fileno(), 65536)
            if not chunk:
                raise RuntimeError("Bridge channel closed")
            _stdin_pending.extend(chunk)
        line = raw_line.decode("utf-8")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise RuntimeError("Bridge payload must be an object")
    return obj

def _fail_rpc_waiters(message):
    with _rpc_waiters_lock:
        waiters = list(_rpc_waiters.items())
    for req_id, waiter in waiters:
        waiter["response"] = {{
            "type": "rpc_result",
            "token": _TOKEN,
            "id": req_id,
            "ok": False,
            "error": message,
        }}
        waiter["event"].set()

def _read_rpc_responses():
    try:
        while True:
            resp = _read_json_line()
            req_id = str(resp.get("id") or "")
            with _rpc_waiters_lock:
                waiter = _rpc_waiters.get(req_id)
            if waiter is not None:
                waiter["response"] = resp
                waiter["event"].set()
    except Exception as exc:
        _fail_rpc_waiters(str(exc))

def _rpc_call(payload, timeout_s=None):
    global _rpc_seq
    with _rpc_seq_lock:
        _rpc_seq += 1
        req_id = str(_rpc_seq)
    waiter = {{"event": threading.Event(), "response": None}}
    with _rpc_waiters_lock:
        _rpc_waiters[req_id] = waiter
    req = {{
        "type": "rpc",
        "token": _TOKEN,
        "id": req_id,
        "rpc": dict(payload),
    }}
    try:
        # Serialize complete frames, while allowing multiple requests to be
        # in flight and responses to arrive out of order.
        _out = sys.__stdout__ if getattr(sys, "__stdout__", None) is not None else sys.stdout
        with _rpc_write_lock:
            _out.write(json.dumps(req, ensure_ascii=False, default=str) + "\\n")
            _out.flush()
        if not waiter["event"].wait(timeout_s):
            raise TimeoutError("Workflow host capability timed out")
        resp = waiter["response"] or {{}}
    finally:
        with _rpc_waiters_lock:
            _rpc_waiters.pop(req_id, None)
    if (
        resp.get("type") != "rpc_result"
        or resp.get("token") != _TOKEN
        or str(resp.get("id")) != req_id
    ):
        raise RuntimeError("Invalid RPC response frame")
    if not resp.get("ok", False):
        raise RuntimeError(str(resp.get("error") or "Bridge request failed"))
    return resp.get("output")

def _cancel_requested():
    return bool(_rpc_call({{"kind": "cancelled"}}))

init = _read_json_line()
if init.get("type") != "init" or init.get("token") != _TOKEN:
    raise RuntimeError("Invalid init frame")
inputs = init.get("inputs", {{}})
if not isinstance(inputs, dict):
    raise RuntimeError("inputs must be an object")
_retained_fd_keys = inputs.pop("_process_retained_fd_keys", [])
if not isinstance(_retained_fd_keys, list):
    raise RuntimeError("retained fd keys must be a list")
for _retained_fd_key in _retained_fd_keys:
    if isinstance(_retained_fd_key, str) and _retained_fd_key in inputs:
        inputs[_retained_fd_key] = os.open(os.devnull, os.O_RDWR)
_rpc_seq = 0
_rpc_seq_lock = threading.Lock()
_rpc_write_lock = threading.Lock()
_rpc_waiters_lock = threading.Lock()
_rpc_waiters = {{}}
_rpc_reader_thread = threading.Thread(target=_read_rpc_responses, daemon=True)
_rpc_reader_thread.start()

class _ToolProxy:
    def run(self, name, **kwargs):
        return _rpc_call({{"kind": "tool", "name": name, "kwargs": kwargs}})

    def run_safe(self, name, **kwargs):
        return _rpc_call({{"kind": "tool_safe", "name": name, "kwargs": kwargs}})

# What crosses to the host unchanged: JSON's own types.  A strict service refuses anything else here
# (a key that is not text, a date, text that is not Unicode) as it would refuse it in-process.
def _plain_json(value, where):
    stack, seen = [value], set()
    while stack:
        item = stack.pop()
        if item is None or isinstance(item, (bool, int)):
            continue
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise RuntimeError("invalid_argument: %s: text holds an unpaired surrogate (U+D800 to U+DFFF)"
                                   % where) from None
            continue
        if isinstance(item, float):
            if item != item or item in (float("inf"), float("-inf")):
                raise RuntimeError("invalid_argument: %s: %r is not a JSON number" % (where, item))
            continue
        if isinstance(item, (dict, list, tuple)):
            if id(item) in seen:
                continue
            seen.add(id(item))
            if isinstance(item, dict):
                for key, inner in item.items():
                    if not isinstance(key, str):
                        raise RuntimeError("invalid_argument: %s: object keys are strings, not %s"
                                           % (where, type(key).__name__))
                    stack.append(key)
                    stack.append(inner)
            else:
                stack.extend(item)
            continue
        raise RuntimeError("invalid_argument: %s: a %s is not a JSON value" % (where, type(item).__name__))

# A backend's service, reached through the host: only the methods it exposes.
class _ServiceProxy:
    def __init__(self, name, methods, timeout_s, strict=False):
        self._name = name
        self._methods = frozenset(methods)
        self._timeout_s = timeout_s
        self._strict = strict

    def __getattr__(self, method):
        if method.startswith("_") or method not in self._methods:
            raise AttributeError(f"{{self._name}}.{{method}} is not available")

        def call(*args, **kwargs):
            if self._strict:
                _plain_json([list(args), kwargs], self._name + "." + method)
            return _rpc_call({{"kind": "service", "service": self._name, "method": method,
                              "args": list(args), "kwargs": kwargs}}, timeout_s=self._timeout_s)

        return call

class _LLMProxy:
    def ask(
        self,
        prompt,
        temperature=0.2,
        model=None,
        provider_id=None,
        timeout_s=None,
        max_retries=0,
        retry_delay_s=1.0,
    ):
        return _rpc_call({{
            "kind": "llm",
            "prompt": prompt,
            "temperature": temperature,
            "model": model,
            "provider_id": provider_id,
            "timeout_s": timeout_s,
            "max_retries": max_retries,
            "retry_delay_s": retry_delay_s,
        }})

def get_path(path, data=None):
    if data is None:
        data = inputs
    if path is None:
        return None
    p = str(path).strip()
    if not p:
        return None
    if p == "$":
        return data
    if p.startswith("$."):
        p = p[2:]
    cur = data
    for part in p.split("."):
        if isinstance(cur, dict):
            if part in cur:
                cur = cur[part]
            else:
                return None
        elif isinstance(cur, list):
            try:
                idx = int(part)
            except Exception:
                return None
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return None
        else:
            return None
    return cur

g = {{
    "inputs": inputs,
    "outputs": outputs,
    "cancelled": _cancel_requested,
    "is_cancelled": _cancel_requested,
    "get_path": get_path,
    "tool": _ToolProxy(),
    "llm": _LLMProxy(),
}}
for _service_name, (_service_methods, _service_timeout, _service_strict) in {_service_specs(services or {})!r}.items():
    g[_service_name] = _ServiceProxy(_service_name, _service_methods, _service_timeout, _service_strict)

_extra_site = {json.dumps(extra_site_packages, ensure_ascii=False)}
if _extra_site and os.path.isdir(_extra_site) and _extra_site not in sys.path:
    sys.path.insert(0, _extra_site)

buf = io.StringIO()
payload = {{"outputs": {{}}, "stdout": "", "error": None}}
try:
    try:
        with contextlib.redirect_stdout(buf):
            exec({json.dumps(code, ensure_ascii=False)}, g, g)
    except SystemExit:
        pass
    out = g.get("outputs", {{}})
    if out is None:
        out = {{}}
    if not isinstance(out, dict):
        raise TypeError("`outputs` must be a dict")
    payload["outputs"] = out
except Exception as e:
    payload["error"] = {{
        "type": type(e).__name__,
        "message": str(e),
        "traceback": traceback.format_exc(),
    }}
finally:
    payload["stdout"] = buf.getvalue()

sys.stdout.write(json.dumps({{"type": "final", "token": _TOKEN, "payload": payload}}, ensure_ascii=False) + "\\n")
sys.stdout.flush()
"""
        return wrapped

    def _build_python_cmd(
        self,
        *,
        code: str,
        bridge_token: str,
        rpc_max_bytes: Optional[int] = _RPC_MAX_BYTES,
        extra_site_packages: str = _WORKFLOW_SITE_PACKAGES,
        python_executable: str = "python3",
        services: Optional[Dict[str, Any]] = None,
    ) -> str:
        wrapped = self._build_python_source(
            code=code,
            bridge_token=bridge_token,
            rpc_max_bytes=rpc_max_bytes,
            extra_site_packages=extra_site_packages,
            services=services,
        )
        return f"{shlex.quote(python_executable)} -I -c {shlex.quote(wrapped)}"

    def _write_json_line(
        self,
        stream: TextIO,
        payload: Dict[str, Any],
        *,
        max_bytes: Optional[int] = None,
    ) -> None:
        stream.write(_json_line_with_limit(payload, max_bytes))
        stream.flush()

    def _parse_json_line(self, raw_line: str) -> Optional[Dict[str, Any]]:
        text = (raw_line or "").strip()
        if not text:
            return None
        try:
            obj = json.loads(text)
        except Exception:
            return None
        return obj if isinstance(obj, dict) else None

    def _handle_rpc_request(
        self,
        *,
        msg: Dict[str, Any],
        token: str,
        cancel_checker: Optional[Callable[[], bool]] = None,
        services: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        req_id = str(msg.get("id") or "")
        if msg.get("token") != token:
            return {"type": "rpc_result", "token": token, "id": req_id, "ok": False, "error": "Invalid bridge token"}
        rpc = msg.get("rpc")
        if not isinstance(rpc, dict):
            return {"type": "rpc_result", "token": token, "id": req_id, "ok": False, "error": "Invalid RPC payload"}

        kind = str(rpc.get("kind") or "").strip().lower()
        effective_cancel_checker = self.cancel_checker if cancel_checker is None else cancel_checker
        try:
            if kind == "cancelled":
                output = bool(effective_cancel_checker and effective_cancel_checker())
                return {"type": "rpc_result", "token": token, "id": req_id, "ok": True, "output": output}

            if kind == "service":
                name = str(rpc.get("service") or "")
                method = str(rpc.get("method") or "")
                service = (services or {}).get(name)
                if service is None or method not in _exposed_methods(service):
                    raise RuntimeError(f"{name}.{method} is not available in this installation")
                args = rpc.get("args") or []
                kwargs = rpc.get("kwargs") or {}
                if not isinstance(args, list) or not isinstance(kwargs, dict):
                    raise RuntimeError("Service call arguments must be a list and a mapping")
                output = getattr(service, method)(*args, **kwargs)
                return {"type": "rpc_result", "token": token, "id": req_id, "ok": True, "output": output}

            if kind in ("tool", "tool_safe"):
                name = str(rpc.get("name") or "").strip()
                if not name:
                    raise RuntimeError("Tool name is required")
                if name == "run_workflow":
                    raise RuntimeError("Tool 'run_workflow' is not available inside workflow sandbox bridge")
                kwargs = rpc.get("kwargs", {})
                if not isinstance(kwargs, dict):
                    raise RuntimeError("Tool kwargs must be an object")
                registry = self.tool_registry or get_tool_registry()
                cancel_scope = contextlib.nullcontext()
                with_cancel_checker = getattr(registry, "with_cancel_checker", None)
                if callable(with_cancel_checker):
                    try:
                        registry = with_cancel_checker(effective_cancel_checker)
                    except Exception:
                        cancel_scope = _legacy_registry_cancel_scope(registry, effective_cancel_checker)
                else:
                    cancel_scope = _legacy_registry_cancel_scope(registry, effective_cancel_checker)
                with cancel_scope:
                    if kind == "tool_safe":
                        output = registry.run_safe(name, **kwargs)
                    else:
                        output = registry.run(name, **kwargs)
                return {"type": "rpc_result", "token": token, "id": req_id, "ok": True, "output": output}

            if kind == "llm":
                prompt = rpc.get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    raise RuntimeError("LLM prompt is required")
                temperature_raw = rpc.get("temperature", 0.2)
                try:
                    temperature = float(temperature_raw)
                except Exception:
                    temperature = 0.2
                model = rpc.get("model")
                provider_id = rpc.get("provider_id")
                timeout_raw = rpc.get("timeout_s")
                max_retries_raw = rpc.get("max_retries", 0)
                retry_delay_raw = rpc.get("retry_delay_s", 1.0)
                if model is not None and not isinstance(model, str):
                    raise RuntimeError("LLM model must be a string when provided")
                if provider_id is not None and not isinstance(provider_id, str):
                    raise RuntimeError("LLM provider_id must be a string when provided")
                timeout_s = None
                if timeout_raw is not None:
                    try:
                        timeout_s = float(timeout_raw)
                    except Exception as exc:
                        raise RuntimeError("LLM timeout_s must be a number when provided") from exc
                try:
                    max_retries = int(max_retries_raw)
                except Exception as exc:
                    raise RuntimeError("LLM max_retries must be an integer when provided") from exc
                try:
                    retry_delay_s = float(retry_delay_raw)
                except Exception as exc:
                    raise RuntimeError("LLM retry_delay_s must be a number when provided") from exc
                output = get_lazy_llm(
                    cancel_checker=effective_cancel_checker,
                    hook_context=llm_hook_context_from_registry(self.tool_registry),
                ).ask(
                    prompt,
                    temperature=temperature,
                    model=model,
                    provider_id=provider_id,
                    timeout_s=timeout_s,
                    max_retries=max_retries,
                    retry_delay_s=retry_delay_s,
                )
                return {"type": "rpc_result", "token": token, "id": req_id, "ok": True, "output": output}

            raise RuntimeError(f"Unknown RPC kind: {kind}")
        except Exception as e:
            return {"type": "rpc_result", "token": token, "id": req_id, "ok": False, "error": str(e)}


@dataclass
class HostProcessPythonExecRuntime(SandboxPythonExecRuntime):
    """Run one trusted Python node in a short-lived host subprocess.

    Tool and LLM calls are bridged back to the configured parent registry,
    while allocations made by node code live in the child and are returned to
    the OS when it exits. Cancellation terminates the child instead of leaving
    an unkillable workflow thread behind.
    """

    sandbox: Dict[str, Any] = field(default_factory=dict)
    inherited_fd_keys: Tuple[str, ...] = ()
    retained_fd_keys: Tuple[str, ...] = ()
    rpc_max_bytes: Optional[int] = _HOST_PROCESS_RPC_MAX_BYTES
    rpc_max_inflight_bytes: Optional[int] = _HOST_PROCESS_RPC_MAX_INFLIGHT_BYTES
    rpc_max_response_bytes: Optional[int] = _HOST_PROCESS_RPC_MAX_RESPONSE_BYTES
    rpc_max_workers: int = _HOST_PROCESS_RPC_MAX_WORKERS

    def execute(self, code: str, inputs: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        if not isinstance(code, str):
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Code must be a string, got {type(code).__name__}",
            )
        if not code.strip():
            raise NodeExecutionError(node_id="<runtime>", message="Code cannot be empty or whitespace-only")
        if not isinstance(inputs, dict):
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Inputs must be a dict, got {type(inputs).__name__}",
            )

        rpc_max_bytes = self.rpc_max_bytes
        if rpc_max_bytes is not None:
            if type(rpc_max_bytes) is not int or rpc_max_bytes <= 0:
                raise NodeExecutionError(node_id="<runtime>", message="rpc_max_bytes must be None or a positive integer")
        rpc_max_inflight_bytes = self.rpc_max_inflight_bytes
        if rpc_max_inflight_bytes is not None:
            if type(rpc_max_inflight_bytes) is not int or rpc_max_inflight_bytes <= 0:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message="rpc_max_inflight_bytes must be None or a positive integer",
                )
            if rpc_max_bytes is not None and rpc_max_bytes > rpc_max_inflight_bytes:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message="rpc_max_bytes cannot exceed rpc_max_inflight_bytes",
                )
        rpc_max_workers = self.rpc_max_workers
        if type(rpc_max_workers) is not int or not 1 <= rpc_max_workers <= _HOST_PROCESS_RPC_MAX_WORKERS:
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"rpc_max_workers must be an integer between 1 and {_HOST_PROCESS_RPC_MAX_WORKERS}",
            )
        rpc_frame_limit = rpc_max_bytes if rpc_max_bytes is not None else rpc_max_inflight_bytes
        if rpc_frame_limit is not None and rpc_frame_limit < _HOST_PROCESS_RPC_MIN_FRAME_BYTES:
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"effective RPC frame limit must be at least {_HOST_PROCESS_RPC_MIN_FRAME_BYTES} bytes",
            )
        rpc_max_response_bytes = self.rpc_max_response_bytes
        if rpc_max_response_bytes is not None:
            if type(rpc_max_response_bytes) is not int or rpc_max_response_bytes <= 0:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message="rpc_max_response_bytes must be None or a positive integer",
                )
        response_limits = [limit for limit in (rpc_frame_limit, rpc_max_response_bytes) if limit is not None]
        rpc_response_limit = min(response_limits) if response_limits else None
        if rpc_response_limit is not None and rpc_response_limit < _HOST_PROCESS_RPC_MIN_FRAME_BYTES:
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"effective RPC response limit must be at least {_HOST_PROCESS_RPC_MIN_FRAME_BYTES} bytes",
            )
        if rpc_max_inflight_bytes is not None:
            if rpc_response_limit is None:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message="RPC responses must have a size limit when rpc_max_inflight_bytes is configured",
                )
            if rpc_response_limit * rpc_max_workers > rpc_max_inflight_bytes:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message="rpc_max_response_bytes and rpc_max_workers exceed rpc_max_inflight_bytes",
                )

        bridge_closed = threading.Event()

        def _rpc_cancel_requested() -> bool:
            return bridge_closed.is_set() or self._cancel_requested()

        # One set of the backend's services for this execution: the node's
        # calls, one after another, reach the same objects.
        services = _workflow_services(_rpc_cancel_requested, rpc_response_limit)

        inherited_fds = self._resolve_inherited_fds(inputs)
        retained_fds = self._resolve_retained_fds(inputs)
        managed_fds = tuple(dict.fromkeys((*inherited_fds, *retained_fds.values())))
        child_inputs = dict(inputs)
        if retained_fds:
            child_inputs["_process_retained_fd_keys"] = list(retained_fds)
        if self._cancel_requested():
            self._close_parent_fds(managed_fds)
            raise RunCancelledError("<runtime>")
        token = uuid.uuid4().hex
        package_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        popen_kwargs: Dict[str, Any] = {}
        if inherited_fds:
            if os.name == "nt":
                self._close_parent_fds(managed_fds)
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message="Inherited workflow file descriptors are not supported on Windows",
                )
            popen_kwargs["pass_fds"] = inherited_fds

        script_path: Optional[str] = None
        if sys.platform == "win32":
            python_source = self._build_python_source(
                code=code,
                bridge_token=token,
                rpc_max_bytes=rpc_max_bytes,
                extra_site_packages=package_root,
                services=services,
            )
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".py",
                delete=False,
            ) as script:
                script.write(python_source)
                script_path = script.name
            process_args = [sys.executable, "-I", script_path]
        else:
            python_cmd = self._build_python_cmd(
                code=code,
                bridge_token=token,
                rpc_max_bytes=rpc_max_bytes,
                extra_site_packages=package_root,
                python_executable=sys.executable,
                services=services,
            )
            process_args = ["sh", "-lc", python_cmd]

        try:
            proc = subprocess.Popen(
                process_args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env={**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"},
                start_new_session=(os.name != "nt"),
                **popen_kwargs,
            )
        except Exception as exc:
            self._remove_temp_script(script_path)
            self._close_parent_fds(managed_fds)
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Isolated host execution failed to start: {exc}",
            ) from exc

        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            self._terminate_process(proc)
            self._remove_temp_script(script_path)
            self._close_parent_fds(managed_fds)
            raise NodeExecutionError(node_id="<runtime>", message="Isolated process stdio is unavailable")

        stderr_chunks: list[str] = []
        stderr_thread = threading.Thread(
            target=_drain_text_stream,
            args=(proc.stderr, stderr_chunks),
            name="wf-process-stderr",
            daemon=True,
        )
        stderr_thread.start()

        stdout_reader_stop = threading.Event()
        bridge_errors: list[str] = []
        inflight_budget = _InflightByteBudget(rpc_max_inflight_bytes)
        response_budget = _InflightByteBudget(rpc_max_inflight_bytes)
        stdout_lines: queue.Queue[Optional[tuple[bytes, int]]] = queue.Queue(
            maxsize=min(rpc_max_workers, _HOST_PROCESS_RPC_QUEUE_SIZE)
        )

        def _queue_stdout_line(line: Optional[tuple[bytes, int]]) -> bool:
            while not stdout_reader_stop.is_set():
                try:
                    stdout_lines.put(line, timeout=0.05)
                    return True
                except queue.Full:
                    continue
            return False

        def _read_stdout() -> None:
            try:
                while True:
                    if rpc_frame_limit is None:
                        raw_line = proc.stdout.buffer.readline()
                    else:
                        raw_line = proc.stdout.buffer.readline(rpc_frame_limit + 1)
                    if raw_line == b"":
                        break
                    frame_bytes = len(raw_line)
                    if rpc_frame_limit is not None and frame_bytes > rpc_frame_limit:
                        bridge_errors.append(
                            f"Isolated host RPC message exceeds configured limit ({rpc_frame_limit} bytes)"
                        )
                        break
                    if not inflight_budget.acquire(frame_bytes, stdout_reader_stop):
                        return
                    if not _queue_stdout_line((raw_line, frame_bytes)):
                        inflight_budget.release(frame_bytes)
                        return
            except Exception as exc:
                bridge_errors.append(f"Isolated host RPC bridge read failed: {exc}")
            finally:
                bridge_closed.set()
                _queue_stdout_line(None)

        stdout_thread = threading.Thread(
            target=_read_stdout,
            name="wf-process-stdout",
            daemon=True,
        )
        stdout_thread.start()

        final_payload: Optional[Dict[str, Any]] = None
        cancelled = False
        stdin_lock = threading.Lock()
        rpc_slots = threading.BoundedSemaphore(rpc_max_workers)
        rpc_pool = _ThreadPoolExecutor(
            max_workers=rpc_max_workers,
            thread_name_prefix="wf-process-rpc",
        )

        def _handle_rpc(message: Dict[str, Any], request_bytes: int) -> None:
            response_reservation = rpc_response_limit or 0
            response_reserved = False
            try:
                if not response_budget.acquire(response_reservation, bridge_closed):
                    return
                response_reserved = True
                response = self._handle_rpc_request(
                    msg=message,
                    token=token,
                    cancel_checker=_rpc_cancel_requested,
                    services=services,
                )
                response_error: Optional[str] = None
                try:
                    response_line = _json_line_with_limit(response, rpc_response_limit)
                except _RPCFrameTooLarge:
                    response_error = "RPC response exceeds configured limit"
                except Exception as exc:
                    response_error = f"RPC response serialization failed ({type(exc).__name__})"
                finally:
                    response = None
                if response_error is not None:
                    try:
                        response_line = _json_line_with_limit(
                            {
                                "type": "rpc_result",
                                "token": token,
                                "id": str(message.get("id") or ""),
                                "ok": False,
                                "error": response_error,
                            },
                            rpc_response_limit,
                        )
                    except ValueError:
                        return
                try:
                    with stdin_lock:
                        if not bridge_closed.is_set() and proc.poll() is None:
                            proc.stdin.write(response_line)
                            proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    return
            finally:
                if response_reserved:
                    response_budget.release(response_reservation)
                inflight_budget.release(request_bytes)
                rpc_slots.release()

        try:
            try:
                self._write_json_line(
                    proc.stdin,
                    {"type": "init", "token": token, "inputs": child_inputs},
                    max_bytes=rpc_frame_limit,
                )
            except _RPCFrameTooLarge as exc:
                bridge_errors.append(str(exc))
                self._terminate_process(proc)
            while True:
                if self._cancel_requested():
                    cancelled = True
                    self._terminate_process(proc)
                    break
                try:
                    item = stdout_lines.get(timeout=0.05)
                except queue.Empty:
                    continue
                if item is None:
                    break
                raw_line, frame_bytes = item
                release_frame = True
                try:
                    line = raw_line.decode(proc.stdout.encoding or "utf-8")
                    msg = self._parse_json_line(line)
                    if msg is None:
                        continue
                    msg_type = str(msg.get("type") or "").strip().lower()
                    if msg_type == "rpc":
                        slot_acquired = False
                        while not slot_acquired:
                            slot_acquired = rpc_slots.acquire(timeout=0.05)
                            if slot_acquired:
                                break
                            if self._cancel_requested():
                                cancelled = True
                                self._terminate_process(proc)
                                break
                            if proc.poll() is not None:
                                bridge_closed.set()
                                break
                            if bridge_closed.is_set():
                                break
                        if cancelled:
                            break
                        if not slot_acquired:
                            continue
                        if bridge_closed.is_set():
                            rpc_slots.release()
                            continue
                        try:
                            rpc_pool.submit(_handle_rpc, msg, frame_bytes)
                            release_frame = False
                        except Exception:
                            rpc_slots.release()
                            raise
                    elif msg_type == "final" and msg.get("token") == token:
                        payload = msg.get("payload")
                        final_payload = payload if isinstance(payload, dict) else {}
                finally:
                    if release_frame:
                        inflight_budget.release(frame_bytes)
        finally:
            bridge_closed.set()
            stdout_reader_stop.set()
            inflight_budget.wake()
            response_budget.wake()
            rpc_pool.shutdown(
                wait=final_payload is not None and not cancelled,
                cancel_futures=True,
            )
            try:
                with stdin_lock:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.poll() is None:
                self._terminate_process(proc)
            exit_code = proc.wait()
            stdout_thread.join(timeout=1.0)
            stderr_thread.join(timeout=1.0)
            try:
                proc.stdout.close()
            except Exception:
                pass
            try:
                proc.stderr.close()
            except Exception:
                pass
            self._remove_temp_script(script_path)

        stderr_text = "".join(stderr_chunks)
        if cancelled:
            self._close_parent_fds(managed_fds)
            raise RunCancelledError("<runtime>")
        if bridge_errors:
            self._close_parent_fds(managed_fds)
            raise NodeExecutionError(
                node_id="<runtime>",
                message=bridge_errors[0],
                traceback=stderr_text,
            )
        if exit_code != 0:
            self._close_parent_fds(managed_fds)
            message = stderr_text.strip() or f"Isolated command exited with code {exit_code}"
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Isolated host execution failed: {message}",
                traceback=stderr_text,
            )
        if final_payload is None:
            self._close_parent_fds(managed_fds)
            raise NodeExecutionError(
                node_id="<runtime>",
                message="Isolated host execution did not produce final payload",
                traceback=stderr_text,
            )

        stdout = str(final_payload.get("stdout") or "")
        error = final_payload.get("error")
        if error:
            self._close_parent_fds(managed_fds)
            raise NodeExecutionError(
                node_id="<runtime>",
                message=f"Runtime error ({error.get('type', 'Exception')}): {error.get('message', '')}",
                stdout=stdout,
                traceback=str(error.get("traceback") or stderr_text or ""),
            )
        outputs = final_payload.get("outputs", {})
        if outputs is None:
            outputs = {}
        if not isinstance(outputs, dict):
            self._close_parent_fds(managed_fds)
            raise NodeExecutionError(node_id="<runtime>", message="`outputs` must be a dict")
        for key, fd in retained_fds.items():
            outputs[key] = fd
        return outputs, stdout

    def _cancel_requested(self) -> bool:
        try:
            return bool(self.cancel_checker and self.cancel_checker())
        except Exception:
            return False

    def _resolve_inherited_fds(self, inputs: Dict[str, Any]) -> Tuple[int, ...]:
        fds: list[int] = []
        for key in self.inherited_fd_keys:
            value = inputs.get(key)
            if value is None or (type(value) is int and value < 0):
                continue
            if type(value) is not int:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Process-isolated node requires an integer fd input: {key}",
                )
            try:
                os.fstat(value)
            except OSError as exc:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Process-isolated node received a closed fd input: {key}",
                ) from exc
            if value not in fds:
                fds.append(value)
        return tuple(fds)

    def _resolve_retained_fds(self, inputs: Dict[str, Any]) -> Dict[str, int]:
        fds: Dict[str, int] = {}
        for key in self.retained_fd_keys:
            value = inputs.get(key)
            if value is None or (type(value) is int and value < 0):
                continue
            if type(value) is not int:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Process-isolated node requires an integer retained fd input: {key}",
                )
            try:
                os.fstat(value)
            except OSError as exc:
                raise NodeExecutionError(
                    node_id="<runtime>",
                    message=f"Process-isolated node received a closed retained fd input: {key}",
                ) from exc
            fds[key] = value
        return fds

    @staticmethod
    def _close_parent_fds(fds: Tuple[int, ...]) -> None:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass

    @staticmethod
    def _remove_temp_script(path: Optional[str]) -> None:
        if not path:
            return
        try:
            os.remove(path)
        except OSError:
            pass

    @staticmethod
    def _terminate_process(proc: subprocess.Popen[str]) -> None:
        if proc.poll() is not None:
            return
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            except PermissionError as signal_error:
                # macOS can report EPERM after the last group member exits.
                # Confirm and reap that exit; a live child must still fail.
                try:
                    proc.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    raise signal_error from None
                return
        else:
            proc.terminate()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            if os.name != "nt":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError as signal_error:
                    try:
                        proc.wait(timeout=0.05)
                    except subprocess.TimeoutExpired:
                        raise signal_error from None
            else:
                proc.kill()
            proc.wait()


@dataclass
class PythonREPLRuntime(Runtime):
    _repl: Optional[object] = None

    def __post_init__(self) -> None:
        if self._repl is None:
            try:
                from langchain_experimental.utilities import PythonREPL  # type: ignore
            except Exception as e:
                raise RuntimeError(
                    "LangChain PythonREPL is not available. Install: langchain and langchain-experimental."
                ) from e
            self._repl = PythonREPL()

    def execute(self, code: str, inputs: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        assert self._repl is not None
        marker = "__WF_OUTPUTS__:"
        inputs_json = json.dumps(inputs, ensure_ascii=False, default=str)
        wrapped = (
            f"import json as __json\n"
            f"inputs = __json.loads({inputs_json!r})\n"
            f"outputs = {{}}\n"
            f"{code}\n"
            f"print({marker!r} + __json.dumps(outputs, ensure_ascii=False, default=str))\n"
        )
        try:
            out = self._repl.run(wrapped)  # type: ignore[attr-defined]
            stdout = "" if out is None else str(out)
        except Exception as e:
            raise NodeExecutionError(node_id="<runtime>", message=str(e)) from e
        outputs: Dict[str, Any] = {}
        for line in stdout.splitlines():
            if line.startswith(marker):
                payload = line[len(marker) :]
                try:
                    obj = json.loads(payload) if payload else {}
                except Exception:
                    obj = {}
                if isinstance(obj, dict):
                    outputs = obj
        cleaned_lines = [ln for ln in stdout.splitlines() if not ln.startswith(marker)]
        cleaned_stdout = "\n".join(cleaned_lines)
        if stdout.endswith("\n"):
            cleaned_stdout += "\n"
        return outputs, cleaned_stdout

    def reset(self) -> None:
        self._repl = None
        self.__post_init__()
