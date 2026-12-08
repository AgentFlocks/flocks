"""The sandbox's Docker: which program, the offline package's images, the status probe."""

import asyncio
import json
import os
import stat
import time
from pathlib import Path

import pytest

from flocks.sandbox import docker as sandbox_docker
from flocks.sandbox import engine


def _make_bundle(root: Path, *, images=None, with_engine: bool = True, kind: str = engine.BUNDLE_KIND) -> Path:
    bundle = root / "sandbox"
    (bundle / "images").mkdir(parents=True)
    if with_engine:
        (bundle / "docker").mkdir()
        for name in ("docker", "dockerd"):
            program = bundle / "docker" / name
            program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            program.chmod(program.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        (bundle / engine.BUNDLE_INSTALLER).write_text("#!/bin/sh\n", encoding="utf-8")
    entries = []
    for ref, archive in (images or {}).items():
        target = bundle / archive
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"archive")
        entries.append({"ref": ref, "archive": archive})
    (bundle / engine.BUNDLE_MANIFEST).write_text(
        json.dumps({"kind": kind, "schema": 1, "docker": {"version": "29.10.1"}, "images": entries}),
        encoding="utf-8",
    )
    return bundle


@pytest.fixture(autouse=True)
def _fresh_rootless_answers():
    engine._rootless_cache.clear()
    yield
    engine._rootless_cache.clear()


@pytest.fixture
def no_system_docker(monkeypatch, tmp_path):
    """A machine with no Docker of its own: empty PATH, none of the usual places, no daemon."""
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(engine, "_STANDARD_DOCKER_PATHS", ())
    monkeypatch.setattr(engine, "_DAEMON_PROGRAMS", ())
    monkeypatch.setattr(engine, "_DAEMON_UNITS", ())
    monkeypatch.delenv("FLOCKS_SANDBOX_DOCKER_BIN", raising=False)
    monkeypatch.delenv("FLOCKS_SANDBOX_BUNDLE_DIR", raising=False)
    monkeypatch.delenv("DOCKER_HOST", raising=False)


@pytest.fixture
def roots_own_bundle(monkeypatch):
    """The bundle as root's install leaves it (these tests' directories belong to the test's account)."""
    monkeypatch.setattr(engine, "bundle_root_controlled", lambda directory: True)


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("python:slim", "docker.io/library/python:slim"),
        ("library/python:slim", "docker.io/library/python:slim"),
        ("docker.io/python:slim", "docker.io/library/python:slim"),
        ("index.docker.io/library/python:slim", "docker.io/library/python:slim"),
        ("python", "docker.io/library/python:latest"),
        ("acme/tool:1", "docker.io/acme/tool:1"),
        ("registry.local:5000/team/img:2", "registry.local:5000/team/img:2"),
        ("localhost/img", "localhost/img:latest"),
        ("python@sha256:abc", "docker.io/library/python@sha256:abc"),
        ("", ""),
    ],
)
def test_normalize_image_ref_reads_names_as_docker_does(ref, expected):
    assert engine.normalize_image_ref(ref) == expected


def test_bundle_is_found_only_when_its_manifest_says_so(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path / "real")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    assert engine.sandbox_bundle_dir() == bundle

    other = _make_bundle(tmp_path / "other", kind="something-else")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(other))
    assert engine.sandbox_bundle_dir() is None

    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(tmp_path / "missing"))
    assert engine.sandbox_bundle_dir() is None


def test_bundle_is_found_next_to_the_source_tree(tmp_path, monkeypatch):
    """An offline package puts sandbox/ beside the source tree (/opt/flocks/sandbox)."""
    monkeypatch.delenv("FLOCKS_SANDBOX_BUNDLE_DIR", raising=False)
    install = tmp_path / "opt-flocks"
    module = install / "flocks" / "flocks" / "sandbox" / "engine.py"
    module.parent.mkdir(parents=True)
    module.write_text("", encoding="utf-8")
    bundle = _make_bundle(install)
    monkeypatch.setattr(engine, "__file__", str(module))
    assert engine.sandbox_bundle_dir() == bundle


def test_bundled_image_archive_matches_the_image_by_name(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))

    expected = (bundle / "images" / "python-slim.tar.gz").resolve()
    assert engine.bundled_image_archive("python:slim") == expected
    assert engine.bundled_image_archive("docker.io/library/python:slim") == expected
    assert engine.bundled_image_archive("python:3.12") is None
    assert engine.bundled_image_archive("ubuntu:24.04") is None


def test_bundled_image_archive_never_leaves_the_bundle(tmp_path, monkeypatch):
    outside = tmp_path / "outside.tar"
    outside.write_bytes(b"x")
    bundle = _make_bundle(tmp_path / "pkg")
    (bundle / engine.BUNDLE_MANIFEST).write_text(
        json.dumps({
            "kind": engine.BUNDLE_KIND,
            "images": [
                {"ref": "python:slim", "archive": "../../outside.tar"},
                {"ref": "ubuntu:24.04", "archive": "images/not-there.tar"},
            ],
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    assert engine.bundled_image_archive("python:slim") is None
    assert engine.bundled_image_archive("ubuntu:24.04") is None


def test_docker_binary_prefers_the_machines_own(tmp_path, monkeypatch, no_system_docker):
    bundle = _make_bundle(tmp_path / "pkg")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))

    # Nothing on the machine: the one the offline package carries.
    assert engine.resolve_docker_binary() == str(bundle / "docker" / "docker")
    assert engine.docker_binary_available() is True

    # One of the usual places, when the service's PATH does not have it.
    usual = tmp_path / "usr-local-bin" / "docker"
    usual.parent.mkdir()
    usual.write_text("#!/bin/sh\n", encoding="utf-8")
    usual.chmod(0o755)
    monkeypatch.setattr(engine, "_STANDARD_DOCKER_PATHS", (str(usual),))
    assert engine.resolve_docker_binary() == str(usual)

    # On PATH: the bare name, looked up when it is run, as before there was any of this.
    on_path = tmp_path / "bin"
    on_path.mkdir()
    (on_path / "docker").write_text("#!/bin/sh\n", encoding="utf-8")
    (on_path / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(on_path))
    assert engine.resolve_docker_binary() == "docker"
    assert engine.docker_binary_available() is True

    # Named outright.
    monkeypatch.setenv("FLOCKS_SANDBOX_DOCKER_BIN", "/somewhere/docker")
    assert engine.resolve_docker_binary() == "/somewhere/docker"
    assert engine.docker_binary_available() is False


def test_docker_binary_missing_everywhere(no_system_docker):
    assert engine.resolve_docker_binary() == "docker"
    assert engine.docker_binary_available() is False


@pytest.mark.parametrize(
    ("stderr", "state"),
    [
        (
            "permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock",
            engine.ENGINE_PERMISSION_DENIED,
        ),
        (
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
            engine.ENGINE_NOT_RUNNING,
        ),
        (
            "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct "
            "and if the daemon is running: dial unix /var/run/docker.sock: connect: no such file or directory",
            engine.ENGINE_NOT_RUNNING,
        ),
        ("something else went wrong", engine.ENGINE_ERROR),
    ],
)
def test_classify_docker_failure(stderr, state):
    assert engine.classify_docker_failure(stderr) == state


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (
            "docker: Error response from daemon: network corp-net not found\nRun 'docker run --help' for more information\n",
            "docker: Error response from daemon: network corp-net not found",
        ),
        ("Unable to find image 'x:y' locally\ndocker: Error response from daemon: pull access denied\nSee 'docker run --help'.\n",
         "docker: Error response from daemon: pull access denied"),
        ("first\n\nlast line\n", "last line"),
        # Nothing but the pointer: better that than nothing.
        ("Run 'docker run --help' for more information", "Run 'docker run --help' for more information"),
        ("", None),
    ],
)
def test_docker_reason_is_the_line_that_says_what_went_wrong(output, reason):
    assert engine.docker_reason(output) == reason


def _fake_docker(monkeypatch, responses):
    """Answer exec_docker by subcommand; records the calls."""
    calls = []

    async def fake_exec_docker(args, allow_failure=False, timeout_s=None):
        calls.append(list(args))
        key = " ".join(args[:2]) if args[0] == "image" else args[0]
        response = responses[key]
        if callable(response):
            response = response(args)
        if isinstance(response, BaseException):
            raise response
        stdout, stderr, code = response
        if code != 0 and not allow_failure:
            raise RuntimeError(stderr or f"docker {key} failed")
        return stdout, stderr, code

    monkeypatch.setattr(sandbox_docker, "exec_docker", fake_exec_docker)
    return calls


_NO_SOCKET = (
    "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct "
    "and if the daemon is running: dial unix /var/run/docker.sock: connect: no such file or directory"
)


async def test_a_machine_that_never_had_docker_is_told_to_install_the_packaged_one(
    tmp_path, monkeypatch, no_system_docker, roots_own_bundle
):
    """The package as it is installed: its own docker program is there and answers "cannot connect",
    which is not a Docker to start. The page has to give the install command, not `systemctl start docker`."""
    bundle = _make_bundle(tmp_path / "pkg", images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    monkeypatch.setattr(engine, "_service_account", lambda: "flocks")
    calls = _fake_docker(monkeypatch, {"version": ("", _NO_SOCKET, 1)})

    status = await engine.probe_sandbox_engine("python:slim")

    assert calls == [["version", "--format", "{{.Server.Version}}"]]
    assert status.binary == str(bundle / "docker" / "docker")
    assert status.state == engine.ENGINE_NOT_INSTALLED
    assert status.detail is None
    assert status.ready is False
    assert status.bundle_available is True
    assert status.bundle_docker_version == "29.10.1"
    assert status.install_command == f"sudo sh {bundle / engine.BUNDLE_INSTALLER} --user flocks"


@pytest.mark.parametrize("has", ["a daemon program", "a docker unit", "DOCKER_HOST"])
async def test_a_docker_that_is_there_and_does_not_answer_is_to_be_started(tmp_path, monkeypatch, no_system_docker, has):
    bundle = _make_bundle(tmp_path / "pkg")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    present = tmp_path / "present"
    present.write_text("", encoding="utf-8")
    if has == "a daemon program":
        monkeypatch.setattr(engine, "_DAEMON_PROGRAMS", (str(present),))
    elif has == "a docker unit":
        monkeypatch.setattr(engine, "_DAEMON_UNITS", (str(present),))
    else:
        monkeypatch.setenv("DOCKER_HOST", "tcp://docker.internal:2375")
    _fake_docker(monkeypatch, {"version": ("", _NO_SOCKET, 1)})

    status = await engine.probe_sandbox_engine("python:slim")

    assert status.state == engine.ENGINE_NOT_RUNNING
    assert "no such file or directory" in status.detail


async def test_no_docker_program_at_all_is_not_installed(tmp_path, monkeypatch, no_system_docker, roots_own_bundle):
    bundle = _make_bundle(tmp_path / "pkg", images={"python:slim": "images/python-slim.tar.gz"})
    (bundle / "docker" / "docker").unlink()
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))

    status = await engine.probe_sandbox_engine("python:slim")

    assert status.state == engine.ENGINE_NOT_INSTALLED
    assert status.install_command is not None


async def test_install_command_needs_no_group_for_root(tmp_path, monkeypatch, roots_own_bundle):
    bundle = _make_bundle(tmp_path / "pkg")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    monkeypatch.setattr(engine, "_service_account", lambda: "root")
    assert engine.bundle_install_command() == f"sudo sh {bundle.resolve() / engine.BUNDLE_INSTALLER}"

    # A bundle without the engine (images only) has nothing to install.
    images_only = _make_bundle(tmp_path / "images-only", with_engine=False)
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(images_only))
    assert engine.bundle_install_command() is None


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="needs an ordinary account")
def test_no_command_for_root_to_run_from_a_bundle_the_service_account_can_rewrite(tmp_path, monkeypatch):
    """An install an ordinary account owns: that account (and the agents' commands running as it) could
    rewrite install-docker.sh, so the page must not tell an administrator to run it with sudo."""
    bundle = _make_bundle(tmp_path / "pkg")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    monkeypatch.setattr(engine, "_service_account", lambda: "flocks")

    assert engine.bundle_root_controlled(bundle) is False
    assert engine.bundle_install_command() is None
    # What root owns all the way up is root's alone.
    assert engine._root_controlled(Path("/")) is True


def test_a_path_with_spaces_is_quoted_in_the_command(tmp_path, monkeypatch, roots_own_bundle):
    bundle = _make_bundle(tmp_path / "my install")
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    monkeypatch.setattr(engine, "_service_account", lambda: "flocks")
    assert engine.bundle_install_command() == f"sudo sh '{bundle.resolve() / engine.BUNDLE_INSTALLER}' --user flocks"


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
def test_the_command_names_the_directory_that_was_checked(tmp_path, monkeypatch):
    """FLOCKS_SANDBOX_BUNDLE_DIR given relative, or through a link the service account can point
    elsewhere: the administrator's shell would resolve it again, from its own directory or to where
    the link leads by then. The command carries the directory as resolved -- the one checked."""
    real = _make_bundle(tmp_path / "pkg").resolve()
    checked = []
    monkeypatch.setattr(engine, "bundle_root_controlled", lambda directory: checked.append(directory) or True)
    monkeypatch.setattr(engine, "_service_account", lambda: "flocks")
    expected = f"sudo sh {real / engine.BUNDLE_INSTALLER} --user flocks"

    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(alias))
    assert engine.bundle_install_command() == expected

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", "pkg/sandbox")
    assert engine.bundle_install_command() == expected
    assert checked == [real, real]


@pytest.mark.parametrize(
    ("version_response", "state"),
    [
        (("", "permission denied while trying to connect to the Docker daemon socket", 1), engine.ENGINE_PERMISSION_DENIED),
        (("", "Cannot connect to the Docker daemon. Is the docker daemon running?", 1), engine.ENGINE_NOT_RUNNING),
        (("", "docker version timed out after 10.0s", 124), engine.ENGINE_NOT_RESPONDING),
        (FileNotFoundError("docker"), engine.ENGINE_NOT_INSTALLED),
    ],
)
async def test_probe_tells_why_docker_does_not_answer(monkeypatch, version_response, state):
    monkeypatch.setattr(engine, "docker_binary_available", lambda: True)
    calls = _fake_docker(monkeypatch, {"version": version_response})

    status = await engine.probe_sandbox_engine("python:slim")

    assert status.state == state
    assert status.image_state == engine.IMAGE_UNKNOWN
    # The image is not asked about when Docker itself does not answer.
    assert [call[0] for call in calls] == ["version"]


async def test_probe_tells_whether_the_image_is_there_packaged_or_missing(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    monkeypatch.setattr(engine, "docker_binary_available", lambda: True)

    _fake_docker(monkeypatch, {"version": ("29.10.1\n", "", 0), "image inspect": ("sha256:abc\n", "", 0)})
    status = await engine.probe_sandbox_engine("python:slim")
    assert (status.state, status.version, status.image_state) == (engine.ENGINE_READY, "29.10.1", engine.IMAGE_READY)
    assert status.ready is True

    missing = ("", "Error response from daemon: No such image: python:slim", 1)
    _fake_docker(monkeypatch, {"version": ("29.10.1\n", "", 0), "image inspect": missing})
    assert (await engine.probe_sandbox_engine("python:slim")).image_state == engine.IMAGE_BUNDLED
    assert (await engine.probe_sandbox_engine("ubuntu:24.04")).image_state == engine.IMAGE_MISSING


async def test_missing_image_is_loaded_from_the_offline_package_not_pulled(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    loaded = []

    def inspect(_args):
        return ("sha256:abc\n", "", 0) if loaded else ("", "Error response from daemon: No such image: python:slim", 1)

    def load(args):
        loaded.append(args)
        return ("Loaded image: python:slim\n", "", 0)

    calls = _fake_docker(monkeypatch, {"image inspect": inspect, "load": load})

    await sandbox_docker.ensure_docker_image("python:slim")

    archive = str((bundle / "images" / "python-slim.tar.gz").resolve())
    assert loaded == [["load", "-i", archive]]
    assert not any(call[0] == "pull" for call in calls)


async def test_the_time_allowed_covers_every_docker_call_of_the_preparation(tmp_path, monkeypatch):
    """Looking whether the image is there can hang as well as loading it (a daemon that answers
    `version` and not for its image store): each call gets what is left of the one budget."""
    bundle = _make_bundle(tmp_path, images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    limits, loaded = [], []

    async def fake_exec_docker(args, allow_failure=False, timeout_s=None):
        limits.append(("inspect" if args[0] == "image" else args[0], timeout_s))
        if args[0] == "load":
            loaded.append(args)
            return "Loaded image: python:slim\n", "", 0
        return ("sha256:abc\n", "", 0) if loaded else ("", "Error response from daemon: No such image: python:slim", 1)

    monkeypatch.setattr(sandbox_docker, "exec_docker", fake_exec_docker)

    await sandbox_docker.ensure_docker_image("python:slim", timeout_s=240)

    assert [name for name, _ in limits] == ["inspect", "load", "inspect"]
    assert all(limit is not None and 0 < limit <= 240 for _, limit in limits), limits


async def test_a_preparation_that_used_its_time_up_asks_docker_nothing_more(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    asked = []

    async def fake_exec_docker(args, allow_failure=False, timeout_s=None):
        asked.append(args[0])
        if args[0] == "load":
            # A load that came back only after the time allowed was over.
            await asyncio.sleep(0.4)
            return "Loaded image: python:slim\n", "", 0
        return "", "Error response from daemon: No such image: python:slim", 1

    monkeypatch.setattr(sandbox_docker, "exec_docker", fake_exec_docker)

    with pytest.raises(RuntimeError, match="timed out after 0.2s"):
        await sandbox_docker.ensure_docker_image("python:slim", timeout_s=0.2)
    assert asked == ["image", "load"]


@pytest.mark.skipif(os.name == "nt", reason="a shell script stands in for docker")
async def test_an_image_store_that_does_not_answer_ends_the_preparation_in_time(tmp_path, monkeypatch):
    """The real exec_docker against a docker that hangs on `image inspect`: the preparation gives
    up within its time and the hanging process is ended."""
    record = tmp_path / "pid"
    stand_in = tmp_path / "docker"
    stand_in.write_text(f"#!/bin/sh\necho $$ > {record}\nexec sleep 30\n", encoding="utf-8")
    stand_in.chmod(0o755)
    monkeypatch.setenv("FLOCKS_SANDBOX_DOCKER_BIN", str(stand_in))

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        await asyncio.wait_for(sandbox_docker.ensure_docker_image("python:slim", timeout_s=1), timeout=8)

    assert time.monotonic() - started < 5
    with pytest.raises(ProcessLookupError):
        os.kill(int(record.read_text()), 0)


async def test_packaged_archive_that_does_not_give_the_image_is_an_error(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, images={"python:slim": "images/python-slim.tar.gz"})
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", str(bundle))
    missing = ("", "Error response from daemon: No such image: python:slim", 1)
    calls = _fake_docker(monkeypatch, {"image inspect": missing, "load": ("Loaded image ID: sha256:zzz\n", "", 0)})

    with pytest.raises(RuntimeError, match="did not provide sandbox image python:slim"):
        await sandbox_docker.ensure_docker_image("python:slim")
    assert not any(call[0] == "pull" for call in calls)


async def test_default_image_is_still_pulled_when_nothing_is_packaged(monkeypatch):
    monkeypatch.setenv("FLOCKS_SANDBOX_BUNDLE_DIR", "/nonexistent")
    monkeypatch.setattr(engine, "__file__", "/nonexistent/flocks/flocks/sandbox/engine.py")
    missing = ("", "Error response from daemon: No such image: python:slim", 1)
    calls = _fake_docker(monkeypatch, {"image inspect": missing, "pull": ("", "", 0)})

    await sandbox_docker.ensure_docker_image("python:slim")
    assert ["pull", "python:slim"] in calls

    with pytest.raises(RuntimeError, match="Sandbox image not found"):
        await sandbox_docker.ensure_docker_image("acme/custom:1")


async def test_exec_docker_runs_the_resolved_program(tmp_path, monkeypatch):
    """The CLI the sandbox runs is the resolved one, not whatever "docker" is on PATH."""
    marker = tmp_path / "ran"
    program = tmp_path / "my-docker"
    program.write_text(f'#!/bin/sh\necho "$@" > "{marker}"\necho out\n', encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("FLOCKS_SANDBOX_DOCKER_BIN", str(program))

    stdout, _, code = await sandbox_docker.exec_docker(["version", "--format", "x"])

    assert (stdout.strip(), code) == ("out", 0)
    assert marker.read_text(encoding="utf-8").strip() == "version --format x"


async def test_smoke_test_runs_a_container_with_the_configuration_in_effect(monkeypatch):
    """A network of the configuration that this machine does not have must fail the trial, not the
    first command after sandbox mode was turned on."""
    from flocks.sandbox.types import SandboxDockerConfig

    cfg = SandboxDockerConfig(image="python:slim", network="corp-net", user="1000:1000", memory="1g", binds=["/data:/data:ro"])
    calls = _fake_docker(monkeypatch, {"run": ("", "", 0)})

    assert await engine.smoke_test_sandbox(cfg) is None

    args = calls[0]
    assert args[:4] == ["run", "--rm", "--pull", "never"]
    assert args[args.index("--name") + 1].startswith("flocks-sbx-smoke-")
    assert args[args.index("--network") + 1] == "corp-net"
    assert args[args.index("--user") + 1] == "1000:1000"
    assert args[args.index("--memory") + 1] == "1g"
    assert args[args.index("-v") + 1] == "/data:/data:ro"
    assert args[args.index("--cap-drop") + 1] == "ALL"
    for option in ("--read-only", "no-new-privileges"):
        assert option in args
    assert args[-4:] == ["python:slim", "sh", "-lc", "umask 0022; true"]

    missing_network = "docker: Error response from daemon: network corp-net not found"
    said = missing_network + "\nRun 'docker run --help' for more information\n"
    _fake_docker(monkeypatch, {"run": ("", said, 125)})
    assert await engine.smoke_test_sandbox(cfg) == missing_network

    _fake_docker(monkeypatch, {"run": FileNotFoundError("docker")})
    assert await engine.smoke_test_sandbox(cfg) == "docker"


async def test_smoke_test_of_the_default_configuration_asks_the_daemon_which_user(monkeypatch):
    from flocks.sandbox.types import SandboxDockerConfig

    calls = _fake_docker(monkeypatch, {"info": ('["name=seccomp,profile=builtin","name=rootless"]', "", 0), "run": ("", "", 0)})

    assert await engine.smoke_test_sandbox(SandboxDockerConfig()) is None

    assert [call[0] for call in calls] == ["info", "run"]
    # A rootless daemon: its container's root is the daemon's own account, no --user.
    assert "--user" not in calls[1]
    assert calls[1][calls[1].index("--network") + 1] == "none"


async def test_rootless_is_asked_once_per_daemon_and_again_after_no_answer(monkeypatch):
    calls = _fake_docker(monkeypatch, {"info": ("", "Cannot connect to the Docker daemon", 1)})
    assert await engine.docker_is_rootless() is False
    assert await engine.docker_is_rootless() is False
    assert len(calls) == 2  # no answer is not remembered

    calls = _fake_docker(monkeypatch, {"info": ('["name=seccomp,profile=builtin","name=cgroupns"]', "", 0)})
    assert await engine.docker_is_rootless() is False
    assert await engine.docker_is_rootless() is False
    assert len(calls) == 1

    monkeypatch.setenv("DOCKER_HOST", "unix:///run/user/1000/docker.sock")
    calls = _fake_docker(monkeypatch, {"info": ('["name=seccomp","name=rootless","name=cgroupns"]', "", 0)})
    assert await engine.docker_is_rootless() is True
    assert await engine.docker_is_rootless() is True
    assert len(calls) == 1


def test_the_sandbox_never_names_docker_literally():
    """Every place that starts the CLI goes through resolve_docker_binary."""
    root = Path(engine.__file__).resolve().parents[1]
    offenders = []
    for relative in ("sandbox/docker.py", "tool/code/bash.py", "workflow/repl_runtime.py", "workflow/requirements.py"):
        text = (root / relative).read_text(encoding="utf-8")
        assert "resolve_docker_binary()" in text, relative
        for number, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped in ('"docker",', "'docker',") or 'cmd = ["docker"' in stripped:
                offenders.append(f"{relative}:{number}")
    assert offenders == []
