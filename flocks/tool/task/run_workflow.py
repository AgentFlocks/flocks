"""
Run Workflow Tool - Execute workflows using flocks-workflow runtime

Executes workflow definitions in-process, supporting automatic dependency
installation and structured result reporting.
"""

import asyncio
import json
import inspect
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Optional, Dict, Any, Union, List, Tuple

from flocks.tool.registry import ToolRegistry, ToolCategory, ToolParameter, ParameterType, ToolResult, ToolContext
from flocks.utils.log import Log
from flocks.session.recorder import Recorder
from flocks.workflow.ownership import abandon_execution, execution_cancelled
from flocks.workflow.execution_store import (
    compact_history_for_storage,
    compact_outputs_for_storage,
    compact_step_for_storage,
    create_execution_record,
    derive_loop_progress,
    ExecutionProgressWriter,
    ExecutionStepRecorder,
    normalize_execution_status,
    record_execution_result,
    resolve_execution_outcome,
)
from flocks.workflow.fs_store import read_workflow_from_fs, resolve_workflow_id_from_source
from flocks.tool.path_utils import sandbox_held_path
from flocks.tool.truncation import truncate_output


log = Log.create(service="tool.run_workflow")

# Lazy import to avoid circular import (flocks.tool <-> flocks.workflow)
_WORKFLOW_AVAILABLE: Optional[bool] = None
RequirementsInstaller = None
RunWorkflowResult = None
_run_workflow = None


def _get_workflow_runtime():
    """Import workflow runtime on first use (avoids circular import at tool registration)."""
    global _WORKFLOW_AVAILABLE, RequirementsInstaller, _run_workflow, RunWorkflowResult
    if _WORKFLOW_AVAILABLE is False:
        return None, None, None
    try:
        # Prefer in-repo integration (flocks.workflow). Fallback to external package if installed.
        from flocks.workflow import (
            RequirementsInstaller as _ReqInstaller,
            run_workflow as _run,
        )
        from flocks.workflow.runner import RunWorkflowResult as _Result

        RequirementsInstaller = _ReqInstaller
        _run_workflow = _run
        RunWorkflowResult = _Result
        _WORKFLOW_AVAILABLE = True
        return RequirementsInstaller, _run_workflow, RunWorkflowResult
    except ImportError as e:
        try:
            from flocks_workflow import (  # pyright: ignore[reportMissingImports]
                RequirementsInstaller as _ReqInstaller,
                run_workflow as _run,
                RunWorkflowResult as _Result,
            )

            RequirementsInstaller = _ReqInstaller
            _run_workflow = _run
            RunWorkflowResult = _Result
            _WORKFLOW_AVAILABLE = True
            return RequirementsInstaller, _run_workflow, RunWorkflowResult
        except ImportError as e2:
            _WORKFLOW_AVAILABLE = False
            log.warn("run_workflow.import_failed", {"message": str(e), "fallback_message": str(e2)})
            return None, None, None


async def _call_workflow_runtime(runtime_fn, call_kwargs: Dict[str, Any]):
    """Call either the async process executor or a legacy sync workflow runtime."""
    if inspect.iscoroutinefunction(runtime_fn):
        return await runtime_fn(**call_kwargs)
    result = await asyncio.to_thread(runtime_fn, **call_kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


_BASE_DESCRIPTION = """Execute a workflow definition using the flocks-workflow runtime.

When to use:
- You need to execute a workflow.
- You have an existing JSON/dict structure or a workflow JSON file and user request to execute it.
- Execute workflow when workflow has been generated.

How to use:
- Provide the workflow definition (dictionary, JSON string, or file path).
- The workflow file path should be an absolute path. IMPORTANT: In JSON, file paths must be quoted strings (e.g. "workflow": "/path/to/workflow.json"). Unquoted paths will cause parse errors.
- Parameters: Provide input parameters, timeout settings. If inputs are not provided, ask user to provide them.

Note:
- This tool depends on an existing workflow file.
- If no workflow file exists, ask user to specify the workflow file path or use the `workflow-builder` skill to create."""

DESCRIPTION = _BASE_DESCRIPTION

# TTL cache for _build_description — avoid repeated file-system scans on every tool call.
_DESCRIPTION_CACHE: Optional[str] = None
_DESCRIPTION_CACHE_AT: float = 0.0
_DESCRIPTION_CACHE_TTL: float = 60.0  # seconds


def _resolve_workflow_display_name_and_total_nodes(
    workflow_source: Union[Dict[str, Any], Path],
) -> tuple[str, Optional[int]]:
    """Return a friendly workflow name and node count when cheaply available."""
    if isinstance(workflow_source, dict):
        workflow_name = str(workflow_source.get("name") or "").strip() or "unnamed workflow"
        nodes = workflow_source.get("nodes")
        total_nodes = len(nodes) if isinstance(nodes, list) else None
        return workflow_name, total_nodes

    workflow_name = workflow_source.stem or workflow_source.name
    try:
        raw = json.loads(workflow_source.read_text(encoding="utf-8"))
    except Exception:
        return workflow_name, None

    if isinstance(raw, dict):
        loaded_name = str(raw.get("name") or "").strip()
        if loaded_name:
            workflow_name = loaded_name
        nodes = raw.get("nodes")
        if isinstance(nodes, list):
            return workflow_name, len(nodes)
    return workflow_name, None


def _create_nested_tool_context(
    ctx: ToolContext,
    *,
    workflow_id: str | None = None,
    registered_workflow_id: str | None = None,
) -> ToolContext:
    """Create an isolated child ToolContext for workflow node tools.

    Workflow execution itself should surface workflow-level progress via
    ``run_workflow`` metadata. Reusing the outer tool context inside workflow
    nodes lets nested tools (notably ``task``) overwrite that metadata with
    child-session progress, which makes the UI misclassify the outer workflow
    card as a delegate/subagent card.

    We therefore clone the context but intentionally omit the metadata
    callback, while preserving permissions, event publishing, abort signal, and
    sandbox/session identity.
    """
    extra = dict(ctx.extra)
    # The turn-scoped callable set guards the model-emitted run_workflow call.
    # Workflow node tools are internal/direct calls and must not inherit that
    # outer model-call gate.
    extra.pop("enforce_callable_tools", None)
    extra.pop("turn_callable_tool_names", None)
    profile = (
        dict(extra.get("session_execution_profile"))
        if isinstance(extra.get("session_execution_profile"), dict)
        else {}
    )
    if profile:
        profile["entry"] = "workflow"
        extra["session_execution_profile"] = profile
    if workflow_id:
        extra["workflow_context"] = {
            "source": "run_workflow_tool",
            "workflow_id": str(workflow_id),
            "action_name": "run_workflow",
        }
    # The stored workflow that runs (none for an inline definition or a file):
    # what the plugin rules let its tool calls do (flocks.plugin_access.hook).
    extra["plugin_access"] = {"workflow_id": str(registered_workflow_id)} if registered_workflow_id else {}

    return ToolContext(
        session_id=ctx.session_id,
        message_id=ctx.message_id,
        agent=ctx.agent,
        call_id=ctx.call_id,
        extra=extra,
        abort_event=ctx.abort,
        permission_callback=ctx._permission_callback,
        metadata_callback=None,
        event_publish_callback=ctx.event_publish_callback,
    )


async def _build_description() -> str:
    """Build dynamic description with available workflows list (TTL-cached, 60 s)."""
    global _DESCRIPTION_CACHE, _DESCRIPTION_CACHE_AT
    now = time.monotonic()
    if _DESCRIPTION_CACHE is not None and now - _DESCRIPTION_CACHE_AT < _DESCRIPTION_CACHE_TTL:
        return _DESCRIPTION_CACHE

    try:
        from flocks.workflow.center import scan_skill_workflows

        entries = await scan_skill_workflows()
        if not entries:
            result = _BASE_DESCRIPTION
        else:
            parts = [_BASE_DESCRIPTION, "", "<available_workflows>"]
            for entry in entries:
                name = entry.get("name") or "(unnamed)"
                desc = entry.get("description") or ""
                path = entry.get("workflowPath") or ""
                source = entry.get("sourceType") or "project"
                parts.append("  <workflow>")
                parts.append(f"    <name>{name}</name>")
                if desc:
                    parts.append(f"    <description>{desc}</description>")
                parts.append(f"    <path>{path}</path>")
                parts.append(f"    <scope>{source}</scope>")
                parts.append("  </workflow>")
            parts.append("</available_workflows>")
            result = "\n".join(parts)
    except Exception:
        result = _BASE_DESCRIPTION

    _DESCRIPTION_CACHE = result
    _DESCRIPTION_CACHE_AT = now
    return result


def _format_workflow_result(result: Any, *, include_history: bool = False) -> str:
    """Format RunWorkflowResult or dict as readable output.

    By default the returned text omits step-by-step execution history so
    session tool output stays concise. The structured history remains
    available in metadata and persisted execution records.
    """
    if hasattr(result, "__dict__"):
        # RunWorkflowResult object
        data = result.__dict__
    elif isinstance(result, dict):
        data = result
    else:
        return str(result)

    output_lines = []
    output_lines.append(f"Status: {data.get('status', 'UNKNOWN')}")

    if data.get("steps"):
        output_lines.append(f"Steps executed: {data.get('steps')}")

    if data.get("last_node_id"):
        output_lines.append(f"Last node: {data.get('last_node_id')}")

    if data.get("error"):
        output_lines.append(f"\nError: {data.get('error')}")

    if data.get("outputs"):
        output_lines.append("\nFinal Outputs:")
        try:
            output_lines.append(json.dumps(data.get("outputs"), indent=2, ensure_ascii=False, default=str))
        except Exception:
            output_lines.append(str(data.get("outputs")))

    if include_history and data.get("history"):
        history = data.get("history", [])
        if history:
            output_lines.append(f"\n{'=' * 80}")
            output_lines.append(f"Execution History ({len(history)} steps):")
            output_lines.append("=" * 80)

            for i, step in enumerate(history, 1):
                node_id = step.get("node_id", "unknown")
                duration_ms = step.get("duration_ms")
                error = step.get("error")

                output_lines.append(f"\n[Step {i}] Node: {node_id}")
                if duration_ms is not None:
                    output_lines.append(f"  Duration: {duration_ms:.2f}ms")

                # Show inputs
                inputs = step.get("inputs", {})
                if inputs:
                    output_lines.append("  Inputs:")
                    try:
                        inputs_str = json.dumps(inputs, indent=4, ensure_ascii=False)
                        for line in inputs_str.split("\n"):
                            output_lines.append(f"    {line}")
                    except Exception:
                        output_lines.append(f"    {str(inputs)}")

                # Show outputs
                outputs = step.get("outputs", {})
                if outputs:
                    output_lines.append("  Outputs:")
                    try:
                        outputs_str = json.dumps(outputs, indent=4, ensure_ascii=False)
                        for line in outputs_str.split("\n"):
                            output_lines.append(f"    {line}")
                    except Exception:
                        output_lines.append(f"    {str(outputs)}")

                # Show stdout if present
                stdout = step.get("stdout", "")
                if stdout:
                    output_lines.append("  Stdout:")
                    for line in stdout.split("\n"):
                        output_lines.append(f"    {line}")

                # Show error if present
                if error:
                    output_lines.append(f"  Error: {error}")
                    traceback_info = step.get("traceback", "")
                    if traceback_info:
                        output_lines.append("  Traceback:")
                        for line in traceback_info.split("\n"):
                            output_lines.append(f"    {line}")

            output_lines.append(f"\n{'=' * 80}")

    return "\n".join(output_lines)


def _format_workflow_result_for_tool(result: Any) -> tuple[str, bool, Optional[str]]:
    """Format raw workflow output for the agent and save oversized text."""
    output = _format_workflow_result(result)
    truncated = truncate_output(output)
    return truncated.content, truncated.truncated, truncated.output_path


def _output_keys(outputs: Any) -> list[str]:
    if isinstance(outputs, dict):
        return [str(key) for key in outputs.keys()]
    return []


def _workflow_tool_metadata(
    *,
    workflow_id: str,
    workflow_name: str,
    total_nodes: Optional[int],
    workflow_execution_id: Optional[str],
    status: str,
    steps: Any = 0,
    last_node_id: Optional[str] = None,
    outputs: Any = None,
    history_count: int = 0,
    output_truncated: bool = False,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    metadata: Dict[str, Any] = {
        "workflow_id": workflow_id,
        "workflow_name": workflow_name,
        "total_nodes": total_nodes,
        "workflow_execution_id": workflow_execution_id,
        "status": status,
        "steps": steps,
        "last_node_id": last_node_id,
        "has_output": bool(outputs),
        "output_keys": _output_keys(outputs),
        "output_truncated": output_truncated,
        "history_count": history_count,
    }
    if output_path:
        metadata["output_path"] = output_path
    return metadata


async def _record_workflow_tool_result(workflow_id: str, result: Any) -> None:
    """Record workflow tool execution to JSONL (best-effort)."""
    try:
        if hasattr(result, "__dict__"):
            data = result.__dict__
        elif isinstance(result, dict):
            data = result
        else:
            data = {"status": "unknown", "outputs": str(result)}
        exec_id = str(data.get("run_id") or data.get("runId") or "unknown").strip() or "unknown"
        await Recorder.record_workflow_execution(exec_id=exec_id, workflow_id=workflow_id, run_result=data)
    except Exception:
        return


@ToolRegistry.register_function(
    name="run_workflow",
    group="任务与工作流",
    description=DESCRIPTION,
    category=ToolCategory.SYSTEM,
    requires_confirmation=True,
    parameters=[
        ToolParameter(
            name="workflow",
            type=ParameterType.OBJECT,
            description="Workflow definition (dict). If passing a string, provide a JSON string or a workflow JSON file path.",
            required=True,
            json_schema={
                "anyOf": [
                    {
                        "type": "object",
                        "description": "Workflow definition as an object (dict)",
                    },
                    {
                        "type": "string",
                        "description": "Workflow JSON string or a workflow JSON file path",
                    },
                ],
            },
        ),
        ToolParameter(
            name="inputs",
            type=ParameterType.OBJECT,
            description="Input parameters for the workflow execution",
            required=False,
            default={},
            json_schema={
                "type": "object",
                "additionalProperties": True,
            },
        ),
        ToolParameter(
            name="use_llm",
            type=ParameterType.BOOLEAN,
            description=(
                'Enable LLM-backed code generation for `type="logic"` nodes (when code is missing). '
                "Recommended to keep enabled for logic-node workflows."
            ),
            required=False,
            default=True,
        ),
        ToolParameter(
            name="ensure_requirements",
            type=ParameterType.BOOLEAN,
            description="Whether to automatically install requirements declared in workflow metadata",
            required=False,
            default=True,
        ),
        ToolParameter(
            name="timeout_s",
            type=ParameterType.NUMBER,
            description="Execution timeout in seconds (optional)",
            required=False,
        ),
        ToolParameter(
            name="trace",
            type=ParameterType.BOOLEAN,
            description="Enable execution tracing for debugging",
            required=False,
            default=False,
        ),
    ],
)
async def run_workflow_tool(
    ctx: ToolContext,
    workflow: Union[Dict[str, Any], str],
    inputs: Optional[Dict[str, Any]] = None,
    use_llm: bool = True,
    ensure_requirements: bool = True,
    timeout_s: Optional[float] = None,
    trace: bool = False,
) -> ToolResult:
    """
    Execute a workflow using flocks-workflow runtime

    Args:
        ctx: Tool context
        workflow: Workflow definition (dict), JSON string, or a workflow JSON file path
        inputs: Input parameters for workflow execution
        use_llm: Enable LLM-backed code generation for logic nodes
        ensure_requirements: Whether to install requirements automatically
        timeout_s: Execution timeout in seconds
        trace: Enable execution tracing

    Returns:
        ToolResult with workflow execution results
    """
    # Update tool description with available workflows on each call (like the skill_load tool)
    tool = ToolRegistry.get("run_workflow")
    if tool:
        tool.info.description = await _build_description()

    req_installer, _run_workflow_fn, RunWorkflowResultCls = _get_workflow_runtime()
    if _run_workflow_fn is None or RunWorkflowResultCls is None:
        return ToolResult(success=False, error="flocks-workflow package is not available. Please check code")

    # Validate workflow parameter
    if not workflow:
        return ToolResult(success=False, error="workflow parameter is required")

    # Accept workflow as dict, JSON string, or file path.
    workflow_source: Union[Dict[str, Any], Path]
    registered_workflow_id: Optional[str] = None
    if isinstance(workflow, str):
        raw = workflow.strip()
        # Try to parse as JSON first (handles JSON-encoded dicts or strings).
        parsed = None
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            pass

        if isinstance(parsed, dict):
            # Valid workflow JSON object.
            workflow_source = parsed
        elif isinstance(parsed, str):
            # json.loads decoded a JSON-encoded string, e.g. the AI double-encoded the
            # path: workflow='"/path/to/workflow.json"' → parsed='/path/to/workflow.json'.
            # Use the decoded string (no surrounding quotes) as the file path.
            try:
                p = Path(await sandbox_held_path(ctx, parsed)).expanduser()
            except ValueError as exc:
                return ToolResult(success=False, error=str(exc))
            if p.exists() and p.is_file():
                workflow_source = p
            else:
                return ToolResult(
                    success=False,
                    error=(
                        f"Workflow file not found: {parsed!r}. "
                        "Provide a valid workflow JSON file path or a workflow dict."
                    ),
                )
        elif parsed is None:
            # json.loads raised JSONDecodeError — raw is not JSON.
            # A managed workflow is listed with its content:// locator; it is
            # addressed by id (flocks.content.managed).
            from flocks.content.managed import parse_managed_location

            managed_ref = parse_managed_location(raw)
            if managed_ref is not None and managed_ref[0] == "workflow":
                raw = managed_ref[1]
            # First try to resolve as a registered workflow ID, then fall back to file path.
            existing_workflow = read_workflow_from_fs(raw)
            from flocks.workflow.fs_store import is_managed_workflow

            if existing_workflow is None and is_managed_workflow(raw):
                return ToolResult(success=False, error=f"Workflow {raw} is unavailable from its managed source")
            if existing_workflow is not None:
                workflow_source = dict(existing_workflow["workflowJson"])
                registered_workflow_id = str(existing_workflow["id"])
                workflow_source["id"] = registered_workflow_id
                raw = registered_workflow_id
            else:
                try:
                    p = Path(await sandbox_held_path(ctx, raw)).expanduser()
                except ValueError as exc:
                    return ToolResult(success=False, error=str(exc))
                if p.exists() and p.is_file():
                    workflow_source = p
                else:
                    return ToolResult(
                        success=False,
                        error=(
                            "Unsupported workflow string. Provide a workflow ID, workflow JSON string, "
                            "or a valid workflow JSON file path."
                        ),
                    )
        else:
            # json.loads returned list / int / bool — not a valid workflow parameter.
            return ToolResult(
                success=False,
                error=(
                    f"Invalid workflow parameter: expected a workflow dict or a file path string, "
                    f"got JSON-decoded {type(parsed).__name__} ({parsed!r})."
                ),
            )
    elif isinstance(workflow, dict):
        workflow_source = workflow
    else:
        return ToolResult(
            success=False, error=f"workflow must be a dictionary or string, got {type(workflow).__name__}"
        )

    if isinstance(workflow_source, dict) and registered_workflow_id is None:
        # An inline definition may not claim a managed id: it runs as the
        # ad-hoc workflow it is, never recorded as the deployment's one.
        from flocks.workflow.fs_store import is_managed_workflow

        claimed = workflow_source.get("id")
        if isinstance(claimed, str) and is_managed_workflow(claimed.strip()):
            workflow_source = {key: value for key, value in workflow_source.items() if key != "id"}

    if isinstance(workflow_source, Path):
        # A file inside a managed workflow's directory is a local copy of it:
        # run the deployment's definition, not the copy (flocks.content.managed).
        from flocks.workflow.fs_store import managed_workflow_id_for_path

        managed_id = managed_workflow_id_for_path(workflow_source)
        if managed_id is not None:
            managed = read_workflow_from_fs(managed_id)
            if managed is None:
                return ToolResult(success=False, error=f"Workflow {managed_id} is unavailable from its managed source")
            workflow_source = {**dict(managed["workflowJson"]), "id": managed_id}
            registered_workflow_id = managed_id

    # Sanity-check dict workflows: must have at least a `start` field so we
    # surface a clear error instead of a confusing Pydantic validation message.
    if isinstance(workflow_source, dict) and "start" not in workflow_source:
        return ToolResult(
            success=False,
            error=(
                "Invalid workflow definition: the `start` field is required. "
                "Make sure you pass the workflow JSON (with `start`, `nodes`, `edges`) "
                "as the `workflow` parameter, not the execution inputs."
            ),
        )

    # Request permission (workflow execution can run arbitrary code)
    workflow_name, workflow_total_nodes = _resolve_workflow_display_name_and_total_nodes(workflow_source)

    if isinstance(workflow_source, dict):
        # Use id if available, otherwise use name or generate a fallback
        workflow_id = workflow_source.get("id") or workflow_source.get("name") or "unknown"
    else:
        workflow_id = str(workflow_source)

    workflow_inputs = inputs or {}
    canonical_workflow_id = registered_workflow_id or resolve_workflow_id_from_source(workflow_source)
    display_workflow_id = canonical_workflow_id or workflow_id
    tracked_execution: Optional[Dict[str, Any]] = None
    step_recorder = ExecutionStepRecorder()
    progress_writer: Optional[ExecutionProgressWriter] = None
    pending_step_index: Optional[int] = None
    pending_step: Optional[Dict[str, Any]] = None
    final_step_batch: Optional[List[Tuple[int, Dict[str, Any]]]] = None
    loop = asyncio.get_running_loop()

    def _emit_metadata(metadata: Dict[str, Any]) -> None:
        loop.call_soon_threadsafe(ctx.metadata, metadata)

    def _on_step_start(
        _run_id: Optional[str],
        step_index: int,
        node: Any,
        _inputs: Dict[str, Any],
    ) -> int:
        nonlocal pending_step_index, pending_step
        current_node_id = getattr(node, "id", None)
        current_node_type = getattr(node, "type", None)
        loop_progress = derive_loop_progress(
            node_id=current_node_id,
            global_step_index=step_index,
            inputs=_inputs,
            outputs=None,
        )
        pending_step_index = step_index
        pending_step = compact_step_for_storage(
            {
                "node_id": current_node_id,
                "node_type": current_node_type,
                "inputs": _inputs if isinstance(_inputs, dict) else {},
                "outputs": {},
                "error": "Run cancelled before node completed",
            }
        )
        current_phase = "cancelling" if ctx.abort.is_set() else "running"
        progress_update = {
            "currentNodeId": current_node_id,
            "currentNodeType": current_node_type,
            "currentPhase": current_phase,
            "currentStepIndex": step_index,
            "loopProgress": loop_progress,
            "updatedAt": int(time.time() * 1000),
        }
        if tracked_execution is not None:
            tracked_execution.update(progress_update)
            if progress_writer is not None:
                progress_writer.submit(progress_update)
        _emit_metadata(
            {
                "title": f"Running workflow: {workflow_name}",
                "metadata": {
                    "workflow_id": display_workflow_id,
                    "workflow_name": workflow_name,
                    "total_nodes": workflow_total_nodes,
                    "workflow_execution_id": tracked_execution["id"] if tracked_execution else None,
                    "status": "running",
                    "phase": current_phase,
                    "current_node_id": current_node_id,
                    "current_node_type": current_node_type,
                    "step_index": step_index,
                    "loop_progress": loop_progress,
                },
            }
        )
        return step_index

    def _on_step_complete(step_result: Any) -> None:
        nonlocal pending_step_index, pending_step
        step_recorder.on_step_complete(step_result)
        progress_update = dict(step_recorder.summary)
        pending_step_index = None
        pending_step = None
        if ctx.abort.is_set():
            progress_update["currentPhase"] = "cancelling"
        if tracked_execution is not None:
            tracked_execution.update(progress_update)
            if progress_writer is not None:
                progress_writer.submit(progress_update)
        _emit_metadata(
            {
                "title": f"Running workflow: {workflow_name}",
                "metadata": {
                    "workflow_id": display_workflow_id,
                    "workflow_name": workflow_name,
                    "total_nodes": workflow_total_nodes,
                    "workflow_execution_id": tracked_execution["id"] if tracked_execution else None,
                    "status": "running",
                    "phase": progress_update["currentPhase"],
                    "current_node_id": progress_update.get("currentNodeId"),
                    "current_node_type": progress_update.get("currentNodeType"),
                    "step_index": step_recorder.step_count,
                    "step_count": step_recorder.step_count,
                    "loop_progress": progress_update.get("loopProgress"),
                },
            }
        )

    def _take_final_step_batch() -> List[Tuple[int, Dict[str, Any]]]:
        nonlocal final_step_batch
        if final_step_batch is None:
            final_step_batch = step_recorder.take_steps()
            if pending_step_index is not None and pending_step is not None:
                final_step_batch.append((pending_step_index, pending_step))
            final_step_batch.sort(key=lambda item: item[0])
        return final_step_batch

    await ctx.ask(
        permission="run_workflow",
        patterns=[workflow_id, workflow_name],
        always=["*"],
        metadata={
            "workflow_id": workflow_id,
            "workflow_name": workflow_name,
            "ensure_requirements": ensure_requirements,
            "use_llm": use_llm,
        },
    )

    if canonical_workflow_id:
        tracked_execution = await create_execution_record(
            canonical_workflow_id,
            input_params=workflow_inputs,
        )
        progress_writer = ExecutionProgressWriter(tracked_execution)

    # Update metadata to show workflow is running
    _emit_metadata(
        {
            "title": f"Running workflow: {workflow_name}",
            "metadata": {
                "workflow_id": display_workflow_id,
                "workflow_name": workflow_name,
                "total_nodes": workflow_total_nodes,
                "workflow_execution_id": tracked_execution["id"] if tracked_execution else None,
                "status": "running",
                "phase": "queued",
                "step_index": 0,
            },
        }
    )

    try:
        # Execute workflow
        log.info(
            "run_workflow.execute.start",
            {
                "workflow_id": workflow_id,
                "workflow_name": workflow_name,
                "ensure_requirements": ensure_requirements,
            },
        )
        execution_started_at = time.time()

        nested_tool_ctx = _create_nested_tool_context(
            ctx,
            workflow_id=display_workflow_id,
            registered_workflow_id=registered_workflow_id,
        )
        call_kwargs: Dict[str, Any] = {
            "workflow": workflow_source,
            "inputs": workflow_inputs,
            "ensure_requirements": ensure_requirements,
            "requirements_installer": (
                req_installer(installer="auto") if ensure_requirements and req_installer else None
            ),
            "timeout_s": timeout_s,
            "trace": trace,
            "tool_context": nested_tool_ctx,
        }

        # Backward-compatibility: older runtimes may not accept `use_llm`.
        supports_workflow_id = False
        supports_use_llm = False
        supports_run_id = False
        supports_step_start = False
        supports_cancel = False
        try:
            sig = inspect.signature(_run_workflow_fn)
            supports_workflow_id = "workflow_id" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            supports_use_llm = "use_llm" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            supports_run_id = "run_id" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            supports_step_start = "on_step_start" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            supports_cancel = "cancel" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except Exception:
            # Best-effort: assume supported.
            supports_workflow_id = True
            supports_use_llm = True
            supports_run_id = True
            supports_step_start = True
            supports_cancel = True

        if supports_workflow_id:
            call_kwargs["workflow_id"] = display_workflow_id
        if supports_use_llm:
            call_kwargs["use_llm"] = use_llm
        if supports_run_id and tracked_execution:
            call_kwargs["run_id"] = tracked_execution["id"]
        if supports_step_start:
            call_kwargs["on_step_start"] = _on_step_start
        call_kwargs["on_step_complete"] = _on_step_complete
        if supports_cancel:
            call_kwargs["cancel"] = lambda: ctx.abort.is_set() or bool(
                tracked_execution and execution_cancelled(str(tracked_execution["id"]))
            )

        try:
            result = await _call_workflow_runtime(_run_workflow_fn, call_kwargs)
        except TypeError as te:
            # Fallback if the runtime rejects `use_llm` (unexpected keyword).
            if supports_workflow_id and "workflow_id" in str(te):
                call_kwargs.pop("workflow_id", None)
                result = await _call_workflow_runtime(_run_workflow_fn, call_kwargs)
            elif supports_use_llm and "use_llm" in str(te):
                call_kwargs.pop("use_llm", None)
                result = await _call_workflow_runtime(_run_workflow_fn, call_kwargs)
            elif supports_run_id and "run_id" in str(te):
                call_kwargs.pop("run_id", None)
                result = await _call_workflow_runtime(_run_workflow_fn, call_kwargs)
            elif supports_step_start and "on_step_start" in str(te):
                call_kwargs.pop("on_step_start", None)
                result = await _call_workflow_runtime(_run_workflow_fn, call_kwargs)
            elif supports_cancel and "cancel" in str(te):
                call_kwargs.pop("cancel", None)
                result = await _call_workflow_runtime(_run_workflow_fn, call_kwargs)
            else:
                raise

        # Format result
        if RunWorkflowResultCls and isinstance(result, RunWorkflowResultCls):
            result_dict = result.__dict__
        elif isinstance(result, dict):
            result_dict = result
        else:
            result_dict = {"status": "UNKNOWN", "output": str(result)}

        status = result_dict.get("status", "UNKNOWN")
        status_value = normalize_execution_status(status)
        success = status_value == "success"
        error = result_dict.get("error")

        output, output_truncated, output_path = _format_workflow_result_for_tool(result_dict)

        log.info(
            "run_workflow.execute.complete",
            {
                "workflow_id": workflow_id,
                "status": status,
                "success": success,
                "steps": result_dict.get("steps", 0),
            },
        )

        compacted_history = compact_history_for_storage(result_dict.get("history"))
        tracked_steps = _take_final_step_batch() if tracked_execution is not None else []
        final_history = (
            [step for _, step in tracked_steps]
            if tracked_execution is not None
            else compacted_history
        )
        history_count = len(final_history)
        final_step_count = result_dict.get("steps")
        if not isinstance(final_step_count, int):
            final_step_count = step_recorder.step_count
        final_step_count = max(
            final_step_count,
            max((step_index for step_index, _ in tracked_steps), default=0),
        )

        if tracked_execution is None:
            await _record_workflow_tool_result(display_workflow_id, result_dict)

        if tracked_execution and canonical_workflow_id:
            current_data = dict(tracked_execution)
            outcome_result = result
            if not hasattr(outcome_result, "status"):
                outcome_result = SimpleNamespace(
                    status=result_dict.get("status"),
                    outputs=result_dict.get("outputs", {}),
                    error=result_dict.get("error"),
                )
            status_value, error_message = resolve_execution_outcome(outcome_result)  # type: ignore[arg-type]
            if ctx.abort.is_set() and status_value == "success":
                status_value = "cancelled"
                error_message = error_message or (
                    f"Run cancelled: run_id={result_dict.get('run_id') or tracked_execution['id']}"
                )
                error = error or error_message
            success = status_value == "success"
            current_data.update(
                {
                    "outputResults": compact_outputs_for_storage(result_dict.get("outputs")),
                    "status": status_value,
                    "finishedAt": int(time.time() * 1000),
                    "duration": time.time() - execution_started_at,
                    "executionLog": final_history,
                    "stepCount": final_step_count,
                    "errorMessage": error_message,
                    "currentNodeId": result_dict.get("last_node_id"),
                    "currentPhase": status_value,
                    "currentStepIndex": final_step_count,
                    "updatedAt": int(time.time() * 1000),
                }
            )
            if progress_writer is not None:
                await progress_writer.close_and_drain()
            await record_execution_result(
                canonical_workflow_id,
                tracked_execution["id"],
                current_data,
                steps=tracked_steps,
            )
            _emit_metadata(
                {
                    "title": f"Workflow: {workflow_name}",
                    "metadata": {
                        "workflow_id": canonical_workflow_id,
                        "workflow_name": workflow_name,
                        "total_nodes": workflow_total_nodes,
                        "workflow_execution_id": tracked_execution["id"],
                        "status": status_value,
                        "phase": status_value,
                        "current_node_id": result_dict.get("last_node_id"),
                        "step_index": final_step_count,
                        "step_count": final_step_count,
                        "loop_progress": current_data.get("loopProgress"),
                    },
                }
            )

        # If workflow failed, include error in ToolResult
        if not success and error:
            return ToolResult(
                success=False,
                error=error,
                output=output,  # Also include formatted output for context
                title=f"Workflow: {workflow_name}",
                metadata=_workflow_tool_metadata(
                    workflow_id=display_workflow_id,
                    workflow_name=workflow_name,
                    total_nodes=workflow_total_nodes,
                    workflow_execution_id=tracked_execution["id"] if tracked_execution else None,
                    status=status_value,
                    steps=final_step_count,
                    last_node_id=result_dict.get("last_node_id"),
                    outputs=result_dict.get("outputs"),
                    history_count=history_count,
                    output_truncated=output_truncated,
                    output_path=output_path,
                ),
                truncated=output_truncated,
            )

        return ToolResult(
            success=success,
            output=output,
            title=f"Workflow: {workflow_name}",
            metadata=_workflow_tool_metadata(
                workflow_id=display_workflow_id,
                workflow_name=workflow_name,
                total_nodes=workflow_total_nodes,
                workflow_execution_id=tracked_execution["id"] if tracked_execution else None,
                status=status_value,
                steps=result_dict.get("steps", 0),
                last_node_id=result_dict.get("last_node_id"),
                outputs=result_dict.get("outputs"),
                history_count=history_count,
                output_truncated=output_truncated,
                output_path=output_path,
            ),
            truncated=output_truncated,
        )

    except asyncio.CancelledError:
        if tracked_execution:
            await abandon_execution(str(tracked_execution["id"]))
        raise
    except Exception as e:
        error_msg = str(e)
        log.error(
            "run_workflow.execute.error",
            {
                "workflow_id": workflow_id,
                "error": error_msg,
            },
        )
        terminal_status = "cancelled" if ctx.abort.is_set() else "error"
        final_step_count = step_recorder.step_count
        if tracked_execution and canonical_workflow_id:
            tracked_steps = _take_final_step_batch()
            final_step_count = max(
                final_step_count,
                max((step_index for step_index, _ in tracked_steps), default=0),
            )
            current_data = dict(tracked_execution)
            current_data.update(
                {
                    "status": terminal_status,
                    "finishedAt": int(time.time() * 1000),
                    "errorMessage": error_msg,
                    "executionLog": [step for _, step in tracked_steps],
                    "stepCount": final_step_count,
                    "currentPhase": terminal_status,
                    "currentStepIndex": final_step_count,
                    "updatedAt": int(time.time() * 1000),
                }
            )
            try:
                if progress_writer is not None:
                    await progress_writer.close_and_drain()
                await record_execution_result(
                    canonical_workflow_id,
                    tracked_execution["id"],
                    current_data,
                    steps=tracked_steps,
                )
            except BaseException:
                # Cancelled (or failed) on the way to recording its end: let it go,
                # not left live and running.
                await abandon_execution(str(tracked_execution["id"]))
                raise
            _emit_metadata(
                {
                    "title": f"Workflow: {workflow_name}",
                    "metadata": {
                        "workflow_id": canonical_workflow_id,
                        "workflow_name": workflow_name,
                        "total_nodes": workflow_total_nodes,
                        "workflow_execution_id": tracked_execution["id"],
                        "status": terminal_status,
                        "phase": terminal_status,
                        "step_index": final_step_count,
                    },
                }
            )

        return ToolResult(
            success=False,
            error=f"Workflow execution failed: {error_msg}",
            title=f"Workflow: {workflow_name}",
            metadata=_workflow_tool_metadata(
                workflow_id=display_workflow_id,
                workflow_name=workflow_name,
                total_nodes=workflow_total_nodes,
                workflow_execution_id=tracked_execution["id"] if tracked_execution else None,
                status="CANCELLED" if terminal_status == "cancelled" else "FAILED",
                steps=final_step_count,
            ),
        )
