"""The bash tool returns instead of spinning on a command that cannot finish.

Three things kept a session on one command (INC-F61C465F): a model-chosen
timeout of hours, a command waiting on the server's own stdin, and a background
process still holding the command's output after the shell had exited. Stopping
the session also left the command running.
"""

import asyncio
import os
import signal
import sys
import time

import pytest

from flocks.project.instance import Instance
from flocks.sandbox.types import BashSandboxConfig
from flocks.session.streaming.stream_processor import _resolve_tool_error
from flocks.tool.code import bash as bash_module
from flocks.tool.code.bash import bash_tool
from flocks.tool.registry import ToolContext

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and process groups")


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(Instance, "contains_path", classmethod(lambda cls, path: True))
    return ToolContext(session_id="s-bash", message_id="m-bash", extra={"workspace_dir": str(tmp_path)})


@pytest.fixture
def blocking_stdin():
    """This process's stdin is a pipe nobody writes to, like an idle terminal."""
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)


async def _run(ctx, command, timeout=None):
    started = time.monotonic()
    # The outer limit only keeps a regression from hanging the suite.
    result = await asyncio.wait_for(bash_tool(ctx, command=command, timeout=timeout), 40)
    return result, time.monotonic() - started


def _pid_after(output: str, marker: str) -> int:
    return int(output.split(marker, 1)[1].split()[0])


def _gone(pid: int, within: float = 3.0) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@posix_only
@pytest.mark.asyncio
async def test_a_timeout_of_hours_is_held_to_the_maximum(ctx, monkeypatch) -> None:
    monkeypatch.setattr(bash_module, "MAX_TIMEOUT_MS", 500)

    result, elapsed = await _run(ctx, "sleep 30", timeout=3_600_000)

    assert result.metadata["timed_out"] is True
    assert result.error.startswith("Command timed out after 500 ms")
    assert "(the maximum)" in result.output
    assert elapsed < 10


@posix_only
@pytest.mark.asyncio
async def test_the_model_is_told_to_run_longer_jobs_in_the_background(ctx, monkeypatch) -> None:
    """A failed call reaches the model as its error text, not its output."""
    monkeypatch.setattr(bash_module, "MAX_TIMEOUT_MS", 300)

    result, _elapsed = await _run(ctx, "sleep 30", timeout=3_600_000)

    told = _resolve_tool_error(result)
    assert told.startswith("Command timed out after 300 ms")
    assert "nohup <command> > /tmp/job.log 2>&1 &" in told


@posix_only
@pytest.mark.asyncio
async def test_a_failed_command_with_long_output_still_says_why_background_processes_ended(ctx) -> None:
    command = "awk 'BEGIN { for (i = 0; i < 35000; i++) printf \"x\" }'; sleep 30 & exit 7"

    result, elapsed = await _run(ctx, command, timeout=20_000)

    told = _resolve_tool_error(result)
    assert elapsed < 8
    assert told.startswith("Command failed with exit code 7")
    assert result.metadata["output"].endswith("</bash_metadata>")
    assert "start it in its own call with its output redirected to a file" in told
    assert told.count("<bash_metadata>") == 1


@posix_only
@pytest.mark.asyncio
async def test_a_short_failed_command_names_its_notes_once(ctx) -> None:
    result, _elapsed = await _run(ctx, "echo some-output; sleep 30 & exit 3", timeout=20_000)

    told = _resolve_tool_error(result)
    assert told.startswith("Command failed with exit code 3\n\nsome-output")
    assert told.count("<bash_metadata>") == 1
    assert told.endswith("</bash_metadata>")


@posix_only
@pytest.mark.asyncio
async def test_a_service_to_keep_belongs_in_its_own_call(ctx) -> None:
    """Ending a held command ends everything it started: the note and the description say so."""
    result, _elapsed = await _run(
        ctx, "nohup sleep 30 > /dev/null 2>&1 & echo kept $!; (sleep 5; echo helper) &", timeout=20_000
    )

    assert result.metadata["background_stopped"] is True
    assert "also stops processes this command started with their output redirected" in result.output
    assert "in its own call" in result.output
    assert "`wait`" in result.output
    assert _gone(_pid_after(result.output, "kept "))
    assert "in its own call" in bash_module._get_unix_shell_description("/work")


@posix_only
@pytest.mark.asyncio
async def test_a_command_reading_input_gets_end_of_input_instead_of_waiting(ctx, blocking_stdin) -> None:
    result, elapsed = await _run(ctx, "cat; echo after-input", timeout=5_000)

    assert result.metadata["timed_out"] is False
    assert result.success is True
    assert "after-input" in result.output
    assert elapsed < 4


@posix_only
@pytest.mark.asyncio
async def test_a_background_process_left_on_the_output_does_not_hold_the_command(ctx) -> None:
    result, elapsed = await _run(ctx, "sleep 30 & echo started $!", timeout=20_000)

    assert elapsed < 8
    assert result.success is True
    assert result.metadata["timed_out"] is False
    assert result.metadata["background_stopped"] is True
    assert "start it in its own call with its output redirected to a file" in result.output
    assert _gone(_pid_after(result.output, "started "))


@posix_only
@pytest.mark.asyncio
async def test_a_background_process_with_its_output_redirected_keeps_running(ctx) -> None:
    result, elapsed = await _run(ctx, "nohup sleep 30 > /dev/null 2>&1 & echo started $!", timeout=20_000)
    pid = _pid_after(result.output, "started ")
    try:
        assert elapsed < 4
        assert result.success is True
        assert "background_stopped" not in result.metadata
        assert not _gone(pid, within=0.5)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@posix_only
@pytest.mark.asyncio
async def test_a_short_background_job_is_still_waited_for(ctx) -> None:
    result, _elapsed = await _run(ctx, "(sleep 0.5; echo late-line) & echo first-line", timeout=20_000)

    assert result.success is True
    assert "late-line" in result.output
    assert "background_stopped" not in result.metadata


@posix_only
@pytest.mark.asyncio
async def test_a_timed_out_command_is_ended_with_its_whole_process_group(ctx) -> None:
    result, elapsed = await _run(ctx, "sleep 30 & echo child $!; sleep 30", timeout=1_000)

    assert result.metadata["timed_out"] is True
    assert result.success is False
    assert elapsed < 6
    assert _gone(_pid_after(result.output, "child "))


@posix_only
@pytest.mark.asyncio
async def test_stopping_the_session_ends_the_command_too(ctx) -> None:
    """Stopping a session sets the abort and cancels the step at once; the cancel wins."""
    marker = ctx.extra["workspace_dir"] + "/child.pid"
    call = asyncio.create_task(bash_tool(ctx, command=f"sleep 30 & echo $! > {marker}; sleep 30", timeout=20_000))
    for _ in range(100):
        if os.path.exists(marker) and open(marker).read().strip():
            break
        await asyncio.sleep(0.05)
    child = int(open(marker).read())

    ctx.abort.set()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert _gone(child)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["host", "windows host", "sandbox"])
async def test_every_way_of_starting_a_command_gives_it_no_input(ctx, monkeypatch, tmp_path, where) -> None:
    started_with = {}

    async def refuse_to_start(*args, **kwargs):
        started_with.update(kwargs)
        raise OSError("not started in this test")

    monkeypatch.setattr(asyncio, "create_subprocess_shell", refuse_to_start)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_to_start)

    if where == "sandbox":
        monkeypatch.setattr("flocks.sandbox.engine.resolve_docker_binary", lambda: "docker")
        result = await bash_module._execute_sandboxed(
            ctx=ctx,
            command="echo hi",
            cwd=str(tmp_path),
            sandbox=BashSandboxConfig(
                container_name="sandbox-test", workspace_dir=str(tmp_path), container_workdir="/workspace"
            ),
            timeout_sec=1,
            timeout_ms=1000,
            description=None,
        )
    else:
        if where == "windows host":
            monkeypatch.setattr(bash_module.sys, "platform", "win32")
            monkeypatch.setattr(bash_module, "_get_windows_shell_command", lambda c: ("pwsh", ["pwsh", "-Command", c]))
        result = await bash_module._execute_host(
            ctx=ctx, command="echo hi", cwd=str(tmp_path), timeout_sec=1, timeout_ms=1000, description=None
        )

    assert result.success is False
    assert started_with["stdin"] == asyncio.subprocess.DEVNULL


def test_the_description_states_the_limits() -> None:
    unix = bash_module._get_unix_shell_description("/work")
    powershell = bash_module._get_powershell_description("C:\\work")

    for text in (unix, powershell):
        assert f"up to {bash_module.MAX_TIMEOUT_MS}ms" in text
        assert "stdin is empty" in text
    assert "nohup <command> > /tmp/job.log 2>&1 &" in unix
