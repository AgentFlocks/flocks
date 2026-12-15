"""Where the installation is and what state it is in, read without changing it."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from flocks.doctor.model import Context, ServiceState, home_relative

# How long an upgrade's last progress note counts as "still running".  Each of
# its steps is bounded (dependency sync and the interface build at 300 s each),
# so a note older than this belongs to an upgrade that was cut off.
UPGRADE_RUNNING_GRACE_SECONDS = 30 * 60
CONTROL_SOCKET_NAME = "service-daemon.sock"
CONTROL_PORT_NAME = "service-daemon.port"
DAEMON_LOG_NAME = "daemon.log"
LEGACY_CONTROL_PORT = 48765
HANDOFF_MODULE = "flocks.updater.restart_handoff"
DEFAULT_SERVICE_PORT = 5173


def install_root() -> Path:
    """The source tree (or site-packages parent) this code runs from, as ``service_manager.repo_root``."""
    override = os.getenv("FLOCKS_REPO_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def _deploy_module() -> Any:
    """``flocks/updater/deploy.py`` by file: its package's ``__init__`` imports the whole runtime."""
    path = Path(__file__).resolve().parents[1] / "updater" / "deploy.py"
    spec = importlib.util.spec_from_file_location("_flocks_doctor_deploy", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def deploy_mode() -> str:
    """``source``, ``offline``, ``docker`` or ``managed``; a managed install stays one whatever a shell says."""
    try:
        deploy = _deploy_module()
        if deploy.declared_managed():
            return "managed"
        return str(deploy.detect_deploy_mode())
    except Exception:
        return "source"


def service_port(state: Optional[ServiceState]) -> int:
    """Where the service listens, or would: what its last start recorded, else what a start from here uses."""
    if state is not None and state.backend_port:
        return state.backend_port
    from flocks.cli.service_config import ServiceConfigError, configured_port

    try:
        return configured_port()
    except ServiceConfigError:
        return DEFAULT_SERVICE_PORT  # `flocks start` says what is wrong with the setting


def managed_install_to_ask(context: Context) -> Any:
    """The managed install (``deploy.ManagedInstall``) a ``flocks doctor`` typed here is about, else ``None``.

    It is when this data directory is that install's, or when this copy would serve
    on its port: what people see at that address is then the other install's, and
    nothing repaired here changes it.  Somebody who keeps both asks for neither.
    """
    try:
        deploy = _deploy_module()
        if context.deploy_mode == "managed":
            return next(iter(deploy.managed_installs()), None)
        if deploy.beside_managed_allowed():
            return None
        return deploy.managed_install_on_port(service_port(context.service))
    except Exception:
        return None


def is_supervised_process(command_line: str) -> bool:
    """Whether a process is a managed install's service, by its command line."""
    try:
        return bool(command_line) and bool(_deploy_module().supervised_process(command_line))
    except Exception:
        return False


def _directories() -> tuple[Path, Path, Path]:
    """Runtime root, configuration and data directories, as the runtime resolves them."""
    try:
        from flocks import db_backend

        return db_backend.runtime_root(), db_backend.config_dir(), db_backend.data_dir()
    except Exception:
        root = Path(os.environ.get("FLOCKS_ROOT") or Path.home() / ".flocks").expanduser()
        return root, root / "config", root / "data"


def _log_dir(root: Path) -> Path:
    explicit = os.getenv("FLOCKS_LOG_DIR")
    if explicit:
        return Path(explicit).expanduser()
    state = os.getenv("XDG_STATE_HOME")
    if state:
        return Path(state).expanduser() / "flocks" / "logs"
    return root / "logs"


def build_context(*, verbose: bool = False) -> Context:
    root, config, data = _directories()
    context = Context(
        install_root=install_root(),
        flocks_root=root,
        config_dir=config,
        data_dir=data,
        log_dir=_log_dir(root),
        # The service keeps its records under the root itself (service_manager.runtime_paths).
        run_dir=root / "run",
        deploy_mode=deploy_mode(),
        python=Path(sys.executable),
        verbose=verbose,
    )
    context.service = probe_service(context)
    context.upgrade_in_progress = upgrade_in_progress(context)
    return context


# ------------------------------------------------------------------ #
# The service
# ------------------------------------------------------------------ #


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("flocks.local", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def _control_port(run_dir: Path) -> int:
    raw = os.getenv("FLOCKS_CONTROL_PORT") or ""
    if raw.isdigit() and 0 < int(raw) < 65536:
        return int(raw)
    try:
        recorded = (run_dir / CONTROL_PORT_NAME).read_text(encoding="utf-8").strip()
    except OSError:
        recorded = ""
    if recorded.isdigit() and 0 < int(recorded) < 65536:
        return int(recorded)
    return LEGACY_CONTROL_PORT


def _uses_tcp_control() -> bool:
    return sys.platform == "win32" or not hasattr(socket, "AF_UNIX")


def _control_connection(context: Context, timeout: float) -> Optional[http.client.HTTPConnection]:
    """A connection to this runtime root's daemon control API, as ``flocks status`` opens it."""
    if _uses_tcp_control():
        return http.client.HTTPConnection("127.0.0.1", _control_port(context.run_dir), timeout=timeout)
    path = context.run_dir / CONTROL_SOCKET_NAME
    if not path.exists():
        return None
    return _UnixConnection(str(path), timeout)


def read_daemon_status(context: Context, timeout: float = 2.0) -> Optional[dict[str, Any]]:
    """``GET /status`` of this runtime root's daemon; ``None`` when none answers.

    One request, as ``flocks status`` sends it.  Over TCP the answer has to
    name this root's daemon log, or it is another instance's daemon.
    """
    connection = _control_connection(context, timeout)
    if connection is None:
        return None
    try:
        connection.request("GET", "/status")
        response = connection.getresponse()
        if response.status != 200:
            return None
        payload = json.loads(response.read(1 << 20).decode("utf-8", "replace"))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()
    if not isinstance(payload, dict):
        return None
    if _uses_tcp_control():
        daemon = payload.get("daemon") if isinstance(payload.get("daemon"), dict) else {}
        log_path = daemon.get("log_path")
        # Where the daemon logs (service_manager.runtime_paths), whatever FLOCKS_LOG_DIR says of the app's log.
        expected = context.flocks_root / "logs" / DAEMON_LOG_NAME
        if not isinstance(log_path, str) or os.path.normcase(os.path.abspath(log_path)) != os.path.normcase(
            os.path.abspath(str(expected))
        ):
            return None
    return payload


def request_daemon_stop(context: Context, timeout: float = 5.0) -> bool:
    """``POST /stop`` to this runtime root's daemon, as ``flocks stop`` sends it; whether it agreed.

    The daemon answers at once and stops the backend before it exits itself.
    """
    if read_daemon_status(context) is None:  # this root's daemon, or nothing is sent
        return False
    connection = _control_connection(context, timeout)
    if connection is None:
        return False
    try:
        connection.request("POST", "/stop", body=b"{}", headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        response.read(1 << 16)
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def wait_until_stopped(context: Context, daemon_pid: Optional[int], timeout: float) -> bool:
    """Whether the control API went quiet and the daemon process exited within *timeout* seconds."""
    deadline = time.monotonic() + timeout
    while True:
        if read_daemon_status(context, timeout=1.0) is None and not (daemon_pid and _pid_alive(daemon_pid)):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return f'"{pid}"' in completed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _recorded_backend(run_dir: Path) -> tuple[Optional[int], Optional[int]]:
    """PID and port of the backend the last ``flocks start`` recorded, when readable."""
    candidates = [run_dir / "backend.pid"]
    runtime_dir = run_dir / "backend-runtime"
    try:
        candidates.extend(sorted(runtime_dir.iterdir()))
    except OSError:
        pass
    for path in candidates:
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if raw.isdigit():
            return int(raw), None
        try:
            payload = json.loads(raw)
        except ValueError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("pid"), int):
            port = payload.get("port")
            return payload["pid"], port if isinstance(port, int) else None
    return None, None


def probe_service(context: Context) -> ServiceState:
    """Whether the service of this runtime root runs: the daemon's own word, else its records."""
    try:
        status = read_daemon_status(context)
    except OSError as exc:  # the run directory out of reach (a root that sudo made root's)
        where = home_relative(exc.filename or context.run_dir)
        return ServiceState(running=None, summary=f"当前账号进不去 {where}，没法判断")
    if status is not None:
        daemon = status.get("daemon") if isinstance(status.get("daemon"), dict) else {}
        backend = status.get("backend") if isinstance(status.get("backend"), dict) else {}
        state = str(backend.get("state") or "")
        health = str(backend.get("health") or "")
        port = backend.get("port") if isinstance(backend.get("port"), int) else None
        pid = daemon.get("pid") if isinstance(daemon.get("pid"), int) else None
        words = f"在运行（daemon PID {pid}，flocks state={state or '?'}"
        if health and health != state:
            words += f" health={health}"
        if port:
            words += f"，端口 {port}"
        return ServiceState(
            running=True,
            summary=words + "）",
            daemon_pid=pid,
            backend_state=state,
            backend_health=health,
            backend_port=port,
            last_error=str(backend.get("last_error") or ""),
        )
    pid, port = _recorded_backend(context.run_dir)
    if pid is not None and _pid_alive(pid):
        # A process the last start recorded is alive but no daemon answers: do
        # not call the service stopped on the strength of a silent socket.
        return ServiceState(
            running=True,
            summary=f"daemon 没有应答，但上次启动记录的进程还在（PID {pid}）",
            backend_port=port,
        )
    return ServiceState(running=False, summary="没有运行", backend_port=port)


# ------------------------------------------------------------------ #
# An upgrade under way
# ------------------------------------------------------------------ #


def read_json(path: Path, limit: int = 1 << 20) -> Optional[dict[str, Any]]:
    try:
        with open(path, "rb") as stream:
            payload = json.loads(stream.read(limit + 1).decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def seconds_since(stamp: object) -> Optional[float]:
    """Seconds since an ISO time a record holds; ``None`` when it holds none."""
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - moment).total_seconds()


def handoff_processes() -> Optional[list[int]]:
    """PIDs of upgrade handoffs running on this machine (any instance's); ``None`` when it cannot be told."""
    if sys.platform == "win32":
        return None
    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    pids = []
    for line in completed.stdout.splitlines():
        pid_text, _, command = line.strip().partition(" ")
        if HANDOFF_MODULE in command and pid_text.isdigit() and int(pid_text) != os.getpid():
            pids.append(int(pid_text))
    return pids


def upgrade_in_progress(context: Context) -> str:
    """Why nothing may be changed now, or ``""``.

    The handoff of an upgrade stops the service, replaces the source and syncs
    the environment; a repair running beside it would work on the same files.
    """
    pids = handoff_processes()
    if pids:
        return f"升级正在进行（进程 PID {', '.join(str(pid) for pid in pids)}），等它结束后再运行 flocks doctor"
    if pids is not None:
        # The process list was read and no handoff is in it: a record still
        # saying "running" belongs to an upgrade that was cut off.
        return ""
    record = read_json(context.run_dir / "upgrade-result.json")
    if record and record.get("phase") == "running":
        age = seconds_since(record.get("updated_at"))
        if age is not None and 0 <= age < UPGRADE_RUNNING_GRACE_SECONDS:
            step = record.get("step") or "?"
            return (
                f"升级正在进行（{int(age // 60)} 分钟前还在更新进度，步骤 {step}），"
                "等它结束后再运行 flocks doctor"
            )
    return ""

