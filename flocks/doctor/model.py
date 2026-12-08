"""What a check reports and what a repair is made of."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

OK = "ok"
WARN = "warn"
FAIL = "fail"
SKIP = "skip"

# What an operation does to the machine, as the approval prompt names it.
DELETE = "delete"
MOVE = "move"
WRITE = "write"
CHMOD = "chmod"
COMMAND = "command"
DATABASE = "database"
STOP = "stop"

OPERATION_WORDS = {
    DELETE: "删除",
    MOVE: "移动",
    WRITE: "写入",
    CHMOD: "改权限",
    COMMAND: "运行",
    DATABASE: "改数据库",
    STOP: "停止",
}


class FixError(RuntimeError):
    """A batch stopped: what it says is shown to the person as it is."""


class HandoffStarted(Exception):
    """The batch goes on in a helper once this process has exited (Windows keeps
    the running ``flocks.exe`` locked while its environment is replaced)."""


@dataclass(frozen=True)
class Operation:
    """One change a batch makes.  ``target`` is exactly what is acted on."""

    kind: str
    target: str
    detail: str = ""
    # Where a moved file goes or a link points; the content of a written file.
    destination: str = ""
    # The command as it is run, for a ``command`` operation.
    argv: tuple[str, ...] = ()


@dataclass
class Batch:
    """Changes that belong together and are approved together."""

    id: str
    title: str
    # One line: what happens, how much of it, and whether it can be undone.
    summary: str
    operations: list[Operation]
    run: Callable[["Context", "Batch", Callable[[str], None]], None]
    reversible: bool = False
    needs_service_stopped: bool = False
    # The batch stops the running service itself, as its first operation.
    stops_service: bool = False
    needs_network: bool = False
    estimate: str = ""
    # Why the batch cannot run now; the plan shows it and never asks.
    blocked: str = ""


@dataclass
class Finding:
    """What one check found."""

    check: str
    title: str
    status: str
    summary: str
    details: list[str] = field(default_factory=list)
    # What the person can do when there is no batch for it.
    hint: str = ""
    batch: Optional[Batch] = None


@dataclass
class ServiceState:
    """Whether this runtime root's service runs, as far as it could be told."""

    running: Optional[bool]  # None: could not be told
    summary: str
    daemon_pid: Optional[int] = None
    backend_state: str = ""
    backend_health: str = ""
    backend_port: Optional[int] = None
    last_error: str = ""


@dataclass
class Context:
    """The installation a run looks at."""

    install_root: Path
    flocks_root: Path
    config_dir: Path
    data_dir: Path
    log_dir: Path
    run_dir: Path
    deploy_mode: str
    python: Path
    service: Optional[ServiceState] = None
    # Why nothing may be changed right now ("" when changes are fine).
    upgrade_in_progress: str = ""
    verbose: bool = False

    @property
    def source_install(self) -> bool:
        """A source tree with its own ``.venv``: what the built-in updater maintains."""
        return (self.install_root / "pyproject.toml").is_file()

    @property
    def venv_python(self) -> Path:
        if sys.platform == "win32":
            return self.install_root / ".venv" / "Scripts" / "python.exe"
        return self.install_root / ".venv" / "bin" / "python"


def home_relative(path: Path | str) -> str:
    """A path as people write it: under the home directory as ``~/...``."""
    text = str(path)
    home = os.path.expanduser("~")
    if home and home != os.sep and (text == home or text.startswith(home + os.sep)):
        return "~" + text[len(home):]
    return text


def format_size(size: int) -> str:
    value = float(max(size, 0))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
