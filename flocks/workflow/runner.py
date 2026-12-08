"""High-level workflow runner for host integration."""

from __future__ import annotations

import asyncio
import functools
import gc
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Literal, Optional, Union

from flocks.config.config import Config
from flocks.sandbox.config import resolve_sandbox_mode
from flocks.sandbox.context import resolve_sandbox_context
from ._async_runtime import DEFAULT_LLM_MAX_CONCURRENCY, configure_llm_concurrency
from .errors import FlocksWorkflowError, RunCancelledError, RunTimeoutError, WorkflowValidationError
from .io import dump_workflow, load_workflow
from .validation import validate_workflow_python
from .compiler import default_exec_path, compile_workflow, workflow_has_logic_nodes
from .execution_plan import (
    WorkflowExecutionPlan,
    build_workflow_execution_plan,
    resolve_workflow_dataflow_mode,
)
from .models import Workflow
from .engine import WorkflowEngine
from .repl_runtime import PythonExecRuntime, SandboxPythonExecRuntime
from .tools import get_tool_registry
from .requirements import RequirementsInstaller, SandboxRequirementsInstaller
from .workflow_lint import is_schema_lint_error
from .logging_config import setup_workflow_logging


_logger = logging.getLogger("flocks.workflow.runner")



# ---------------------------------------------------------------------------
# Config cache – avoids spawning a new event-loop (and its self-pipe FDs) on
# every workflow execution when run_workflow() is called from a thread pool
# worker (e.g. via asyncio.to_thread()).  Each asyncio.run() call inside a
# thread creates a _UnixSelectorEventLoop whose socketpair FDs are normally
# closed, but under high concurrency (8+ syslog workers) the repeated
# create/destroy cycle can exhaust the process fd limit before GC runs,
# triggering [Errno 24] Too many open files and the cascade of
# AttributeError: '_UnixSelectorEventLoop' has no attribute '_ssock'.
# A 30-second TTL is a reasonable balance: config changes are uncommon,
# and the short window means a reload never lags by more than 30 s.
# ---------------------------------------------------------------------------
_config_cache: Dict[str, Any] = {}
_config_cache_ts: float = 0.0
_config_cache_ttl: float = 30.0
_config_cache_lock = threading.Lock()


def _run_coro_sync(coro):
    """Run async coroutine from sync context safely."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    # We are already inside an event loop, so run coroutine in a worker thread.
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(asyncio.run, coro)
        return future.result()


class _ConfigUnavailable(dict):
    """An empty configuration standing in for one that could not be read.

    Callers that only read optional settings use it as the empty mapping it
    is; one deciding where code may run tells it apart from a configuration
    that really sets nothing.
    """


def _load_config_data() -> Dict[str, Any]:
    """Load merged config data with a short-lived TTL cache.

    Calling ``asyncio.run()`` (via ``_run_coro_sync``) inside a thread-pool
    worker creates a temporary event loop each time.  Under high-frequency
    syslog loads the repeated creation / teardown of those loops can exhaust
    the process file-descriptor limit.  The cache amortises that cost: the
    coroutine is only executed once per ``_config_cache_ttl`` seconds.
    """
    global _config_cache, _config_cache_ts

    now = time.monotonic()
    with _config_cache_lock:
        if now - _config_cache_ts < _config_cache_ttl and _config_cache:
            return dict(_config_cache)

    try:
        cfg = _run_coro_sync(Config.get())
    except Exception as exc:
        _logger.debug("workflow runtime: failed to load config (%s)", type(exc).__name__)
        with _config_cache_lock:
            if not _config_cache:
                return _ConfigUnavailable()
            return dict(_config_cache)

    result: Dict[str, Any] = {}
    if hasattr(cfg, "model_dump"):
        try:
            dumped = cfg.model_dump(by_alias=True, exclude_none=True, mode="json")
            if isinstance(dumped, dict):
                result = dumped
        except Exception as exc:
            # Not cached, and not an empty configuration: the next call tries again.
            _logger.debug("workflow runtime: failed to dump config (%s)", type(exc).__name__)
            return _ConfigUnavailable()

    with _config_cache_lock:
        _config_cache = result
        _config_cache_ts = time.monotonic()
        # Return a shallow copy on this cold path too, mirroring the hit
        # path above.  Without it the very first caller would receive the
        # exact ``_config_cache`` dict and a top-level mutation on their
        # "snapshot" would leak into every subsequent cached read.
        return dict(_config_cache)


def _resolve_workflow_llm_concurrency(config_data: Optional[Dict[str, Any]]) -> int:
    """Read ``workflow.llm.max_concurrency`` (0 = unlimited) with the built-in default."""
    workflow_cfg = config_data.get("workflow") if isinstance(config_data, dict) else None
    llm_cfg = workflow_cfg.get("llm") if isinstance(workflow_cfg, dict) else None
    raw = llm_cfg.get("max_concurrency") if isinstance(llm_cfg, dict) else None
    if raw is None:
        return DEFAULT_LLM_MAX_CONCURRENCY
    try:
        value = int(raw)
    except (TypeError, ValueError):
        _logger.warning("workflow.llm.max_concurrency=%r is not an integer; using %s", raw, DEFAULT_LLM_MAX_CONCURRENCY)
        return DEFAULT_LLM_MAX_CONCURRENCY
    return max(0, value)


def _apply_workflow_llm_concurrency() -> int:
    """Push the configured LLM budget onto the workflow loop before a run."""
    limit = _resolve_workflow_llm_concurrency(_load_config_data())
    configure_llm_concurrency(limit)
    return limit


def _resolve_workflow_runtime_preference(tool_context: Optional[Any]) -> Literal["sandbox", "host"]:
    """Resolve workflow runtime preference only from the global sandbox.mode.

    Omitted, empty or off runs on the host; on runs in the sandbox. When the
    mode cannot be told -- a value that is not understood, a malformed
    ``sandbox`` section, a configuration that cannot be read -- the sandbox is
    required, and missing it refuses the run instead of using the host.
    """
    _ = tool_context
    config_data = _load_config_data()
    if isinstance(config_data, _ConfigUnavailable):
        return "sandbox"  # type: ignore[return-value]
    sandbox_cfg = config_data.get("sandbox")
    if sandbox_cfg is None:
        return "host"  # type: ignore[return-value]
    if not isinstance(sandbox_cfg, dict):
        return "sandbox"  # type: ignore[return-value]
    try:
        mode = resolve_sandbox_mode(sandbox_cfg.get("mode"))
    except ValueError:
        return "sandbox"  # type: ignore[return-value]
    return "sandbox" if mode == "on" else "host"  # type: ignore[return-value]


def _resolve_workflow_node_timeout(
    requested_timeout_s: Optional[float],
    workflow_metadata: Optional[Dict[str, Any]],
) -> Optional[float]:
    """Resolve effective per-node timeout with workflow metadata fallback."""
    if requested_timeout_s is None:
        return None
    if requested_timeout_s not in (300, 300.0):
        return requested_timeout_s
    if not isinstance(workflow_metadata, dict):
        return requested_timeout_s

    candidates = [
        workflow_metadata.get("node_timeout_s"),
        workflow_metadata.get("nodeTimeoutS"),
    ]
    runtime_defaults = workflow_metadata.get("runtime_defaults")
    if isinstance(runtime_defaults, dict):
        candidates.extend(
            [
                runtime_defaults.get("node_timeout_s"),
                runtime_defaults.get("nodeTimeoutS"),
            ]
        )

    for value in candidates:
        if value is None:
            continue
        try:
            resolved = float(value)
        except (TypeError, ValueError):
            continue
        if resolved > 0:
            return resolved
    return requested_timeout_s


def _resolve_sandbox_payload_from_config(tool_context: Optional[Any]) -> Optional[Dict[str, Any]]:
    """Resolve sandbox payload directly from config for workflow sandbox default."""
    config_data = _load_config_data()
    if not config_data:
        return None

    sandbox_cfg = config_data.get("sandbox")
    if not isinstance(sandbox_cfg, dict):
        sandbox_cfg = {}
        config_data["sandbox"] = sandbox_cfg

    # strategy-B force mode: workflow defaults to sandbox even without request-context injection.
    sandbox_cfg["mode"] = "on"

    session_key = getattr(tool_context, "session_id", None) or "workflow-default-session"
    agent_id = getattr(tool_context, "agent", None) or "default"
    extra = getattr(tool_context, "extra", None)
    main_session_key = "main"
    # No session directory: the sandbox's own workspace, not the server's working directory.
    workspace_dir = None
    if isinstance(extra, dict):
        main_session_key = str(extra.get("main_session_key") or main_session_key)
        workspace_dir = str(extra.get("workspace_dir") or "") or None

    try:
        sandbox_ctx = _run_coro_sync(
            resolve_sandbox_context(
                config_data=config_data,
                session_key=session_key,
                agent_id=agent_id,
                main_session_key=main_session_key,
                workspace_dir=workspace_dir,
            )
        )
    except Exception as exc:
        from flocks.sandbox.tool_context import sandbox_failure_log

        _logger.warning("workflow runtime: failed to resolve sandbox context: %s", sandbox_failure_log(exc))
        return None

    if sandbox_ctx is None:
        return None

    payload = {
        "container_name": sandbox_ctx.container_name,
        "workspace_dir": sandbox_ctx.workspace_dir,
        "container_workdir": sandbox_ctx.container_workdir,
        "workspace_access": sandbox_ctx.workspace_access,
        "agent_workspace_dir": sandbox_ctx.agent_workspace_dir,
    }
    env = getattr(sandbox_ctx, "env", None)
    if isinstance(env, dict):
        payload["env"] = env
    return payload


class WorkflowSandboxUnavailable(RuntimeError):
    """``sandbox.mode`` asks for an isolated runtime and none is available.

    The workflow's Python is then not run at all: falling back to the host
    would run code meant for the sandbox with the server's own reach.
    """


def resolve_python_sandbox(tool_context: Optional[Any]) -> Optional[Dict[str, Any]]:
    """The sandbox a workflow's Python must run in, or None for the host.

    The sandbox the call carries (its session's), when it carries one; else
    ``sandbox.mode`` decides: off runs on the host; on runs in the sandbox the
    configuration names -- and when there is none, raises
    :class:`WorkflowSandboxUnavailable` instead of running on the host.
    """
    carried = _extract_sandbox_runtime_payload(tool_context)
    if carried:
        # The calling session's tools run in this sandbox, so does its workflow
        # code, whatever the global sandbox.mode says (an agent can have its own).
        return carried
    if _resolve_workflow_runtime_preference(tool_context) == "host":
        return None
    sandbox_payload = _resolve_sandbox_payload_from_config(tool_context)
    if not sandbox_payload:
        _logger.warning("workflow runtime: sandbox.mode requires a sandbox and none is available; not running")
        raise WorkflowSandboxUnavailable(
            "sandbox.mode requires an isolated runtime for workflow code, and no sandbox is available; "
            "the code was not run on the host"
        )
    return sandbox_payload


def workflow_python_runtime(
    tool_context: Optional[Any],
    *,
    tool_registry: Any = None,
    **host_options: Any,
) -> Any:
    """The runtime a workflow's Python runs in, by the same rule as a whole run.

    For running one node on its own (the run-node route and tool): the sandbox
    when ``sandbox.mode`` asks for one (refusing when there is none), the host
    otherwise.  *tool_registry* carries the caller's tool context, which the
    engine's checkpoint names the operation after.
    """
    registry = tool_registry or get_tool_registry(tool_context=tool_context)
    sandbox_payload = resolve_python_sandbox(tool_context)
    if sandbox_payload:
        return SandboxPythonExecRuntime(sandbox=sandbox_payload, tool_registry=_tools_in(registry, sandbox_payload))
    return PythonExecRuntime(tool_registry=registry, **host_options)


def _tools_in(registry: Any, sandbox_payload: Dict[str, Any]) -> Any:
    """The registry whose tool calls carry the sandbox the workflow's code runs in.

    A node's tools are called with a copy of the registry's context; one built
    without the sandbox (the workflow page's, or with the sandbox taken from the
    configuration here) would send a node's file tools to the server's files.
    """
    with_sandbox = getattr(registry, "with_sandbox", None)
    return with_sandbox(sandbox_payload) if callable(with_sandbox) else registry


def _extract_sandbox_runtime_payload(tool_context: Optional[Any]) -> Optional[Dict[str, Any]]:
    """Extract sandbox config payload from ToolContext.extra if available."""
    if tool_context is None:
        return None
    extra = getattr(tool_context, "extra", None)
    if not isinstance(extra, dict):
        return None
    sandbox = extra.get("sandbox")
    if isinstance(sandbox, dict):
        return sandbox
    if hasattr(sandbox, "model_dump"):
        try:
            dumped = sandbox.model_dump(exclude_none=True)
            return dumped if isinstance(dumped, dict) else None
        except Exception:
            return None
    return None


def _ensure_logging_configured() -> None:
    """确保日志已配置，如果没有则使用默认配置。"""
    workflow_logger = logging.getLogger("flocks.workflow")
    # 检查是否已经配置了 handler
    if not workflow_logger.handlers and workflow_logger.level == logging.NOTSET:
        setup_workflow_logging()


WorkflowSource = Union[Dict[str, Any], str, Path, Workflow, WorkflowExecutionPlan]
ExecutionProfile = Literal["default", "high_frequency"]


@dataclass
class RunWorkflowResult:
    status: str
    run_id: Optional[str] = None
    steps: int = 0
    last_node_id: Optional[str] = None
    outputs: Dict[str, Any] = None  # type: ignore[assignment]
    history: list[Dict[str, Any]] = None  # type: ignore[assignment]
    error: Optional[str] = None

    def __post_init__(self) -> None:
        if self.outputs is None:
            self.outputs = {}
        if self.history is None:
            self.history = []


def _build_initial_inputs(
    inputs: Optional[Dict[str, Any]],
    workflow_path: Optional[str],
) -> Dict[str, Any]:
    """Build initial inputs and inject workflow file context when available."""
    initial_inputs: Dict[str, Any] = dict(inputs or {})
    if not workflow_path:
        return initial_inputs

    resolved_workflow_path = str(Path(workflow_path).expanduser().resolve())
    initial_inputs.setdefault("_workflow_path", resolved_workflow_path)
    initial_inputs.setdefault(
        "_workflow_dir",
        str(Path(resolved_workflow_path).parent),
    )
    return initial_inputs


def _apply_execution_profile(
    profile: Optional[ExecutionProfile],
    *,
    node_timeout_s: Optional[float],
    trace: bool,
    history_mode: Literal["full", "summary"],
    retain_history: bool,
) -> tuple[Optional[float], bool, Literal["full", "summary"], bool]:
    """Apply a coarse runtime profile before execution."""
    if profile != "high_frequency":
        return node_timeout_s, trace, history_mode, retain_history
    return node_timeout_s, False, "summary", False


def _validate_lint_results(lint_results: tuple[Dict[str, Any], ...]) -> None:
    lint_errors = [r for r in lint_results if r.get("severity") == "error"]
    lint_warnings = [r for r in lint_results if r.get("severity") != "error"]
    if lint_errors:
        _logger.error(f"workflow lint 检查发现 {len(lint_errors)} 个错误: {lint_errors[:5]}")
        syntax_errors = [item for item in lint_errors if item.get("kind") == "python_syntax_error"]
        if syntax_errors:
            raise WorkflowValidationError(
                "Workflow Python syntax validation failed: "
                + "; ".join(item["message"] for item in syntax_errors[:5])
            )
        strict_mapping_errors = [item for item in lint_errors if item.get("kind") == "implicit_full_payload_edge"]
        if strict_mapping_errors:
            raise WorkflowValidationError(f"Workflow strict edge mapping failed: {strict_mapping_errors[:5]}")
        schema_errors = [item for item in lint_errors if is_schema_lint_error(item)]
        if schema_errors:
            raise WorkflowValidationError(f"Workflow schema lint failed: {schema_errors[:5]}")
    if lint_warnings:
        _logger.warning(f"workflow lint 检查发现 {len(lint_warnings)} 个警告: {lint_warnings[:5]}")


def _as_one_task(fn: Callable[..., "RunWorkflowResult"]) -> Callable[..., "RunWorkflowResult"]:
    """Run a workflow as one task of the managed content (flocks.content.managed.task_scope).

    Sub-workflows it loads by id then keep the version they had when the run
    first read them; a run inside a session run is part of that run's task.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> "RunWorkflowResult":
        import uuid

        from flocks.content.managed import task_scope

        with task_scope(f"workflow-run:{kwargs.get('run_id') or uuid.uuid4().hex}"):
            return fn(*args, **kwargs)

    return wrapper


@_as_one_task
def run_workflow(
    *,
    workflow: WorkflowSource,
    inputs: Optional[Dict[str, Any]] = None,
    timeout_s: Optional[float] = None,
    node_timeout_s: Optional[float] = 300.0,
    trace: bool = False,
    use_llm: Optional[bool] = None,
    tool_registry: Optional[Any] = None,
    tool_context: Optional[Any] = None,
    ensure_requirements: bool = True,
    requirements_installer: Optional[RequirementsInstaller] = None,
    sandbox_requirements_installer: Optional[SandboxRequirementsInstaller] = None,
    run_id: Optional[str] = None,
    on_step_start: Optional[Any] = None,
    on_step_complete: Optional[Any] = None,
    max_parallel_workers: int = 4,
    history_mode: Literal["full", "summary"] = "summary",
    cancel: Optional[Callable[[], bool]] = None,
    retain_history: bool = False,
    execution_profile: Optional[ExecutionProfile] = None,
) -> RunWorkflowResult:
    # 确保日志已配置
    _ensure_logging_configured()

    _logger.debug("=== 开始执行 workflow ===")

    node_timeout_s, trace, history_mode, retain_history = _apply_execution_profile(
        execution_profile,
        node_timeout_s=node_timeout_s,
        trace=trace,
        history_mode=history_mode,
        retain_history=retain_history,
    )

    workflow_path_for_engine: Optional[str] = None
    effective_use_llm: Optional[bool] = use_llm
    plan: Optional[WorkflowExecutionPlan] = None
    if isinstance(workflow, WorkflowExecutionPlan):
        _logger.debug("workflow 来源: execution plan")
        plan = workflow
        wf = plan.workflow
        workflow_path_for_engine = plan.workflow_path
        if effective_use_llm is None:
            effective_use_llm = plan.use_llm
    elif isinstance(workflow, Workflow):
        _logger.debug("workflow 来源: Workflow 对象")
        wf = workflow
    elif isinstance(workflow, (str, Path)):
        workflow_path = Path(workflow).expanduser()
        _logger.debug("workflow 来源: 文件路径 %s", workflow_path)
        workflow_path_for_engine = str(workflow_path.resolve()) if workflow_path.exists() else None

        # Prefer compiled exec workflow if it exists (and is up-to-date). Otherwise compile first.
        exec_path = default_exec_path(workflow_path)
        _logger.debug("检查编译缓存: %s", exec_path)
        wf = load_workflow(workflow_path)
        # Reject broken Python before logic-node generation can call an LLM
        # or write an executable cache, even when the broken node is later.
        validate_workflow_python(wf)
        if effective_use_llm is None:
            # Auto-enable LLM codegen when the workflow contains logic nodes.
            # This keeps pure-python workflows offline-friendly while ensuring
            # logic nodes can be materialized into runnable Python when needed.
            effective_use_llm = workflow_has_logic_nodes(wf)
            _logger.debug("自动检测 use_llm=%s (基于是否包含 logic 节点)", effective_use_llm)
        if workflow_path.exists():
            exec_is_fresh = False
            if exec_path.exists():
                try:
                    exec_is_fresh = exec_path.stat().st_mtime >= workflow_path.stat().st_mtime
                    _logger.debug("编译缓存状态: %s", "最新" if exec_is_fresh else "过期")
                except Exception:
                    exec_is_fresh = False
                    _logger.warning("无法检查编译缓存状态")

            if exec_is_fresh:
                try:
                    _logger.debug("使用编译缓存")
                    wf = load_workflow(exec_path)
                    validate_workflow_python(wf)
                except Exception:
                    # If exec is unreadable, fall back to source then recompile below if needed.
                    _logger.warning("编译缓存不可读，回退到源文件")
                    exec_is_fresh = False
                    wf = load_workflow(workflow_path)
                    validate_workflow_python(wf)

            # Only compile when the source contains logic nodes. Pure-python workflows don't need exec.
            # If exec exists but is stale/unreadable, recompile and overwrite it.
            if workflow_has_logic_nodes(wf) and (not exec_is_fresh):
                _logger.debug("开始编译 workflow (包含 logic 节点)")
                compiled = compile_workflow(
                    wf,
                    use_llm=bool(effective_use_llm),
                    convert_logic_to_python=True,
                    preserve_description=True,
                    workflow_path=str(workflow_path),
                )
                validate_workflow_python(compiled)
                _logger.debug("编译完成，保存到 %s", exec_path)
                dump_workflow(compiled, exec_path, indent=2)
                wf = compiled
    else:
        _logger.debug("workflow 来源: 字典")
        wf = Workflow.from_dict(workflow)

    if effective_use_llm is None:
        effective_use_llm = workflow_has_logic_nodes(wf)

    if plan is None:
        plan = build_workflow_execution_plan(
            wf,
            workflow_path=workflow_path_for_engine,
            use_llm=effective_use_llm,
        )

    _logger.debug("workflow 信息: nodes=%s, edges=%s, start=%s", len(wf.nodes), len(wf.edges), wf.start)

    try:
        _validate_lint_results(plan.lint_results)
    except WorkflowValidationError:
        raise
    except Exception:
        pass

    effective_node_timeout_s = _resolve_workflow_node_timeout(
        node_timeout_s,
        wf.metadata,
    )
    dataflow_mode = plan.dataflow_mode

    reqs = list(plan.requirements)
    if ensure_requirements:
        _logger.debug("检查依赖包...")
        if reqs:
            _logger.debug("需要安装的依赖: %s", reqs)

    _logger.debug("初始化工具注册表和运行时环境...")
    llm_max_concurrency = _apply_workflow_llm_concurrency()
    registry = tool_registry or get_tool_registry(tool_context=tool_context)
    runtime_preference = _resolve_workflow_runtime_preference(tool_context)
    # Raises when the sandbox is required and missing: no fallback to the host.
    sandbox_payload = resolve_python_sandbox(tool_context)
    isolated_runtime_options: Dict[str, Any] = {}
    runtime_metadata = wf.metadata.get("runtime") if isinstance(wf.metadata, dict) else None
    if isinstance(runtime_metadata, dict):
        if "process_rpc_max_bytes" in runtime_metadata:
            isolated_runtime_options["isolated_rpc_max_bytes"] = runtime_metadata["process_rpc_max_bytes"]
        if "process_rpc_max_inflight_bytes" in runtime_metadata:
            isolated_runtime_options["isolated_rpc_max_inflight_bytes"] = runtime_metadata[
                "process_rpc_max_inflight_bytes"
            ]
        if "process_rpc_max_response_bytes" in runtime_metadata:
            isolated_runtime_options["isolated_rpc_max_response_bytes"] = runtime_metadata[
                "process_rpc_max_response_bytes"
            ]
        if "process_rpc_max_workers" in runtime_metadata:
            isolated_runtime_options["isolated_rpc_max_workers"] = runtime_metadata["process_rpc_max_workers"]

    if sandbox_payload:
        _logger.debug("workflow runtime: sandbox python execution enabled")
        if ensure_requirements and reqs:
            (sandbox_requirements_installer or SandboxRequirementsInstaller(installer="auto")).ensure_installed(
                reqs,
                sandbox=sandbox_payload,
            )
        registry = _tools_in(registry, sandbox_payload)
        rt = SandboxPythonExecRuntime(sandbox=sandbox_payload, tool_registry=registry)
    else:
        if runtime_preference == "host":
            _logger.debug("workflow runtime: host forced by sandbox.mode=off or runtime override")
        if ensure_requirements and reqs:
            (requirements_installer or RequirementsInstaller(installer="auto")).ensure_installed(reqs)
        rt = PythonExecRuntime(
            tool_registry=registry,
            cleanup_globals_after_execute=(history_mode == "summary"),
            **isolated_runtime_options,
        )

    _logger.debug(
        "创建执行引擎 (use_llm=%s, trace=%s, node_timeout=%ss, parallel_workers=%s, llm_max_concurrency=%s, "
        "history_mode=%s, dataflow_mode=%s)",
        effective_use_llm,
        trace,
        effective_node_timeout_s,
        max_parallel_workers,
        llm_max_concurrency or "unlimited",
        history_mode,
        dataflow_mode,
    )
    engine = WorkflowEngine(
        wf,
        runtime=rt,
        use_llm=bool(effective_use_llm),
        trace=trace,
        workflow_path=workflow_path_for_engine,
        node_timeout_s=effective_node_timeout_s,
        max_parallel_workers=max_parallel_workers,
        history_mode=history_mode,
        dataflow_mode=dataflow_mode,
        execution_plan=plan,
    )

    initial_inputs = _build_initial_inputs(inputs, workflow_path_for_engine)
    _logger.debug(
        "开始执行 workflow (timeout=%ss, inputs=%s)",
        timeout_s,
        list(initial_inputs.keys()),
    )

    _on_step_start = None
    _on_step_end = None
    if on_step_start is not None:

        def _on_step_start(_rid, _step, _node, _inp):
            return on_step_start(_rid, _step, _node, _inp)
    elif on_step_complete is not None:

        def _on_step_start(_rid, _step, _node, _inp):
            return True

    if on_step_complete is not None:

        def _on_step_end(_token, step_result):
            return on_step_complete(step_result)

    try:
        result = engine.run(
            initial_inputs=initial_inputs,
            run_id=run_id,
            timeout_s=timeout_s,
            cancel=cancel,
            on_step_start=_on_step_start,
            on_step_end=_on_step_end,
            retain_history=retain_history,
        )
    except FlocksWorkflowError as e:
        # Extract execution context from error if available
        exec_ctx = getattr(e, "execution_context", {})
        history_from_error = exec_ctx.get("history", [])

        # Convert StepResult objects to dicts if needed
        if history_from_error and hasattr(history_from_error[0], "model_dump"):
            history_from_error = [s.model_dump(mode="json") for s in history_from_error]

        last_outputs = exec_ctx.get("outputs") or (
            history_from_error[-1].get("outputs", {}) if history_from_error else {}
        )

        status = "FAILED"
        if isinstance(e, RunCancelledError):
            status = "CANCELLED"
        elif isinstance(e, RunTimeoutError):
            status = "TIMED_OUT"

        return RunWorkflowResult(
            status=status,
            error=f"{type(e).__name__}: {e}",
            run_id=exec_ctx.get("run_id"),
            steps=exec_ctx.get("steps", 0),
            last_node_id=exec_ctx.get("last_node_id"),
            outputs=last_outputs,
            history=history_from_error,
        )
    finally:
        if execution_profile != "high_frequency":
            gc.collect(0)

    history = [s.model_dump(mode="json") for s in result.history] if result.history else []
    last_outputs = result.outputs if result.outputs else {}

    if cancel is not None and cancel():
        return RunWorkflowResult(
            status="CANCELLED",
            run_id=result.run_id,
            steps=result.steps,
            last_node_id=result.last_node_id,
            outputs=last_outputs,
            history=history,
            error=f"RunCancelledError: Run cancelled: run_id={result.run_id}",
        )

    _logger.info(
        f"=== workflow 执行成功 === run_id={result.run_id}, steps={result.steps}, last_node={result.last_node_id}"
    )

    return RunWorkflowResult(
        status="SUCCEEDED",
        run_id=result.run_id,
        steps=result.steps,
        last_node_id=result.last_node_id,
        outputs=last_outputs,
        history=history,
    )
