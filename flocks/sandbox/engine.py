"""
Where the sandbox's Docker comes from, and whether it can be used.

- which ``docker`` program to run: the machine's own, else the one an offline
  package carries;
- the images an offline package carries, loaded when the sandbox image is not
  on the machine (an offline machine cannot pull it);
- a status probe for the settings page and for turning sandbox mode on.

An offline package (``packaging/linux/sandbox/build-sandbox-bundle.sh``) puts a
``sandbox/`` directory next to the source tree: ``manifest.json``, the Docker
static binaries under ``docker/`` and the image archives under ``images/``.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import re
import shlex
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from flocks.utils.log import Log

log = Log.create(service="sandbox.engine")

BUNDLE_KIND = "flocks-sandbox-bundle"
BUNDLE_MANIFEST = "manifest.json"
BUNDLE_INSTALLER = "install-docker.sh"

# Where a Docker CLI usually is when the service's PATH does not have it (a
# systemd unit, a supervisor started from a bare environment).
_STANDARD_DOCKER_PATHS = ("/usr/local/bin/docker", "/usr/bin/docker", "/opt/flocks-docker/bin/docker")
# What a machine with a Docker daemon of its own has, running or not.
_DAEMON_PROGRAMS = (
    "/usr/bin/dockerd",
    "/usr/sbin/dockerd",
    "/usr/local/bin/dockerd",
    "/usr/libexec/docker/dockerd",
    "/opt/flocks-docker/bin/dockerd",
)
_DAEMON_UNITS = (
    "/etc/systemd/system/docker.service",
    "/usr/lib/systemd/system/docker.service",
    "/lib/systemd/system/docker.service",
)

ENGINE_READY = "ready"
ENGINE_NOT_INSTALLED = "not_installed"
ENGINE_NOT_RUNNING = "not_running"
ENGINE_PERMISSION_DENIED = "permission_denied"
ENGINE_NOT_RESPONDING = "not_responding"
ENGINE_ERROR = "error"

IMAGE_READY = "ready"
IMAGE_BUNDLED = "bundled"
IMAGE_MISSING = "missing"
IMAGE_UNKNOWN = "unknown"


# ==================== the offline package's bundle ====================


def _read_bundle_manifest(directory: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads((directory / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != BUNDLE_KIND:
        return None
    return data


def sandbox_bundle_dir() -> Optional[Path]:
    """The offline package's ``sandbox/`` directory, or None when there is none.

    ``FLOCKS_SANDBOX_BUNDLE_DIR`` names it; otherwise it is looked for next to
    the source tree, where the offline packages put it (``/opt/flocks/sandbox``
    beside ``/opt/flocks/flocks``, ``runtime/sandbox`` beside ``runtime/flocks``).
    Only a directory whose manifest says it is one counts.
    """
    candidates: List[Path] = []
    configured = (os.getenv("FLOCKS_SANDBOX_BUNDLE_DIR") or "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.append(Path(__file__).resolve().parents[2].parent / "sandbox")
    for candidate in candidates:
        if _read_bundle_manifest(candidate) is not None:
            return candidate
    return None


def normalize_image_ref(ref: str) -> str:
    """``python:slim`` as Docker itself reads it: ``docker.io/library/python:slim``."""
    ref = (ref or "").strip()
    if not ref:
        return ""
    name, _, digest = ref.partition("@")
    first, slash, rest = name.partition("/")
    # A first component is a registry host only when it looks like one.
    if slash and ("." in first or ":" in first or first == "localhost"):
        registry, path = first, rest
    else:
        registry, path = "docker.io", name
    if registry == "index.docker.io":
        registry = "docker.io"
    if registry == "docker.io" and "/" not in path:
        path = f"library/{path}"
    if not digest and ":" not in path.rsplit("/", 1)[-1]:
        path = f"{path}:latest"
    full = f"{registry}/{path}"
    return f"{full}@{digest}" if digest else full


def bundled_image_archive(image: str) -> Optional[Path]:
    """The archive of *image* in the offline package, or None when it carries none."""
    directory = sandbox_bundle_dir()
    if directory is None:
        return None
    manifest = _read_bundle_manifest(directory) or {}
    wanted = normalize_image_ref(image)
    root = directory.resolve()
    for entry in manifest.get("images") or []:
        if not isinstance(entry, dict) or normalize_image_ref(str(entry.get("ref") or "")) != wanted:
            continue
        relative = str(entry.get("archive") or "")
        if not relative:
            continue
        archive = (directory / relative).resolve()
        # The manifest is the package's own, but a path leaving the bundle is
        # never what it meant.
        if root not in archive.parents or not archive.is_file():
            continue
        return archive
    return None


def _roots_own(node: Path) -> bool:
    """Whether *node* itself belongs to root and nobody else may write it (a sticky directory aside,
    where others cannot replace what is not theirs)."""
    info = node.lstat()
    if info.st_uid != 0 or stat.S_ISLNK(info.st_mode):
        return False
    return not (info.st_mode & 0o022) or bool(stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX)


def _root_controlled(path: Path) -> bool:
    """Whether only root can change *path* or put something else in its place: it and every
    directory above it are root's own."""
    if not hasattr(os, "getuid"):
        return False
    try:
        current = path.resolve()
        return all(_roots_own(node) for node in (current, *current.parents))
    except OSError:
        return False


def bundle_root_controlled(directory: Path) -> bool:
    """Whether the bundle is root's alone: the directory, what is above it and everything in it."""
    try:
        # The directories above are looked at once; inside, each entry on its own.
        return _root_controlled(directory) and all(_roots_own(node) for node in directory.resolve().rglob("*"))
    except OSError:
        return False


def bundle_installer() -> Optional[Path]:
    """The packaged ``install-docker.sh``, when it is one for root to run.

    Only when the bundle carries a Docker and is root's alone (an install made
    by root). In an install an ordinary account owns, that account -- and
    whatever runs as it, the agents' commands included -- can rewrite the
    script: having root run it would hand them root.
    """
    directory = sandbox_bundle_dir()
    if directory is None:
        return None
    try:
        # The directory as it resolves now. What is checked below and what is
        # run or named afterwards are then one place: a path given relative,
        # or through a link someone else can point elsewhere, would be
        # resolved again by the administrator's shell -- from its directory,
        # to where the link leads by then.
        directory = directory.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    installer = directory / BUNDLE_INSTALLER
    if not installer.is_file() or not (directory / "docker" / "dockerd").is_file():
        return None
    if not bundle_root_controlled(directory):
        return None
    return installer


def bundle_install_command() -> Optional[str]:
    """The command an administrator installs the packaged Docker with, as root.

    None where ``bundle_installer`` gives none: there the administrator
    installs from the package itself, and no command is given here.
    """
    installer = bundle_installer()
    if installer is None:
        return None
    command = f"sudo sh {shlex.quote(str(installer))}"
    account = _service_account()
    # Root needs no group; any other account running the service has to be let
    # onto Docker's socket.
    if account and account != "root":
        command += f" --user {shlex.quote(account)}"
    return command


def _service_account() -> Optional[str]:
    try:
        return getpass.getuser()
    except Exception:
        return None


# ==================== the docker program ====================


def resolve_docker_binary() -> str:
    """The ``docker`` program the sandbox runs.

    ``FLOCKS_SANDBOX_DOCKER_BIN``; ``docker`` when PATH has one; else where a
    Docker usually is, else the one in the offline package. ``docker`` too
    when none is found, so the failure reads as "docker not found" where it
    is run.
    """
    configured = (os.getenv("FLOCKS_SANDBOX_DOCKER_BIN") or "").strip()
    if configured:
        return configured
    if shutil.which("docker"):
        # On PATH: left to the lookup at run time, as it always was.
        return "docker"
    for candidate in _STANDARD_DOCKER_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    directory = sandbox_bundle_dir()
    if directory is not None:
        bundled = directory / "docker" / "docker"
        if bundled.is_file() and os.access(bundled, os.X_OK):
            return str(bundled)
    return "docker"


def docker_binary_available() -> bool:
    binary = resolve_docker_binary()
    if os.sep in binary:
        return os.path.isfile(binary) and os.access(binary, os.X_OK)
    return shutil.which(binary) is not None


def _is_bundled_docker(binary: Optional[str]) -> bool:
    """Whether *binary* is the docker program of the offline package."""
    directory = sandbox_bundle_dir()
    if directory is None or not binary or os.sep not in binary:
        return False
    try:
        return Path(binary).resolve() == (directory / "docker" / "docker").resolve()
    except OSError:
        return False


def docker_daemon_installed() -> bool:
    """Whether this machine has a Docker daemon of its own, running or not."""
    if shutil.which("dockerd"):
        return True
    return any(os.path.exists(path) for path in _DAEMON_PROGRAMS + _DAEMON_UNITS)


# ==================== status ====================


@dataclass
class SandboxEngineStatus:
    """What the settings page shows about Docker, and what enabling checks."""

    state: str
    version: Optional[str] = None
    detail: Optional[str] = None
    binary: Optional[str] = None
    image: str = ""
    image_state: str = IMAGE_UNKNOWN
    bundle_available: bool = False
    bundle_docker_version: Optional[str] = None
    install_command: Optional[str] = None
    account: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.state == ENGINE_READY


_PERMISSION_MARKERS = ("permission denied",)
_NOT_RUNNING_MARKERS = (
    "cannot connect to the docker daemon",
    "is the docker daemon running",
    "failed to connect to the docker api",
    "error during connect",
    "no such file or directory",
    "connection refused",
)


def classify_docker_failure(stderr: str) -> str:
    lowered = (stderr or "").lower()
    if any(marker in lowered for marker in _PERMISSION_MARKERS):
        return ENGINE_PERMISSION_DENIED
    if any(marker in lowered for marker in _NOT_RUNNING_MARKERS):
        return ENGINE_NOT_RUNNING
    return ENGINE_ERROR


# The line the docker program adds under an error: "Run 'docker run --help' for more information".
_DOCKER_HELP_HINT = re.compile(r"^(run|see) 'docker\b.*--help'", re.IGNORECASE)


def docker_reason(text: str, limit: int = 300) -> Optional[str]:
    """The line of Docker's output that says what went wrong.

    Its last line, passing over the pointer to ``--help`` the docker program
    puts after a daemon's error: that one says nothing of the cause.
    """
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    informative = [line for line in lines if not _DOCKER_HELP_HINT.match(line)] or lines
    if not informative:
        return None
    return informative[-1][:limit]


_short = docker_reason


async def probe_sandbox_engine(image: str, timeout_s: float = 10.0) -> SandboxEngineStatus:
    """Whether Docker answers for this account, and whether *image* is there.

    Runs ``docker version`` and ``docker image inspect``; changes nothing.
    """
    from .docker import exec_docker

    directory = sandbox_bundle_dir()
    manifest = _read_bundle_manifest(directory) if directory is not None else None
    docker_info = (manifest or {}).get("docker") if isinstance((manifest or {}).get("docker"), dict) else {}
    status = SandboxEngineStatus(
        state=ENGINE_ERROR,
        image=image,
        bundle_available=manifest is not None,
        bundle_docker_version=str(docker_info.get("version")) if docker_info.get("version") else None,
        install_command=bundle_install_command(),
        account=_service_account(),
    )

    if not docker_binary_available():
        status.state = ENGINE_NOT_INSTALLED
        return status
    status.binary = resolve_docker_binary()

    try:
        stdout, stderr, code = await exec_docker(
            ["version", "--format", "{{.Server.Version}}"],
            allow_failure=True,
            timeout_s=timeout_s,
        )
    except FileNotFoundError:
        status.state = ENGINE_NOT_INSTALLED
        status.binary = None
        return status
    except OSError as exc:
        status.state = ENGINE_ERROR
        status.detail = _short(str(exc))
        return status
    if code == 124:
        status.state = ENGINE_NOT_RESPONDING
        status.detail = _short(stderr)
        return status
    if code != 0:
        status.state = classify_docker_failure(stderr)
        status.detail = _short(stderr)
        # The package's own docker program on a machine that never had Docker
        # says "cannot connect" too: there is nothing to start, Docker is to be
        # installed. (With DOCKER_HOST set the daemon is somewhere else.)
        if (
            status.state == ENGINE_NOT_RUNNING
            and _is_bundled_docker(status.binary)
            and not (os.getenv("DOCKER_HOST") or "").strip()
            and not docker_daemon_installed()
        ):
            status.state = ENGINE_NOT_INSTALLED
            status.detail = None
        return status
    status.state = ENGINE_READY
    status.version = stdout.strip() or None

    try:
        _, stderr, code = await exec_docker(
            ["image", "inspect", "--format", "{{.Id}}", image],
            allow_failure=True,
            timeout_s=timeout_s,
        )
    except (OSError, asyncio.TimeoutError):
        return status
    if code == 0:
        status.image_state = IMAGE_READY
    elif "no such image" in (stderr or "").lower():
        status.image_state = IMAGE_BUNDLED if bundled_image_archive(image) is not None else IMAGE_MISSING
    return status


_rootless_cache: Dict[str, bool] = {}


async def docker_is_rootless(timeout_s: float = 10.0) -> bool:
    """Whether the daemon the sandbox talks to is a rootless one.

    Asked once per daemon address; a daemon that does not answer counts as not
    rootless and is asked again next time.
    """
    from .docker import exec_docker

    key = f"{resolve_docker_binary()}|{os.getenv('DOCKER_HOST') or ''}|{os.getenv('DOCKER_CONTEXT') or ''}"
    if key in _rootless_cache:
        return _rootless_cache[key]
    try:
        stdout, _, code = await exec_docker(
            ["info", "--format", "{{json .SecurityOptions}}"],
            allow_failure=True,
            timeout_s=timeout_s,
        )
    except OSError:
        return False
    if code != 0:
        return False
    rootless = "rootless" in stdout.lower()
    _rootless_cache[key] = rootless
    return rootless


async def smoke_test_sandbox(docker_cfg: Any, timeout_s: float = 60.0) -> Optional[str]:
    """Run one throwaway container with the options the sandbox's own will get.

    *docker_cfg* is the ``SandboxDockerConfig`` in effect: its image, network,
    user, mounts and limits, through the same argument builder as the real
    container (its setup command is not run). Returns None when it ran, else
    Docker's own words on why it did not. This is what tells a Docker that
    answers from one that can run this sandbox here: a network of the
    configuration that does not exist on this machine, a broken storage
    driver, a kernel without what the options need.
    """
    from .docker import SANDBOX_UMASK_PREFIX, build_sandbox_create_args, exec_docker, sandbox_container_user

    name = f"{docker_cfg.container_prefix}smoke-{os.urandom(4).hex()}"[:63]
    user = await sandbox_container_user(docker_cfg)
    args = build_sandbox_create_args(name=name, cfg=docker_cfg, scope_key="smoke", user=user)
    # The same container, run once and removed, instead of created and kept.
    args[0] = "run"
    args[1:1] = ["--rm", "--pull", "never"]
    args.extend(["--workdir", docker_cfg.workdir, docker_cfg.image, "sh", "-lc", f"{SANDBOX_UMASK_PREFIX}true"])
    try:
        _, stderr, code = await exec_docker(args, allow_failure=True, timeout_s=timeout_s)
    except OSError as exc:
        return _short(str(exc)) or type(exc).__name__
    if code == 0:
        return None
    return _short(stderr) or f"docker run exited with {code}"


__all__ = [
    "BUNDLE_KIND",
    "ENGINE_ERROR",
    "ENGINE_NOT_INSTALLED",
    "ENGINE_NOT_RESPONDING",
    "ENGINE_NOT_RUNNING",
    "ENGINE_PERMISSION_DENIED",
    "ENGINE_READY",
    "IMAGE_BUNDLED",
    "IMAGE_MISSING",
    "IMAGE_READY",
    "IMAGE_UNKNOWN",
    "SandboxEngineStatus",
    "bundle_install_command",
    "bundled_image_archive",
    "bundle_root_controlled",
    "classify_docker_failure",
    "docker_binary_available",
    "docker_reason",
    "docker_daemon_installed",
    "docker_is_rootless",
    "normalize_image_ref",
    "probe_sandbox_engine",
    "resolve_docker_binary",
    "sandbox_bundle_dir",
    "smoke_test_sandbox",
]
