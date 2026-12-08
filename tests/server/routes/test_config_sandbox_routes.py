"""GET / PATCH /api/config/sandbox: the settings page's sandbox switch."""

from __future__ import annotations

import os
import shutil
import socket
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import status
from httpx import AsyncClient

from flocks.auth.context import AuthUser
from flocks.sandbox import docker as sandbox_docker
from flocks.sandbox import engine
from flocks.sandbox import setup as sandbox_setup
from flocks.sandbox.engine import SandboxEngineStatus


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    """A flocks.json of this test's own, with a sandbox section as installs have it."""
    from flocks.config.config import Config
    from flocks.config.config_writer import ConfigWriter

    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(tmp_path / "config"))
    Config._global_config = None
    Config._cached_config = None
    ConfigWriter._write_raw({
        "theme": "dark",
        "sandbox": {
            "mode": "off",
            "workspace_access": "rw",
            "docker": {"image": "python:slim", "network": "bridge"},
        },
    })
    yield ConfigWriter
    Config._global_config = None
    Config._cached_config = None


@pytest.fixture
def docker_stub(monkeypatch, tmp_path):
    """Docker as the routes see it; each test says what it answers."""
    # No one-click helper on this machine unless a test puts one there.
    monkeypatch.setenv(sandbox_setup.SETUP_DIR_ENV, str(tmp_path / "sandbox-setup"))
    monkeypatch.setenv(sandbox_setup.SETUP_SOCKET_ENV, str(tmp_path / "no-helper.sock"))
    monkeypatch.setattr(sandbox_setup, "bundle_installer", lambda: None)
    sandbox_setup._pending.clear()
    sandbox_setup._direct.clear()
    state = {
        "probe": SandboxEngineStatus(
            state=engine.ENGINE_READY,
            version="29.10.1",
            image="python:slim",
            image_state=engine.IMAGE_READY,
            account="flocks",
        ),
        "ensure_error": None,
        "smoke": None,
        "calls": [],
    }

    async def fake_probe(image, timeout_s=10.0):
        state["calls"].append(("probe", image))
        probe = state["probe"]
        probe.image = image
        return probe

    async def fake_ensure(image, timeout_s=None):
        state["calls"].append(("ensure", image))
        if state["ensure_error"] is not None:
            raise state["ensure_error"]

    async def fake_smoke(docker_cfg, timeout_s=60.0):
        state["calls"].append(("smoke", docker_cfg))
        return state["smoke"]

    monkeypatch.setattr(engine, "probe_sandbox_engine", fake_probe)
    monkeypatch.setattr(engine, "smoke_test_sandbox", fake_smoke)
    monkeypatch.setattr(sandbox_docker, "ensure_docker_image", fake_ensure)
    return state


def _steps(state) -> list[str]:
    return [call[0] for call in state["calls"]]


async def test_get_reports_mode_and_docker_status(client: AsyncClient, config_file, docker_stub):
    docker_stub["probe"] = SandboxEngineStatus(
        state=engine.ENGINE_NOT_INSTALLED,
        image="python:slim",
        bundle_available=True,
        install_command="sudo sh /opt/flocks/sandbox/install-docker.sh --user flocks",
        account="flocks",
    )

    resp = await client.get("/api/config/sandbox")

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json() == {
        "enabled": False,
        "visible": True,
        "engine": {"state": "not_installed", "version": None, "detail": None},
        "image": "python:slim",
        "imageState": "unknown",
        "bundleAvailable": True,
        "installCommand": "sudo sh /opt/flocks/sandbox/install-docker.sh --user flocks",
        "startCommand": None,
        "account": "flocks",
        "setup": {"available": False, "state": "idle", "detail": None, "restartsService": False, "restarting": False},
    }
    # Looking changes nothing and prepares nothing.
    assert _steps(docker_stub) == ["probe"]
    assert config_file._read_raw()["sandbox"]["mode"] == "off"


@pytest.mark.parametrize(
    ("platform", "deployment", "visible"),
    [
        ("linux", "managed", True),
        ("win32", "managed", False),
        ("darwin", "managed", False),
        ("win32", "source", True),
        ("darwin", "source", True),
    ],
)
async def test_sandbox_preference_visibility_depends_on_the_managed_server_platform(
    client: AsyncClient, config_file, docker_stub, monkeypatch, platform, deployment, visible
):
    from flocks.server.routes import config as config_routes
    from flocks.updater import deploy

    monkeypatch.setattr(config_routes, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(deploy, "detect_deploy_mode", lambda: deployment)

    resp = await client.get("/api/config/sandbox")

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["visible"] is visible
    assert resp.json()["engine"]["state"] == engine.ENGINE_READY


@pytest.mark.parametrize("platform", ["win32", "darwin"])
async def test_a_managed_server_off_linux_keeps_showing_sandbox_mode_while_it_is_on(
    client: AsyncClient, config_file, docker_stub, monkeypatch, platform
):
    """Turned on there before (or carried over in flocks.json), it is still in effect: with Docker
    gone every bash/read/write is refused, and the switch is the one place it is seen and turned off."""
    from flocks.server.routes import config as config_routes
    from flocks.updater import deploy

    data = config_file._read_raw()
    data["sandbox"]["mode"] = "on"
    config_file._write_raw(data)
    monkeypatch.setattr(config_routes, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(deploy, "detect_deploy_mode", lambda: "managed")
    docker_stub["probe"] = SandboxEngineStatus(state=engine.ENGINE_NOT_RUNNING, image="python:slim")

    resp = await client.get("/api/config/sandbox")
    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert (resp.json()["enabled"], resp.json()["visible"]) == (True, True)

    resp = await client.patch("/api/config/sandbox", json={"enabled": False})
    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert (resp.json()["enabled"], resp.json()["visible"]) == (False, False)


async def test_enabling_checks_that_a_sandbox_runs_then_writes_only_the_mode(
    client: AsyncClient, config_file, docker_stub
):
    docker_stub["probe"].image_state = engine.IMAGE_BUNDLED

    resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["enabled"] is True
    assert resp.json()["engine"] == {"state": "ready", "version": "29.10.1", "detail": None}
    # Docker answers, the image is brought in, one container runs; then the write.
    assert _steps(docker_stub) == ["probe", "ensure", "smoke", "probe"]
    assert docker_stub["calls"][1] == ("ensure", "python:slim")
    # The trial container gets the configuration in effect, not defaults: a network of the
    # configuration that is missing on this machine has to fail here, not at the first command.
    trial = docker_stub["calls"][2][1]
    assert (trial.image, trial.network) == ("python:slim", "bridge")
    assert config_file._read_raw() == {
        "theme": "dark",
        "sandbox": {
            "mode": "on",
            "workspace_access": "rw",
            "docker": {"image": "python:slim", "network": "bridge"},
        },
    }

    resp = await client.get("/api/config/sandbox")
    assert resp.json()["enabled"] is True


@pytest.mark.parametrize(
    "state",
    [engine.ENGINE_NOT_INSTALLED, engine.ENGINE_NOT_RUNNING, engine.ENGINE_PERMISSION_DENIED, engine.ENGINE_ERROR],
)
async def test_enabling_is_refused_while_docker_does_not_answer(client: AsyncClient, config_file, docker_stub, state):
    docker_stub["probe"] = SandboxEngineStatus(state=state, image="python:slim")

    resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    assert resp.json()["message"]["code"] == "engine_unavailable"
    assert state in resp.json()["message"]["message"]
    assert _steps(docker_stub) == ["probe"]
    assert config_file._read_raw()["sandbox"]["mode"] == "off"


async def test_enabling_is_refused_when_the_image_cannot_be_had(client: AsyncClient, config_file, docker_stub):
    docker_stub["probe"].image_state = engine.IMAGE_MISSING
    docker_stub["ensure_error"] = RuntimeError(
        "Error response from daemon: Get \"https://registry-1.docker.io/v2/\": dial tcp: lookup registry-1.docker.io: no such host"
    )

    resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    detail = resp.json()["message"]
    assert detail["code"] == "image_unavailable"
    assert "python:slim" in detail["message"]
    # Docker's own line travels on its own, for the page to show as it is.
    assert detail["reason"].endswith("lookup registry-1.docker.io: no such host")
    assert _steps(docker_stub) == ["probe", "ensure"]
    assert config_file._read_raw()["sandbox"]["mode"] == "off"


async def test_enabling_is_refused_when_no_container_runs(client: AsyncClient, config_file, docker_stub):
    docker_stub["smoke"] = "docker: Error response from daemon: failed to create task for container"

    resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    detail = resp.json()["message"]
    assert detail["code"] == "smoke_failed"
    assert detail["reason"] == "docker: Error response from daemon: failed to create task for container"
    assert config_file._read_raw()["sandbox"]["mode"] == "off"


@pytest.mark.parametrize(
    ("platform", "state", "command"),
    [
        ("linux", engine.ENGINE_NOT_RUNNING, "sudo systemctl start docker"),
        # Docker Desktop: no one command starts it.
        ("darwin", engine.ENGINE_NOT_RUNNING, None),
        ("win32", engine.ENGINE_NOT_RUNNING, None),
        # Only a Docker that is there and does not answer is "started".
        ("linux", engine.ENGINE_NOT_INSTALLED, None),
        ("linux", engine.ENGINE_READY, None),
    ],
)
async def test_the_command_that_starts_docker_is_given_where_there_is_one(
    client: AsyncClient, config_file, docker_stub, monkeypatch, platform, state, command
):
    from flocks.server.routes import config as config_routes

    monkeypatch.setattr(config_routes.sys, "platform", platform)
    docker_stub["probe"] = SandboxEngineStatus(state=state, image="python:slim")

    resp = await client.get("/api/config/sandbox")

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["startCommand"] == command


async def test_disabling_never_waits_for_docker(client: AsyncClient, config_file, docker_stub):
    data = config_file._read_raw()
    data["sandbox"]["mode"] = "on"
    config_file._write_raw(data)
    docker_stub["probe"] = SandboxEngineStatus(state=engine.ENGINE_NOT_RUNNING, image="python:slim")

    resp = await client.patch("/api/config/sandbox", json={"enabled": False})

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["enabled"] is False
    assert resp.json()["engine"]["state"] == "not_running"
    assert "ensure" not in _steps(docker_stub) and "smoke" not in _steps(docker_stub)
    saved = config_file._read_raw()["sandbox"]
    assert saved == {"mode": "off", "workspace_access": "rw", "docker": {"image": "python:slim", "network": "bridge"}}


async def test_enabling_checks_the_configuration_as_the_files_have_it_now(
    client: AsyncClient, config_file, docker_stub, tmp_path
):
    """flocks.json edited by hand while the server runs: the write that turns sandbox mode on takes
    the file from disk and puts the edit into effect, so the trial has to be of that edit too."""
    import json

    resp = await client.get("/api/config/sandbox")        # the configuration is loaded, and kept
    assert resp.json()["image"] == "python:slim"
    flocks_json = tmp_path / "config" / "flocks.json"
    data = json.loads(flocks_json.read_text(encoding="utf-8"))
    data["sandbox"]["docker"].update({"network": "corp-net", "image": "registry.local/sbx:1"})
    flocks_json.write_text(json.dumps(data), encoding="utf-8")

    resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert ("ensure", "registry.local/sbx:1") in docker_stub["calls"]
    trial = next(call[1] for call in docker_stub["calls"] if call[0] == "smoke")
    assert (trial.image, trial.network) == ("registry.local/sbx:1", "corp-net")


@pytest.mark.parametrize(
    ("fixed", "asked"),
    [("off", True), ("on", False)],
    ids=["fixed-off-asked-on", "fixed-on-asked-off"],
)
async def test_a_mode_fixed_by_a_configuration_above_flocks_json_is_not_reported_as_changed(
    client: AsyncClient, config_file, docker_stub, tmp_path, fixed, asked
):
    """config.json beside flocks.json is merged after it: what it says of sandbox.mode stands."""
    import json

    from flocks.config.config import Config

    data = config_file._read_raw()
    data["sandbox"]["mode"] = fixed
    config_file._write_raw(data)
    flocks_json = tmp_path / "config" / "flocks.json"
    (tmp_path / "config" / "config.json").write_text(json.dumps({"sandbox": {"mode": fixed}}), encoding="utf-8")
    Config.clear_cache()
    before = flocks_json.read_bytes()
    # The file holds keys: only the service account reads it.
    flocks_json.chmod(0o600)

    resp = await client.patch("/api/config/sandbox", json={"enabled": asked})

    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    detail = resp.json()["message"]
    assert detail["code"] == "overridden"
    assert "config.json" in detail["message"]
    # flocks.json is byte for byte what it was, and the mode in effect is unchanged.
    assert flocks_json.read_bytes() == before
    if os.name != "nt":
        # Put back with the permissions it had, not as a new file every account can read.
        assert stat.S_IMODE(flocks_json.stat().st_mode) == 0o600
    assert [entry.name for entry in flocks_json.parent.iterdir() if entry.name.startswith(".")] == []
    resp = await client.get("/api/config/sandbox")
    assert resp.json()["enabled"] is (fixed == "on")


async def test_enabling_creates_the_section_when_the_config_has_none(client: AsyncClient, config_file, docker_stub):
    config_file._write_raw({"theme": "dark"})

    resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert config_file._read_raw() == {"theme": "dark", "sandbox": {"mode": "on"}}


async def test_historic_on_values_read_as_enabled(client: AsyncClient, config_file, docker_stub):
    data = config_file._read_raw()
    data["sandbox"]["mode"] = "non-main"
    config_file._write_raw(data)

    resp = await client.get("/api/config/sandbox")
    assert resp.json()["enabled"] is True


async def test_body_must_say_enabled(client: AsyncClient, config_file, docker_stub):
    resp = await client.patch("/api/config/sandbox", json={})
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert docker_stub["calls"] == []


@pytest.mark.parametrize("method", ["get", "patch", "setup"])
async def test_only_an_administrator_sees_or_changes_it(client: AsyncClient, config_file, docker_stub, monkeypatch, method):
    from flocks.server import auth as auth_module

    member = AuthUser(id="usr_member", username="member", role="member", status="active")
    monkeypatch.setattr(auth_module, "require_user", lambda _request: member)

    if method == "get":
        resp = await client.get("/api/config/sandbox")
    elif method == "setup":
        resp = await client.post("/api/config/sandbox/setup")
    else:
        resp = await client.patch("/api/config/sandbox", json={"enabled": True})

    assert resp.status_code == status.HTTP_403_FORBIDDEN, resp.text
    assert docker_stub["calls"] == []
    assert config_file._read_raw()["sandbox"]["mode"] == "off"


@pytest.fixture
def setup_helper(monkeypatch, tmp_path):
    """The root helper the offline installer leaves for the service account: its state directory and
    a socket that listens. Calling it says how many times the socket was connected to."""
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("the helper is asked over a unix socket")
    directory = tmp_path / "sandbox-setup"
    directory.mkdir()
    (directory / "info").write_text("user=flocks\nrestart=flocks.service\n")
    # A unix socket's path is short (104 bytes on macOS): not under pytest's own directory.
    short = Path(tempfile.mkdtemp(prefix="fsb", dir="/tmp"))
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(short / "s.sock"))
    listener.listen(8)
    listener.setblocking(False)
    monkeypatch.setenv(sandbox_setup.SETUP_SOCKET_ENV, str(short / "s.sock"))
    monkeypatch.setattr(sandbox_setup.sys, "platform", "linux")
    asked = {"count": 0}

    def asks() -> int:
        while True:
            try:
                connection, _ = listener.accept()
            except (BlockingIOError, OSError):
                return asked["count"]
            connection.close()
            asked["count"] += 1

    yield asks
    listener.close()
    shutil.rmtree(short, ignore_errors=True)


async def test_setup_asks_the_helper_and_reports_the_run(client: AsyncClient, config_file, docker_stub, setup_helper):
    docker_stub["probe"] = SandboxEngineStatus(
        state=engine.ENGINE_NOT_INSTALLED, image="python:slim", bundle_available=True, account="flocks")

    resp = await client.get("/api/config/sandbox")
    assert resp.json()["setup"] == {
        "available": True, "state": "idle", "detail": None, "restartsService": True, "restarting": False}
    assert setup_helper() == 0

    resp = await client.post("/api/config/sandbox/setup")

    assert resp.status_code == status.HTTP_202_ACCEPTED, resp.text
    assert resp.json()["setup"] == {
        "available": True, "state": "running", "detail": None, "restartsService": True, "restarting": False}
    assert setup_helper() == 1
    # Answered from the one look before asking: the install may restart the service within the second.
    assert _steps(docker_stub) == ["probe", "probe"]
    # Asking installs nothing by itself and turns nothing on.
    assert config_file._read_raw()["sandbox"]["mode"] == "off"

    again = await client.post("/api/config/sandbox/setup")
    assert again.status_code == status.HTTP_409_CONFLICT
    assert again.json()["message"]["code"] == "setup_running"
    assert setup_helper() == 1


async def test_setup_is_refused_where_it_cannot_be_done_or_is_not_needed(
    client: AsyncClient, config_file, docker_stub, setup_helper
):
    # Docker answers: nothing to install.
    resp = await client.post("/api/config/sandbox/setup")
    assert resp.status_code == status.HTTP_409_CONFLICT
    assert resp.json()["message"]["code"] == "setup_not_needed"

    # Installed and not running is not something the installer mends.
    docker_stub["probe"] = SandboxEngineStatus(
        state=engine.ENGINE_NOT_RUNNING, image="python:slim", bundle_available=True, account="flocks")
    resp = await client.post("/api/config/sandbox/setup")
    assert resp.status_code == status.HTTP_409_CONFLICT
    assert resp.json()["message"]["code"] == "setup_unavailable"
    assert setup_helper() == 0


async def test_setup_without_a_helper_is_refused(client: AsyncClient, config_file, docker_stub):
    docker_stub["probe"] = SandboxEngineStatus(
        state=engine.ENGINE_NOT_INSTALLED, image="python:slim", bundle_available=True, account="flocks")

    resp = await client.post("/api/config/sandbox/setup")

    assert resp.status_code == status.HTTP_409_CONFLICT
    assert resp.json()["message"]["code"] == "setup_unavailable"
