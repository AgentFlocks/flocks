"""One click on the settings page installs the Docker the offline package carries.

Installing Docker takes root. From the service it can be done in two ways, and
where neither is there the page keeps showing the command for a terminal:

- ``direct``: the service itself runs as root (an install root made and runs).
  It runs the package's ``install-docker.sh``.
- ``helper``: the service runs as an ordinary account and root left a helper
  on the machine (``packaging/linux/sandbox/setup-helper.sh install``, done by
  the offline installer): a systemd socket only this account may connect to.
  Connecting asks; systemd starts root's unit, which runs the installer for
  this account and answers in ``status`` and ``log`` in the helper's
  directory. When the account is on Docker and the service is not yet, the
  helper restarts the service -- a running process does not get a new group.
  A socket rather than a file to write, so that a service confined to a
  read-only view of the machine (``ProtectSystem=strict``) can still ask.

Nothing here decides whether the machine should allow it: that is the
administrator's, by leaving the helper on or turning it off.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Deque, Dict, Optional

from flocks.utils.log import Log

from .engine import ENGINE_NOT_INSTALLED, ENGINE_PERMISSION_DENIED, bundle_installer

log = Log.create(service="sandbox.setup")

SETUP_DIR_ENV = "FLOCKS_SANDBOX_SETUP_DIR"
DEFAULT_SETUP_DIR = "/var/lib/flocks-sandbox-setup"
SETUP_SOCKET_ENV = "FLOCKS_SANDBOX_SETUP_SOCKET"
DEFAULT_SETUP_SOCKET = "/run/flocks-sandbox-setup.sock"

SETUP_IDLE = "idle"
SETUP_RUNNING = "running"
SETUP_SUCCEEDED = "succeeded"
SETUP_FAILED = "failed"

MODE_DIRECT = "direct"
MODE_HELPER = "helper"

# How long the helper gets to take a request up before it counts as not answering.
PICKUP_S = 30.0
# A run that has said "running" for longer than this has died.
STALE_S = 900.0
# How long a success stays worth telling: the page waits for the restart that follows it.
RECENT_S = 180.0
# The installer starts a daemon and loads an image; past this it is ended.
DIRECT_TIMEOUT_S = 900.0

_NO_ANSWER = "The setup helper did not take the request up (systemctl status flocks-sandbox-setup.socket)."


@dataclass
class SandboxSetupStatus:
    """Whether Docker can be installed from the page, and how a run stands."""

    # A way to install exists and this is a state it mends (no Docker, or the account not let onto it).
    available: bool = False
    mode: Optional[str] = None
    state: str = SETUP_IDLE
    # The installer's last lines, or why the helper did not run.
    detail: Optional[str] = None
    # The service is restarted when the account joins the docker group (helper mode).
    restarts_service: bool = False
    # The run that just succeeded ends in that restart: Docker answers once the service is back.
    restarting: bool = False


class SetupUnavailable(RuntimeError):
    """Docker cannot be installed from here (no helper, not root, or nothing to mend)."""


class SetupRunning(RuntimeError):
    """A run is under way."""


# helper mode: the helper's run number when it was last asked, and when; direct mode: the run and what it said
_pending: Dict[str, Any] = {}
_direct: Dict[str, Any] = {}


def setup_dir() -> Path:
    return Path((os.getenv(SETUP_DIR_ENV) or "").strip() or DEFAULT_SETUP_DIR)


def setup_socket() -> Path:
    return Path((os.getenv(SETUP_SOCKET_ENV) or "").strip() or DEFAULT_SETUP_SOCKET)


def _read_small(path: Path, limit: int = 4096) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _read_info(directory: Path) -> Dict[str, str]:
    info: Dict[str, str] = {}
    for line in _read_small(directory / "info").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            info[key.strip()] = value.strip()
    return info


def _read_status(directory: Path) -> Dict[str, Any]:
    try:
        said = json.loads(_read_small(directory / "status") or "{}")
    except ValueError:
        return {}
    return said if isinstance(said, dict) else {}


def _run_number(said: Dict[str, Any]) -> int:
    """Which of the helper's runs an answer is of; it counts them itself."""
    run = said.get("run")
    return run if isinstance(run, int) and not isinstance(run, bool) else 0


def _log_tail(directory: Path, lines: int = 12, limit: int = 1500) -> Optional[str]:
    path = directory / "log"
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - 8192))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    tail = "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
    tail = "\n".join(tail.splitlines()[-lines:])
    return tail[-limit:] or None


def _helper_for(account: Optional[str]) -> Optional[Path]:
    """The helper's directory when root left a helper for *account* and it is listening.

    Its socket is there only while its unit is up (the unit removes it when it
    stops), and only the account it was left for may connect.
    """
    if not sys.platform.startswith("linux") or not account or account == "root":
        return None
    path = setup_socket()
    try:
        if not stat.S_ISSOCK(path.stat().st_mode) or not os.access(path, os.W_OK):
            return None
    except OSError:
        return None
    directory = setup_dir()
    if _read_info(directory).get("user") != account:
        return None
    return directory


def _has_systemd() -> bool:
    """As install-docker.sh asks it: the Docker it installs is a systemd unit."""
    return os.path.isdir("/run/systemd/system")


def _direct_installer() -> Optional[Path]:
    """The package's install-docker.sh when this process is root, the package is root's own and
    the machine is one the installer can install on."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or not _has_systemd():
        return None
    return bundle_installer()


def _helper_state(directory: Path) -> tuple[str, Optional[str], bool, bool]:
    """State, detail, whether a restart follows, and whether an ended run is still news."""
    said = _read_status(directory)
    state = said.get("state")
    try:
        age = time.time() - float(said.get("at") or 0)
    except (TypeError, ValueError):
        age = STALE_S + 1
    if "after" in _pending and _run_number(said) <= _pending["after"]:
        # Asked, and the answer on disk is still an earlier run's.
        if time.monotonic() - float(_pending.get("at") or 0) < PICKUP_S:
            return SETUP_RUNNING, None, False, True
        return SETUP_FAILED, _NO_ANSWER, False, True
    if state == SETUP_RUNNING:
        if age < STALE_S:
            return SETUP_RUNNING, _log_tail(directory), False, True
        return SETUP_FAILED, _log_tail(directory), False, False
    if state == SETUP_FAILED:
        return SETUP_FAILED, _log_tail(directory), False, age < RECENT_S
    if state == SETUP_SUCCEEDED and age < RECENT_S:
        return SETUP_SUCCEEDED, None, said.get("restart") is True, True
    return SETUP_IDLE, None, False, False


def _direct_state() -> tuple[str, Optional[str], bool]:
    """State, detail, and whether an ended run is still news."""
    state = _direct.get("state") or SETUP_IDLE
    lines: Deque[str] = _direct.get("lines") or deque()
    detail = "\n".join(list(lines)[-12:])[-1500:] or None
    fresh = state == SETUP_RUNNING or time.monotonic() - float(_direct.get("ended") or 0) < RECENT_S
    if state == SETUP_SUCCEEDED and not fresh:
        return SETUP_IDLE, None, False
    return state, detail if state in (SETUP_RUNNING, SETUP_FAILED) else None, fresh


async def setup_status(engine_state: str, account: Optional[str], bundle_available: bool) -> SandboxSetupStatus:
    """What the settings page shows of the one-click install.

    *engine_state* is the probe's: the install mends a machine without Docker
    (when the package carries one) and, through the helper, an account that is
    not let onto the Docker that is there.
    """
    status = SandboxSetupStatus()
    helper = _helper_for(account)
    if helper is not None:
        status.mode = MODE_HELPER
        status.restarts_service = bool(_read_info(helper).get("restart"))
        status.state, status.detail, status.restarting, fresh = _helper_state(helper)
        mends = (engine_state == ENGINE_NOT_INSTALLED and bundle_available) or engine_state == ENGINE_PERMISSION_DENIED
    elif _direct_installer() is not None:
        status.mode = MODE_DIRECT
        status.state, status.detail, fresh = _direct_state()
        mends = engine_state == ENGINE_NOT_INSTALLED
    else:
        return status
    status.available = mends
    if not mends and not fresh:
        # Nothing to mend, and no run that has just ended or is still at it: an old outcome is not
        # this page's news. A run of now is told to its end whatever Docker says by then -- the
        # daemon answers before the image is loaded and the trial container has run.
        status.state, status.detail, status.restarting = SETUP_IDLE, None, False
    return status


async def _run_direct(installer: Path) -> None:
    lines: Deque[str] = _direct["lines"]
    code = 1
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "sh", str(installer),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        async def read() -> int:
            assert proc is not None and proc.stdout is not None
            async for raw in proc.stdout:
                lines.append(raw.decode("utf-8", errors="replace").rstrip())
            return await proc.wait()

        code = await asyncio.wait_for(read(), timeout=DIRECT_TIMEOUT_S)
    except asyncio.TimeoutError:
        lines.append(f"install-docker.sh did not finish in {DIRECT_TIMEOUT_S:g}s and was ended")
        if proc is not None:
            proc.kill()
            await proc.wait()
    except OSError as e:
        lines.append(str(e))
    log.info("sandbox.setup.direct.finished", {"exit": code})
    _direct.update(state=SETUP_SUCCEEDED if code == 0 else SETUP_FAILED, ended=time.monotonic())


def _ask(path: Path) -> None:
    """Connect to the helper's socket and hang up: that the connection was made is the request."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3.0)
        connection.connect(str(path))


async def start_setup(engine_state: str, account: Optional[str], bundle_available: bool) -> None:
    """Ask for the install. Returns once it is under way; ``setup_status`` follows it."""
    status = await setup_status(engine_state, account, bundle_available)
    if status.state == SETUP_RUNNING:
        raise SetupRunning("The Docker install is already running.")
    if not status.available:
        raise SetupUnavailable("Docker cannot be installed from the settings page on this server.")
    if status.mode == MODE_HELPER:
        # Noted before asking: the answer is the one of a run after this.
        before = dict(_pending)
        _pending.clear()
        _pending.update(after=_run_number(_read_status(setup_dir())), at=time.monotonic())
        try:
            await asyncio.to_thread(_ask, setup_socket())
        except OSError as e:
            _pending.clear()
            _pending.update(before)
            raise SetupUnavailable(f"The setup helper could not be reached: {e}") from e
        log.info("sandbox.setup.helper.asked", {"after": _pending["after"]})
        return
    installer = _direct_installer()
    if installer is None:
        raise SetupUnavailable("Docker cannot be installed from the settings page on this server.")
    # Looked at again here, with nothing awaited before it is set: two requests at once start one run.
    if _direct.get("state") == SETUP_RUNNING:
        raise SetupRunning("The Docker install is already running.")
    _direct.update(state=SETUP_RUNNING, lines=deque(maxlen=40), ended=None)
    _direct["task"] = asyncio.create_task(_run_direct(installer))
    log.info("sandbox.setup.direct.started", {"installer": str(installer)})
