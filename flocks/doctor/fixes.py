"""What an approved batch does.

A batch runs the operations it was shown with -- the same paths, the same
command -- and looks at each target once more right before it acts: something
that changed since the plan was shown is left alone and said so.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

from flocks.doctor.model import CHMOD, COMMAND, DELETE, MOVE, STOP, WRITE, Batch, Context, FixError, HandoffStarted

Say = Callable[[str], None]

DEPENDENCY_SYNC_TIMEOUT_SECONDS = 20 * 60
# As `flocks stop` waits for the daemon before it gives up on it.
SERVICE_STOP_TIMEOUT_SECONDS = 30
WINDOWS_HANDOFF_ENV = "FLOCKS_DOCTOR_WINDOWS_HANDOFF"
JOURNAL_NAME = "doctor.log"


def _default_index() -> str | None:
    """The package index a mainland-China install syncs from, as the installer and the updater choose it."""
    explicit = os.getenv("FLOCKS_UV_DEFAULT_INDEX")
    if explicit:
        return explicit
    try:
        from flocks.cli.install_profile import cn_installer_environment, is_cn_install_language

        if is_cn_install_language():
            return cn_installer_environment().get("FLOCKS_UV_DEFAULT_INDEX")
    except Exception:
        pass
    return None


def dependency_sync_command(uv: str) -> list[str]:
    """``uv sync`` as the updater runs it: ``--inexact`` keeps what people installed on top."""
    command = [uv, "sync", "--inexact", "--no-python-downloads"]
    index = _default_index()
    if index:
        command.extend(["--default-index", index])
    return command


def _sync_environment() -> dict[str, str]:
    environment = dict(os.environ)
    if sys.platform != "win32":
        home = str(Path.home())
        extra = [os.path.join(home, ".local", "bin"), os.path.join(home, ".cargo", "bin"), "/usr/local/bin"]
        entries = environment.get("PATH", "").split(os.pathsep)
        environment["PATH"] = os.pathsep.join(entries + [item for item in extra if item not in entries])
    return environment


def run_dependency_sync(context: Context, batch: Batch, say: Say) -> None:
    operation = next(item for item in batch.operations if item.kind == COMMAND)
    if sys.platform == "win32" and os.environ.get(WINDOWS_HANDOFF_ENV) != "1":
        _start_windows_handoff(context, batch)
        raise HandoffStarted(
            "Windows 上要等当前的 flocks.exe 退出才能替换它：依赖会在这个窗口里接着装，装完再运行一次 flocks doctor 看结果"
        )
    if any(item.kind == STOP for item in batch.operations):
        _stop_service(context, say)
    say(f"$ {operation.target}")
    try:
        completed = subprocess.run(
            list(operation.argv),
            cwd=str(context.install_root),
            env=_sync_environment(),
            stdin=subprocess.DEVNULL,
            timeout=DEPENDENCY_SYNC_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise FixError(f"uv sync 跑了 {DEPENDENCY_SYNC_TIMEOUT_SECONDS // 60} 分钟还没结束，已经停掉") from exc
    except OSError as exc:
        raise FixError(f"uv 启动不了：{exc}") from exc
    if completed.returncode != 0:
        hint = "；镜像源连不上时可以设 FLOCKS_UV_DEFAULT_INDEX 换一个再试" if "--default-index" in operation.argv else ""
        raise FixError(f"uv sync 退出码 {completed.returncode}（上面是它的输出）{hint}")
    if any(item.kind == STOP for item in batch.operations):
        say("服务还停着：确认没有问题后执行 flocks start")


def _stop_service(context: Context, say: Say) -> None:
    from flocks.doctor.environment import probe_service, request_daemon_stop, wait_until_stopped

    state = probe_service(context)
    if not state.running:
        say("服务已经停了")
        return
    if state.daemon_pid is None:
        raise FixError(f"{state.summary}，这里没法替它停：先结束这个进程，再运行 flocks doctor")
    if not request_daemon_stop(context):
        raise FixError(f"daemon（PID {state.daemon_pid}）没有接受停止请求：先结束这个进程，再运行 flocks doctor")
    if not wait_until_stopped(context, state.daemon_pid, SERVICE_STOP_TIMEOUT_SECONDS):
        raise FixError(
            f"服务 {SERVICE_STOP_TIMEOUT_SECONDS} 秒内没有停下来（daemon PID {state.daemon_pid}）："
            "结束这个进程后再运行 flocks doctor"
        )
    say(f"服务已停止（daemon PID {state.daemon_pid}）")


def _start_windows_handoff(context: Context, batch: Batch) -> None:
    """Rerun this batch, approved as it is, once the current console entry point has exited."""
    python = context.venv_python if context.venv_python.exists() else Path(sys.executable)
    script = "; ".join(
        [
            "$ErrorActionPreference = 'Stop'",
            f"Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue",
            f"& {_quote_powershell(str(python))} -m flocks.cli.main doctor --yes --only {batch.id}",
            "exit $LASTEXITCODE",
        ]
    )
    command = [_find_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]
    environment = dict(os.environ)
    environment[WINDOWS_HANDOFF_ENV] = "1"
    try:
        subprocess.Popen(command, cwd=str(context.install_root), env=environment, close_fds=True)
    except OSError as exc:
        raise FixError(f"起不来接手的 PowerShell：{exc}") from exc


def _quote_powershell(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _find_powershell() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell"


def run_command_link(context: Context, batch: Batch, say: Say) -> None:
    for operation in batch.operations:
        path = Path(operation.target)
        if operation.kind == DELETE:
            if path.is_symlink() and not path.exists():
                path.unlink()
                say(f"删掉失效的链接 {path}")
            elif path.exists() or path.is_symlink():
                raise FixError(f"{path} 已经不是失效的链接了，没有动它")
        elif operation.kind == WRITE:
            if path.exists() or path.is_symlink():
                raise FixError(f"{path} 现在已经有东西了，没有覆盖")
            path.parent.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                try:
                    path.write_text(operation.destination, encoding="oem")
                except LookupError:
                    path.write_text(operation.destination, encoding="utf-8")
                say(f"写好 {path}")
            else:
                os.symlink(operation.destination, path)
                say(f"建好链接 {path} -> {operation.destination}")


def run_leftovers(context: Context, batch: Batch, say: Say) -> None:
    from flocks.doctor.checks import leftover_kind

    failed = []
    for operation in batch.operations:
        path = Path(operation.target)
        if not leftover_kind(context, path):
            say(f"跳过 {path}：已经不在，或者不再是升级残留")
            continue
        try:
            if operation.kind == MOVE:
                destination = Path(operation.destination)
                if destination.exists():
                    say(f"跳过 {path}：{destination} 已经有了")
                    continue
                os.rename(path, destination)
                say(f"挪回 {destination}")
            elif operation.kind == DELETE:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                say(f"删除 {path}")
        except OSError as exc:
            failed.append(f"{path}：{exc.strerror or exc}")
    if failed:
        raise FixError("有 {} 处没处理掉：{}".format(len(failed), "；".join(failed[:5])))


def run_permissions(context: Context, batch: Batch, say: Say) -> None:
    uid = os.getuid() if hasattr(os, "getuid") else None
    failed = []
    changed = 0
    for operation in batch.operations:
        if operation.kind != CHMOD:
            continue
        path = Path(operation.target)
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or (uid is not None and info.st_uid != uid):
                say(f"跳过 {path}：不是当前账号的普通文件或目录了")
                continue
            needed = stat.S_IWUSR | stat.S_IRUSR | (stat.S_IXUSR if stat.S_ISDIR(info.st_mode) else 0)
            os.chmod(path, stat.S_IMODE(info.st_mode) | needed)
            changed += 1
        except OSError as exc:
            failed.append(f"{path}：{exc.strerror or exc}")
    say(f"改了 {changed} 个文件或目录的权限")
    if failed:
        raise FixError("有 {} 个没改成：{}".format(len(failed), "；".join(failed[:5])))


def append_journal(context: Context, lines: list[str]) -> None:
    """Keep what a run changed where support can read it later; best effort, never a reason to fail."""
    try:
        context.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(context.log_dir / JOURNAL_NAME, "a", encoding="utf-8") as stream:
            for line in lines:
                stream.write(f"{stamp} {line}\n")
    except OSError:
        pass
