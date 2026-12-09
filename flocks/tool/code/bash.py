"""
Bash Tool - Shell command execution

Executes bash commands with:
- Configurable timeout
- Working directory support
- Output streaming
- Permission system integration
- Sandbox support (Docker container isolation, aligned with OpenClaw)
"""

import os
import sys
import asyncio
import time
import subprocess
import shlex
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from flocks.sandbox.types import BashSandboxConfig

from flocks.tool.registry import ToolRegistry, ToolCategory, ToolParameter, ParameterType, ToolResult, ToolContext
from flocks.project.instance import Instance
from flocks.tool.path_utils import get_tool_base_dir, resolve_host_path
from flocks.utils.log import Log


log = Log.create(service="tool.bash")


# Constants
MAX_METADATA_LENGTH = 30_000
DEFAULT_TIMEOUT_MS = 2 * 60 * 1000  # 2 minutes
# Nothing outside the tool bounds a running command, so a model-chosen timeout
# of hours kept the session spinning for hours. Longer jobs belong in the
# background with their output redirected to a file.
MAX_TIMEOUT_MS = 10 * 60 * 1000  # 10 minutes
# After the shell itself has exited, output still open past this long is held
# by background processes it started (`server &`); waiting for them would last
# until the timeout.
BACKGROUND_OUTPUT_GRACE_SEC = 2.0
MAX_OUTPUT_LINES = 1000
MAX_OUTPUT_BYTES = 100 * 1024  # 100KB
DEFAULT_PATH = os.environ.get(
    "PATH",
    "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
)


def get_description(directory: str) -> str:
    """Get the platform-specific tool description."""
    if sys.platform == "win32":
        return _get_powershell_description(directory)
    return _get_unix_shell_description(directory)


def _get_unix_shell_description(directory: str) -> str:
    """Build the Unix shell description for the bash tool."""
    return f"""Execute shell commands with optional timeout.

All commands run in {directory} by default. Use the `workdir` parameter if you need a different directory. Avoid `cd <directory> && <command>` patterns and set `workdir` instead.

Use this tool for terminal work such as git, uv/pip/npm, docker, builds, tests, servers, scripts, process inspection, system status, networking commands, and shell pipelines or compound commands.

Do not use this tool when a dedicated tool is a better fit:
- Read file contents -> `read`
- Write a new file -> `write`
- Edit an existing file -> `edit`
- Search file names or directories -> `glob`
- Search file contents -> `grep`

Before executing commands:
1. If the command will create files or directories, verify the target location.
2. Always quote file paths that contain spaces with double quotes.
   - `mkdir "/Users/name/My Documents"` (correct)
   - `mkdir /Users/name/My Documents` (incorrect)

Usage notes:
- The `command` argument is required.
- You can specify an optional timeout in milliseconds, up to {MAX_TIMEOUT_MS}ms. If not specified, commands time out after {DEFAULT_TIMEOUT_MS}ms.
- Commands get no input (stdin is empty), so prompts fail instead of waiting. Use non-interactive flags such as `-y` or `--yes`.
- To leave a server or other long job running, start it in its own call, in the background with its output redirected to a file, e.g. `nohup <command> > /tmp/job.log 2>&1 &`, and check the file later. If background processes still hold this tool's output when the command exits, the command's process group is stopped, which includes processes it started with their output redirected; end the command with `wait` to wait for background jobs instead.
- It is very helpful to write a clear, concise `description` in 5-10 words.
- Never use shell redirection/copy/move to bypass file-policy denials from `write`/`edit`/`delete` tools.
- If the output exceeds {MAX_OUTPUT_LINES} lines or {MAX_OUTPUT_BYTES} bytes, it will be truncated and the full output will be written to a file.
- Prefer dedicated tools instead of shell equivalents: use `glob` instead of `find` or `ls`, `grep` instead of shell `grep`/`rg`, `read` instead of `cat`/`head`/`tail`, `edit` instead of `sed`/`awk`, and `write` instead of shell redirection or `echo`-based file creation.
- If commands are independent, make multiple bash tool calls in one message so they can run in parallel.
- If commands depend on each other, use a single bash tool call with `&&` to chain them together.
- Use `;` only when you want sequential commands and do not care if earlier ones fail."""


def _detect_windows_powershell_shell() -> Optional[str]:
    """Detect the preferred PowerShell executable on Windows."""
    for shell in ["pwsh", "powershell"]:
        if shutil_which(shell):
            return shell
    return None


def _get_windows_powershell_51_guidance() -> str:
    """Return Windows PowerShell 5.1 specific notes when relevant."""
    if _detect_windows_powershell_shell() != "powershell":
        return ""

    return """

Windows PowerShell 5.1 notes:
- Pipeline chain operators `&&` and `||` are not available. Run `A; if ($?) {{ B }}` for conditional chaining, or `A; B` for unconditional chaining.
- Avoid `2>&1` on native executables. PowerShell 5.1 may wrap stderr in `NativeCommandError` records and set `$?` to `$false` even when the executable exits with code 0. stderr is already captured for you.
- Default file encoding is UTF-16 LE with BOM. If you absolutely must write text for another tool to consume, pass `-Encoding utf8`.
- `ConvertFrom-Json` returns `PSCustomObject`; `-AsHashtable` is not available.
"""


def _get_powershell_description(directory: str) -> str:
    """Build the Windows PowerShell description for the bash tool."""
    powershell_51_guidance = _get_windows_powershell_51_guidance()
    return f"""Execute PowerShell commands with optional timeout.

All commands run in {directory} by default. Use the `workdir` parameter if you need a different directory. Do not prefix commands with `cd` or `Set-Location`; set `workdir` instead.

Use this tool for terminal work via PowerShell: git, uv/pip/npm, docker, builds, tests, servers, scripts, process inspection, system status, networking commands, native executables, and PowerShell cmdlets.

IMPORTANT: This tool is for terminal operations. Do not use PowerShell for file operations when a dedicated tool is a better fit:
- Read file contents -> `read`
- Write a new file -> `write`
- Edit an existing file -> `edit`
- Search file names or directories -> `glob`
- Search file contents -> `grep`

Before executing commands:
1. If the command will create files or directories, verify the target location first.
2. Always quote file paths that contain spaces with double quotes.
   - `New-Item -ItemType Directory "C:\\Users\\...\\My Documents"` (correct)
   - `New-Item -ItemType Directory C:\\Users\\...\\My Documents` (incorrect)

PowerShell syntax notes:
- Variables use the `$` prefix: `$name = "value"`.
- The escape character is backtick (`` ` ``), not backslash.
- Prefer Verb-Noun cmdlets such as `Get-ChildItem`, `Set-Location`, `New-Item`, `Remove-Item`.
- Pipes pass objects, not plain text. Use `Select-Object`, `Where-Object`, and `ForEach-Object` for filtering and transformation.
- Read environment variables with `$env:NAME`; set them with `$env:NAME = "value"`.
- Use the call operator for native executables whose path contains spaces: `& "C:\\Program Files\\App\\app.exe" arg1 arg2`.
- Avoid bash-only syntax such as `export NAME=value`, `cat <<'EOF'`, backtick command substitution, or `if [ -f x ]`.

Unix to PowerShell quick reference:
- `head` / `tail` -> `Get-Content file -TotalCount N` / `Get-Content file -Tail N`
- `which` -> `(Get-Command name).Source`
- `touch` -> `if (-not (Test-Path path)) {{ New-Item -ItemType File path }}`
- `wc -l` -> `(Get-Content file | Measure-Object -Line).Lines`
- `mkdir -p` -> `New-Item -ItemType Directory -Force path`
- `rm -rf` -> `Remove-Item -Recurse -Force path`
- `VAR=x cmd` -> `$env:VAR = 'x'; cmd`
- `2>/dev/null` -> `2>$null` (usually unnecessary because stderr is already captured)

Interactive and blocking commands:
- Never use `Read-Host`, `Get-Credential`, `Out-GridView`, `$Host.UI.PromptForChoice`, or `pause`.
- Destructive cmdlets may prompt for confirmation. Add `-Confirm:$false` when you intend the action to proceed.

Passing multiline strings to native executables:
- Use a single-quoted here-string so PowerShell does not expand `$` or backticks inside:
  `git commit -m @'`
  `Commit message here.`
  `'@`
- The closing `'@` must start at column 0 on its own line.
- Use `@'...'@` unless you explicitly need interpolation.
- For arguments PowerShell may parse as operators, use the stop-parsing token: `git log --% --format=%H`.

Usage notes:
- The `command` argument is required.
- You can specify an optional timeout in milliseconds, up to {MAX_TIMEOUT_MS}ms. If not specified, commands time out after {DEFAULT_TIMEOUT_MS}ms.
- Commands get no input (stdin is empty), so prompts fail instead of waiting. Use non-interactive switches such as `-Confirm:$false`, `-Force` or `--yes`.
- It is very helpful to write a clear, concise `description` in 5-10 words.
- Do not bypass file-policy denials by using shell redirection/copy/move instead of file tools.
- If the output exceeds {MAX_OUTPUT_LINES} lines or {MAX_OUTPUT_BYTES} bytes, it will be truncated and the full output will be written to a file.
- Avoid unnecessary `Start-Sleep`. If commands can run immediately, run them immediately. If you must wait, prefer a short polling check over sleeping first.
- If commands are independent, make multiple bash tool calls in one message so they can run in parallel.
- If commands depend on each other, chain them in one bash tool call. On PowerShell 7+, `&&` is available. On Windows PowerShell 5.1, use `A; if ($?) {{ B }}` instead.
- Use `;` only when you want sequential commands and do not care if earlier ones fail.{powershell_51_guidance}"""


def _build_error_message(
    *,
    output: str,
    exit_code: Optional[int],
    timeout_ms: int,
    timed_out: bool,
    aborted: bool,
    notes: str = "",
) -> str:
    """Build a concise failure message from bash execution details.

    A failed call reaches the model as this text, so the tool's notes (what to
    do instead) are added in full after the output, which may be clipped.
    """
    if timed_out:
        return f"Command timed out after {timeout_ms} ms{notes}"
    if aborted:
        return "Command was aborted"

    output_text = (output.strip() + notes).strip()
    if output_text:
        if exit_code is not None:
            return f"Command failed with exit code {exit_code}\n\n{output_text}"
        return output_text

    if exit_code is not None:
        return f"Command failed with exit code {exit_code}"
    return "Command failed"


def get_shell() -> str:
    """Get the appropriate shell for the current platform"""
    if sys.platform == "win32":
        shell = _detect_windows_powershell_shell()
        if shell:
            return shell
        raise FileNotFoundError("PowerShell executable not found (expected `pwsh` or `powershell` in PATH)")
    else:
        # Unix-like systems
        return os.environ.get("SHELL", "/bin/bash")


def shutil_which(cmd: str) -> Optional[str]:
    """Cross-platform which command"""
    import shutil

    return shutil.which(cmd)


def _get_windows_shell_command(command: str) -> tuple[str, list[str]]:
    """Build an explicit Windows shell invocation for the command."""
    shell = get_shell()
    return shell, [shell, "-NoProfile", "-NonInteractive", "-Command", command]


def _get_windows_default_workdir_fallback() -> Optional[str]:
    """Return a safe existing directory for Windows host commands."""
    for candidate in (
        os.environ.get("USERPROFILE"),
        os.path.expanduser("~"),
        tempfile.gettempdir(),
        "C:\\",
    ):
        if candidate and os.path.isdir(candidate):
            return candidate
    return None


def _resolve_workdir(base_dir: str, workdir: Optional[str]) -> str:
    """Resolve command working directory, with Windows-only default cwd fallback."""
    cwd = resolve_host_path(workdir or base_dir, base_dir=base_dir)

    if sys.platform == "win32" and workdir is None and not os.path.isdir(cwd):
        if fallback := _get_windows_default_workdir_fallback():
            log.warn("bash.invalid_default_cwd_fallback", {"invalid_cwd": cwd, "fallback": fallback})
            return fallback

    return cwd


async def kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """
    Kill a process and all its children

    Args:
        proc: Process to kill
    """
    try:
        if sys.platform == "win32":
            # Windows: use taskkill
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            # Unix: send SIGTERM to process group
            import signal

            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, OSError):
                pass

            # Wait briefly for graceful shutdown
            await asyncio.sleep(0.1)

            # Force kill if still running
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
    except Exception as e:
        log.warn("kill_process_tree.failed", {"error": str(e)})


def _get_sandbox_config_from_ctx(ctx: ToolContext) -> Optional["BashSandboxConfig"]:
    """从 ToolContext.extra 中提取沙箱配置."""
    sandbox_data = ctx.extra.get("sandbox") if ctx.extra else None
    if not sandbox_data:
        return None

    from flocks.sandbox.types import BashSandboxConfig

    if isinstance(sandbox_data, BashSandboxConfig):
        return sandbox_data
    if isinstance(sandbox_data, dict):
        return BashSandboxConfig(**sandbox_data)
    return None


def _is_elevated_allowed(ctx: ToolContext, tool_name: str) -> bool:
    """Check whether elevated host execution is allowed in sandbox mode."""
    elevated = ctx.extra.get("sandbox_elevated") if ctx.extra else None
    if not isinstance(elevated, dict):
        return False
    if not elevated.get("enabled", False):
        return False
    allowed_tools = elevated.get("tools") or ["bash"]
    return tool_name in allowed_tools


async def _resolve_sandbox_workdir(
    workdir: str,
    sandbox: "BashSandboxConfig",
) -> tuple[str, str]:
    """
    解析沙箱内的工作目录。

    对齐 OpenClaw resolveSandboxWorkdir (bash-tools.shared.ts)。

    Returns:
        (host_workdir, container_workdir)
    """
    from flocks.sandbox.paths import assert_sandbox_path

    fallback = sandbox.workspace_dir
    try:
        result = await assert_sandbox_path(
            file_path=workdir,
            cwd=os.getcwd(),
            root=sandbox.workspace_dir,
        )
        if not os.path.isdir(result.resolved):
            raise ValueError("workdir is not a directory")

        # 将相对路径映射为容器路径
        relative = result.relative.replace(os.sep, "/") if result.relative else ""
        container_workdir = f"{sandbox.container_workdir}/{relative}" if relative else sandbox.container_workdir
        return result.resolved, container_workdir
    except (ValueError, OSError):
        return fallback, sandbox.container_workdir


@ToolRegistry.register_function(
    name="bash",
    group="终端执行",
    description=get_description(os.getcwd()),
    category=ToolCategory.TERMINAL,
    parameters=[
        ToolParameter(name="command", type=ParameterType.STRING, description="The command to execute", required=True),
        ToolParameter(
            name="timeout",
            type=ParameterType.INTEGER,
            description="Optional timeout in milliseconds",
            required=False,
            default=DEFAULT_TIMEOUT_MS,
        ),
        ToolParameter(
            name="workdir",
            type=ParameterType.STRING,
            description="The working directory to run the command in. It may be absolute, use `~`, or be relative to the current project directory.",
            required=False,
        ),
        ToolParameter(
            name="description",
            type=ParameterType.STRING,
            description="Clear, concise description of what this command does in 5-10 words",
            required=False,
        ),
        ToolParameter(
            name="host",
            type=ParameterType.STRING,
            description="Execution host override: 'sandbox' (default) or 'host' (elevated when sandbox is active)",
            required=False,
            enum=["sandbox", "host"],
        ),
    ],
)
async def bash_tool(
    ctx: ToolContext,
    command: str,
    timeout: Optional[int] = None,
    workdir: Optional[str] = None,
    description: Optional[str] = None,
    host: Optional[str] = None,
) -> ToolResult:
    """
    Execute a bash command.

    Supports two execution paths:
    1. Host execution (default) - directly on the host machine
    2. Sandbox execution - inside a Docker container (when sandbox config is present)
    """
    # Resolve working directory
    base_dir = (
        ctx.extra.get("workspace_dir")
        if isinstance(ctx.extra, dict)
        else None
    ) or get_tool_base_dir()
    cwd = _resolve_workdir(base_dir, workdir)

    # Validate timeout
    timeout_ms = timeout or DEFAULT_TIMEOUT_MS
    if timeout_ms < 0:
        return ToolResult(
            success=False, error=f"Invalid timeout value: {timeout_ms}. Timeout must be a positive number."
        )
    timeout_ms = min(timeout_ms, MAX_TIMEOUT_MS)

    timeout_sec = timeout_ms / 1000

    # Check for sandbox configuration
    sandbox = _get_sandbox_config_from_ctx(ctx)

    if sandbox:
        desired_host = (host or "sandbox").strip().lower()
        if desired_host == "host":
            if not _is_elevated_allowed(ctx, "bash"):
                return ToolResult(
                    success=False,
                    error=(
                        "Elevated host execution is not allowed for bash in current sandbox policy. "
                        "Enable sandbox.elevated.enabled and include 'bash' in sandbox.elevated.tools."
                    ),
                    title=description or command,
                    metadata={"sandbox": True, "elevated_requested": True},
                )
            return await _execute_host(
                ctx=ctx,
                command=command,
                cwd=cwd,
                timeout_sec=timeout_sec,
                timeout_ms=timeout_ms,
                description=description,
                extra_metadata={"sandbox": True, "elevated": True},
            )
        return await _execute_sandboxed(
            ctx=ctx,
            command=command,
            cwd=cwd,
            sandbox=sandbox,
            timeout_sec=timeout_sec,
            timeout_ms=timeout_ms,
            description=description,
        )
    else:
        return await _execute_host(
            ctx=ctx,
            command=command,
            cwd=cwd,
            timeout_sec=timeout_sec,
            timeout_ms=timeout_ms,
            description=description,
        )


async def _execute_host(
    ctx: ToolContext,
    command: str,
    cwd: str,
    timeout_sec: float,
    timeout_ms: int,
    description: Optional[str],
    extra_metadata: Optional[dict] = None,
) -> ToolResult:
    """在宿主机上执行命令（原有逻辑）."""
    # Check if working directory is outside project
    if not Instance.contains_path(cwd):
        await ctx.ask(permission="external_directory", patterns=[cwd], always=[os.path.dirname(cwd) + "*"], metadata={})

    # Initialize metadata
    ctx.metadata(
        {
            "metadata": {
                "output": "",
                "description": description or command,
                **(extra_metadata or {}),
            }
        }
    )

    # Host commands inherit the server environment. Drop the knowledge service
    # credential so an agent shell cannot read it back.
    env = os.environ.copy()
    env.pop("FLOCKS_KNOWLEDGEBASE_API_TOKEN", None)
    env.pop("FLOCKS_KNOWLEDGEBASE_URL", None)
    # The interpreter running Flocks: a skill's script run with "$FLOCKS_PYTHON"
    # can import flocks (scene data: from flocks.scene_data import SceneData).
    # FLOCKS_SCENE_DATA_URL / _TOKEN stay: they are how such a script reaches it.
    env["FLOCKS_PYTHON"] = sys.executable
    if sys.platform == "win32":
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

    # Execute command
    try:
        if sys.platform == "win32":
            shell_name, shell_cmd = _get_windows_shell_command(command)
            log.info(
                "bash.execute.host",
                {"command": command, "cwd": cwd, "shell": shell_name, "shell_cmd": shell_cmd[:-1]},
            )
            proc = await asyncio.create_subprocess_exec(
                *shell_cmd,
                # Commands must not wait on the server's own stdin: a prompt
                # would sit there until the timeout.
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
            )
        else:
            shell = get_shell()
            log.info("bash.execute.host", {"command": command, "cwd": cwd, "shell": shell})
            proc = await asyncio.create_subprocess_shell(
                command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
                start_new_session=True,  # Create new process group
            )
    except Exception as e:
        return ToolResult(success=False, error=f"Failed to start command: {str(e)}", title=description or command)

    return await _stream_output(
        ctx=ctx,
        proc=proc,
        command=command,
        timeout_sec=timeout_sec,
        timeout_ms=timeout_ms,
        description=description,
        extra_metadata=extra_metadata,
    )


async def _execute_sandboxed(
    ctx: ToolContext,
    command: str,
    cwd: str,
    sandbox: "BashSandboxConfig",
    timeout_sec: float,
    timeout_ms: int,
    description: Optional[str],
) -> ToolResult:
    """
    在沙箱容器内执行命令。

    对齐 OpenClaw bash-tools.exec.ts sandbox 路径:
    - 使用 docker exec 在容器内运行
    - 路径映射 host → container
    - 构建隔离环境变量
    """
    from flocks.sandbox.docker import build_docker_exec_args, build_sandbox_env
    from flocks.sandbox.engine import resolve_docker_binary

    log.info(
        "bash.execute.sandbox",
        {
            "command": command,
            "container": sandbox.container_name,
        },
    )

    # Initialize metadata
    ctx.metadata(
        {
            "metadata": {
                "output": "",
                "description": description or command,
                "sandbox": True,
                "container": sandbox.container_name,
            }
        }
    )

    # 解析工作目录 (host → container 路径映射)
    host_workdir, container_workdir = await _resolve_sandbox_workdir(cwd, sandbox)

    # 构建沙箱环境变量
    env = build_sandbox_env(
        default_path=DEFAULT_PATH,
        sandbox_env=sandbox.env,
        container_workdir=container_workdir,
    )

    # 构建 docker exec 参数
    docker_args = build_docker_exec_args(
        container_name=sandbox.container_name,
        command=command,
        workdir=container_workdir,
        env=env,
        tty=False,
    )

    # 使用 docker exec 执行
    try:
        proc = await asyncio.create_subprocess_exec(
            resolve_docker_binary(),
            *docker_args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=host_workdir,
            start_new_session=True if sys.platform != "win32" else False,
        )
    except Exception as e:
        return ToolResult(
            success=False,
            error=f"Failed to start sandboxed command: {str(e)}",
            title=description or command,
            metadata={"sandbox": True, "container": sandbox.container_name},
        )

    return await _stream_output(
        ctx=ctx,
        proc=proc,
        command=command,
        timeout_sec=timeout_sec,
        timeout_ms=timeout_ms,
        description=description,
        extra_metadata={"sandbox": True, "container": sandbox.container_name},
    )


async def _stream_output(
    ctx: ToolContext,
    proc: asyncio.subprocess.Process,
    command: str,
    timeout_sec: float,
    timeout_ms: int,
    description: Optional[str],
    extra_metadata: Optional[dict] = None,
) -> ToolResult:
    """流式读取进程输出并返回结果（host 和 sandbox 共用）."""
    # Output is kept in memory only up to MAX_OUTPUT_BYTES; anything beyond
    # is spilled to a file so a runaway command cannot inflate the process
    # (200MB of `yes` used to become a 1.5GB RSS and a 120s timeout).
    chunks: list[str] = []
    kept_bytes = 0
    total_bytes = 0
    spill_path: Optional[str] = None
    spill_copy = None  # flocks.tool.truncation.ScratchCopy
    spill_file = None
    timed_out = False
    aborted = False
    background_held = False
    last_publish = [0.0, 0]  # monotonic time, kept_bytes at last publish

    def current_output() -> str:
        return "".join(chunks)

    def update_output_metadata(force: bool = False) -> None:
        # throttle: at most every 200ms or every 8KB of new output
        now = time.monotonic()
        if not force and (now - last_publish[0] < 0.2) and (kept_bytes - last_publish[1] < 8192):
            return
        last_publish[0], last_publish[1] = now, kept_bytes
        truncated_output = current_output()
        if len(truncated_output) > MAX_METADATA_LENGTH:
            truncated_output = truncated_output[:MAX_METADATA_LENGTH] + "\n\n..."

        ctx.metadata(
            {
                "metadata": {
                    "output": truncated_output,
                    "description": description or command,
                    **(extra_metadata or {}),
                }
            }
        )

    def open_spill() -> None:
        nonlocal spill_copy, spill_file
        if spill_file is not None:
            return
        try:
            from flocks.tool.truncation import (
                _ensure_output_dir,
                _maybe_cleanup,
                create_scratch_file,
            )

            spill_dir = _ensure_output_dir()
            # Spills share the directory and the four-hour expiry with the
            # generic copies; a bash-only session must expire its own too.
            _maybe_cleanup(spill_dir)
            spill_copy = create_scratch_file(spill_dir, "bash", binary=True)
            spill_file = spill_copy.handle
            spill_file.write(current_output().encode("utf-8", errors="replace"))
        except Exception as exc:  # pragma: no cover - disk problems
            log.warn("bash.output_spill_failed", {"error": str(exc)})
            if spill_copy is not None:
                from flocks.tool.truncation import discard_scratch_file

                discard_scratch_file(spill_copy)
            spill_copy = None
            spill_file = None

    async def read_stream(stream: asyncio.StreamReader) -> None:
        nonlocal kept_bytes, total_bytes
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            total_bytes += len(chunk)
            if kept_bytes < MAX_OUTPUT_BYTES:
                remaining = MAX_OUTPUT_BYTES - kept_bytes
                piece, rest = chunk[:remaining], chunk[remaining:]
                chunks.append(piece.decode("utf-8", errors="replace"))
                kept_bytes += len(piece)
                update_output_metadata()
                if rest:
                    open_spill()
                    if spill_file is not None:
                        spill_file.write(rest)
            else:
                # A read that ended exactly at the limit opened no spill yet.
                open_spill()
                if spill_file is not None:
                    spill_file.write(chunk)

    async def wait_for_abort() -> None:
        while not ctx.aborted:
            await asyncio.sleep(0.1)

    async def wait_for_held_output() -> None:
        # proc.wait() returns only once every pipe is closed (Python 3.12), so
        # the shell's own exit shows up in returncode first.
        while proc.returncode is None:
            await asyncio.sleep(0.1)
        await asyncio.sleep(BACKGROUND_OUTPUT_GRACE_SEC)

    try:
        stream_tasks = [
            asyncio.create_task(read_stream(proc.stdout)),
            asyncio.create_task(read_stream(proc.stderr)),
        ]
        wait_task = asyncio.create_task(proc.wait())
        completion_task = asyncio.gather(wait_task, *stream_tasks)
        abort_task = asyncio.create_task(wait_for_abort())
        held_task = asyncio.create_task(wait_for_held_output())

        stopped_early = False
        try:
            done, _pending = await asyncio.wait(
                [completion_task, abort_task, held_task],
                timeout=timeout_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                timed_out = True
            elif abort_task in done and ctx.aborted:
                aborted = True
            elif completion_task in done:
                completion_task.result()
            else:
                background_held = True
        except asyncio.TimeoutError:
            timed_out = True
        except BaseException:
            # Cancelled (stopping a session cancels its step) or failed while
            # waiting: the command must not keep running after the call ends.
            stopped_early = True
            raise
        finally:
            if timed_out or aborted or background_held or stopped_early:
                await kill_process_tree(proc)
            for task in (completion_task, abort_task, held_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(completion_task, abort_task, held_task, return_exceptions=True)

        # Check for abort
        if ctx.aborted and not timed_out:
            aborted = True

        # Wait for process to finish
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
    except BaseException:
        # Cancelled or failed before the spilled copy was complete: drop it
        # (it is still in Flocks' own staging area, never published).
        if spill_copy is not None:
            from flocks.tool.truncation import discard_scratch_file

            discard_scratch_file(spill_copy)
            spill_copy = None
            spill_file = None
        raise

    exit_code = proc.returncode
    if spill_copy is not None:
        try:
            from flocks.tool.truncation import finish_scratch_file

            # Published into the workspace and recorded only once complete.
            spill_path = str(finish_scratch_file(spill_copy))
        except Exception as exc:
            log.warn("bash.output_spill_record_failed", {"error": str(exc)})
            spill_path = None
        spill_copy = None
        spill_file = None
    output = current_output()
    output_truncated = total_bytes > kept_bytes
    update_output_metadata(force=True)

    # Build result metadata
    result_metadata = []
    if timed_out:
        note = f"bash tool terminated command after exceeding timeout {timeout_ms} ms"
        if timeout_ms >= MAX_TIMEOUT_MS:
            note += (
                " (the maximum); run longer jobs in the background with output redirected"
                " to a file, e.g. nohup <command> > /tmp/job.log 2>&1 &, and check the file"
            )
        result_metadata.append(note)
    if background_held:
        result_metadata.append(
            "the command exited, but background processes it started still held its output open;"
            " bash tool stopped waiting and stopped the command's process group, which also stops"
            " processes this command started with their output redirected. To wait for background"
            " jobs, end the command with `wait`; to keep a process running, start it in its own call"
            " with its output redirected to a file, e.g. nohup <command> > /tmp/job.log 2>&1 &"
        )
    if aborted:
        result_metadata.append("User aborted the command")
    if output_truncated:
        note = f"output truncated at {MAX_OUTPUT_BYTES} bytes (command produced {total_bytes} bytes)"
        if spill_path:
            note += f"; full output saved to: {spill_path}"
        result_metadata.append(note)

    def clip(text: str) -> str:
        return text[:MAX_METADATA_LENGTH] + "\n\n..." if len(text) > MAX_METADATA_LENGTH else text

    notes = "\n\n<bash_metadata>\n" + "\n".join(result_metadata) + "\n</bash_metadata>" if result_metadata else ""
    clipped_body = clip(output)
    output += notes

    # Truncate output for metadata; the notes stay whole (the WebUI reads them at the end).
    truncated_output = clipped_body + notes

    # Determine success based on exit code
    success = exit_code == 0 if exit_code is not None else not timed_out and not aborted
    error_message = None
    if not success:
        error_message = _build_error_message(
            output=clipped_body,
            exit_code=exit_code,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
            aborted=aborted,
            notes=notes,
        )

    metadata = {
        "output": truncated_output,
        "exit": exit_code,
        "description": description or command,
        "timed_out": timed_out,
        "aborted": aborted,
        **(extra_metadata or {}),
    }
    if background_held:
        metadata["background_stopped"] = True
    if output_truncated:
        metadata["truncated"] = True
        metadata["total_bytes"] = total_bytes
        if spill_path:
            metadata["output_path"] = spill_path

    return ToolResult(
        success=success,
        output=output,
        error=error_message,
        title=description or command,
        truncated=output_truncated,
        metadata=metadata,
    )
