"""
Deployment mode detection.

Determines whether the current process is running inside a Docker container,
as part of a *managed* release package (an external manager owns upgrades),
from an *offline* installer package (no network upgrades), or from a plain
source (host) installation so that update behaviour can adapt accordingly.
"""

import json
import os
import stat
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, NamedTuple, Optional, Sequence

DeployMode = Literal["docker", "source", "managed", "offline"]

#: Neutral deployment descriptor a package manager/supervisor may drop into the
#: runtime root to declare how this installation is maintained.
DEPLOYMENT_DESCRIPTOR = Path("config") / "deployment.json"
_VALID_MODES = ("docker", "source", "managed", "offline")

DOCKER_UPGRADE_REFUSAL = (
    "In-place upgrade is not supported in Docker deployments. "
    "Please pull the latest image and restart the container."
)
MANAGED_UPGRADE_REFUSAL = (
    "当前为受管部署，升级由部署统一管理，请通过部署流程升级。"
)
OFFLINE_UPGRADE_REFUSAL = (
    "当前实例由离线安装包部署，不支持联网升级。请使用新版 flocks-offline.run 覆盖安装，"
    "安装包自带的组件将从包内目录安装。"
)


def _runtime_root() -> Path:
    override = (os.environ.get("FLOCKS_ROOT") or "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".flocks"


def _descriptor_mode() -> DeployMode | None:
    """Mode declared by ``<FLOCKS_ROOT>/config/deployment.json`` (``{"mode": "managed"}``)."""
    path = _runtime_root() / DEPLOYMENT_DESCRIPTOR
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    mode = payload.get("mode") if isinstance(payload, dict) else None
    if isinstance(mode, str) and mode.strip().lower() in _VALID_MODES:
        return mode.strip().lower()  # type: ignore[return-value]
    return None


@lru_cache(maxsize=1)
def detect_deploy_mode() -> DeployMode:
    """
    Return ``"managed"`` when an external manager owns this installation's
    upgrades, ``"offline"`` for an offline-package installation (no network
    upgrades), ``"docker"`` when the process is running inside a container,
    ``"source"`` otherwise.

    Detection priority:
      1. Explicit ``FLOCKS_DEPLOY_MODE`` environment variable (always wins).
      2. ``FLOCKS_OFFLINE_INSTALL`` set by the offline installer.
      3. ``<FLOCKS_ROOT>/config/deployment.json`` declaring ``{"mode": ...}``.
      4. Presence of ``/.dockerenv`` (created by Docker automatically).
      5. ``/proc/1/cgroup`` containing ``docker`` or ``containerd``.

    ``managed`` is only ever declared (1 or 3), never inferred from what is
    installed. ``offline`` behaves like ``source`` everywhere except that
    network-based upgrades are refused: a component the package ships comes
    from its local copy and core upgrades come from a newer ``flocks-offline.run``.
    """
    env_val = os.environ.get("FLOCKS_DEPLOY_MODE", "").strip().lower()
    if env_val in _VALID_MODES:
        return env_val  # type: ignore[return-value]

    # The offline installer sets this in the service environment; like
    # FLOCKS_DEPLOY_MODE it is an explicit statement by whoever launched the
    # process, so it outranks a descriptor file left in the runtime root.
    if os.environ.get("FLOCKS_OFFLINE_INSTALL", "").strip().lower() in ("1", "true", "yes", "on"):
        return "offline"

    declared = _descriptor_mode()
    if declared is not None:
        return declared

    if Path("/.dockerenv").exists():
        return "docker"

    try:
        cgroup_text = Path("/proc/1/cgroup").read_text(encoding="utf-8")
        if "docker" in cgroup_text or "containerd" in cgroup_text:
            return "docker"
    except Exception:
        pass

    return "source"


def is_managed_deployment() -> bool:
    return detect_deploy_mode() == "managed"


def declared_managed() -> bool:
    """Either explicit signal says a supervisor owns this installation.

    ``FLOCKS_DEPLOY_MODE=managed`` in the environment, or a descriptor in the
    runtime root saying ``managed``.  Unlike :func:`detect_deploy_mode`, not
    cancelled by a later override: ``FLOCKS_DEPLOY_MODE=source`` or
    ``FLOCKS_OFFLINE_INSTALL`` set in a shell does not talk a managed install
    out of its supervisor.  This is the question a security check asks before
    letting a command run its own copy of the runtime beside the supervised
    one; :func:`detect_deploy_mode` answers the different question of how
    upgrades are delivered, where an explicit override is the point.
    """
    if os.environ.get("FLOCKS_DEPLOY_MODE", "").strip().lower() == "managed":
        return True
    return _descriptor_mode() == "managed"


def update_allowed_for_mode(mode: str) -> bool:
    """Whether the built-in updater may fetch and apply a release in *mode*.

    ``offline`` still installs a release shipped with the package (see
    ``perform_update(release=...)`` with a local archive); only network-based
    upgrades are refused, which is what this flag reports.
    """
    return mode not in ("docker", "managed", "offline")


def install_modification_refusal(mode: str | None = None) -> str | None:
    """Reason the built-in updater must not touch this installation's tree, else ``None``.

    Docker images are replaced by pulling a new image and managed release
    packages are upgraded by the supervisor that manages them; ``uv sync`` / source
    replacement from inside the runtime would corrupt either. An offline
    installation is *not* in this set: a release shipped with it is installed
    from disk by the same code paths, only network-based upgrades are refused
    (``update_refusal_reason``).
    """
    current = mode or detect_deploy_mode()
    if current == "docker":
        return DOCKER_UPGRADE_REFUSAL
    if current == "managed":
        return MANAGED_UPGRADE_REFUSAL
    return None


def update_refusal_reason(mode: str | None = None) -> str | None:
    """Return a user-facing reason when network in-place upgrades are refused, else ``None``."""
    current = mode or detect_deploy_mode()
    if current == "offline":
        return OFFLINE_UPGRADE_REFUSAL
    return install_modification_refusal(current)


# ------------------------------------------------------------------ #
# Another installation on this machine that a manager runs
# ------------------------------------------------------------------ #
#
# ``deployment.json`` speaks for one runtime root.  A managed install may keep
# its data in another one (its own service account, or a copy of this one), and
# then nothing above tells an installation started here that the port, and the
# process answering on it, are somebody else's.  Its manager says so in one
# more place, which only an administrator can write: what it declares is run
# (``flocks doctor`` hands over to ``command``), so an untrusted file is none.

#: Where a managed install declares itself for the whole machine (POSIX).
MACHINE_DECLARATION = Path("/etc/flocks/managed-install.json")
#: The same on Windows: under HKEY_LOCAL_MACHINE, the JSON text in one value.
MACHINE_DECLARATION_KEY = r"SOFTWARE\Flocks\ManagedInstall"
MACHINE_DECLARATION_VALUE = "Declaration"
#: One account's own managed install declares itself in its runtime root.
ROOT_DECLARATION = Path("config") / "managed-install.json"
#: Set to 1 by someone who wants both on one machine, knowing it.
BESIDE_MANAGED_ENV = "FLOCKS_ALLOW_BESIDE_MANAGED"
_DECLARATION_LIMIT = 64 * 1024


class ManagedInstall(NamedTuple):
    """A managed install as its manager declares it."""

    source: str  #: where it is declared, for messages
    machine: bool  #: declared for the whole machine, by its administrator
    install_root: str
    command: tuple[str, ...]  #: its ``flocks`` command, arguments follow
    port: Optional[int] = None  #: where its service listens


def beside_managed_allowed() -> bool:
    return os.environ.get(BESIDE_MANAGED_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _missing(path: str) -> bool:
    """Certainly not there; a directory this account may not look into says nothing."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _parse_declaration(text: str, source: str, *, machine: bool) -> Optional[ManagedInstall]:
    """The install *text* declares; ``None`` for anything else, or one that is gone.

    An uninstall that could not clean up leaves a declaration naming a program
    that is no longer there: it must not keep this machine's ``flocks`` from
    starting.
    """
    try:
        payload: Any = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return None
    command, root, port = payload.get("command"), payload.get("install_root"), payload.get("port")
    if not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command):
        return None
    if not isinstance(root, str) or not os.path.isabs(root) or not os.path.isabs(command[0]) or _missing(command[0]):
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        port = None
    return ManagedInstall(source=source, machine=machine, install_root=root, command=tuple(command), port=port)


def _read_trusted(path: Path, owners: Sequence[int]) -> Optional[str]:
    """*path* when it is a plain file of one of *owners* that nobody else can change."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in owners or info.st_mode & 0o022:
            return None
        raw = stream.read(_DECLARATION_LIMIT + 1)
    if len(raw) > _DECLARATION_LIMIT:
        return None
    return raw.decode("utf-8", "replace")


def _registry_declaration() -> Optional[str]:
    import winreg

    try:
        access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, MACHINE_DECLARATION_KEY, 0, access) as key:
            value, kind = winreg.QueryValueEx(key, MACHINE_DECLARATION_VALUE)
    except OSError:
        return None
    return value if kind == winreg.REG_SZ and isinstance(value, str) else None


def managed_installs() -> list[ManagedInstall]:
    """The managed installs declared here: this runtime root's own, then the machine's.

    The runtime root's is believed from this account or root only: root running
    ``flocks`` with a service account's root must not run what that account
    wrote there.
    """
    found: list[Optional[ManagedInstall]] = []
    if sys.platform == "win32":
        text, source = _registry_declaration(), "HKLM\\" + MACHINE_DECLARATION_KEY
    else:
        path = _runtime_root() / ROOT_DECLARATION
        own = _read_trusted(path, (0, os.geteuid()))
        found.append(_parse_declaration(own, str(path), machine=False) if own else None)
        text, source = _read_trusted(MACHINE_DECLARATION, (0,)), str(MACHINE_DECLARATION)
    found.append(_parse_declaration(text, source, machine=True) if text else None)
    return [install for install in found if install is not None]


def managed_install_on_port(port: Optional[int]) -> Optional[ManagedInstall]:
    """The managed install whose service *port* belongs to, running or not."""
    return next((install for install in managed_installs() if port is not None and install.port == port), None)


def supervised_process(command_line: str, environment: Optional[dict[str, str]] = None) -> bool:
    """Whether *command_line* is the service of an installation some manager runs.

    Such a manager starts the runtime with an isolated interpreter (``python
    -I ... -m flocks.cli.main serve``), which ``flocks start`` never does, and
    says so in its environment where that can be read; or the program is the
    declared install's own.
    """
    lowered = command_line.lower()
    tokens = command_line.split()
    module = tokens.index("-m") if "-m" in tokens else 0
    if "-I" in tokens[:module] and tokens[module + 1 : module + 2] == ["flocks.cli.main"]:
        return True
    if environment and environment.get("FLOCKS_DEPLOY_MODE", "").strip().lower() == "managed":
        return True
    roots = [install.install_root.rstrip("/\\").lower() for install in managed_installs()]
    return any(root and (f"{root}/" in lowered or f"{root}\\" in lowered) for root in roots)
