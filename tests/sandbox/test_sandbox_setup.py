"""The settings page's one-click Docker install, as the service sees it (flocks/sandbox/setup.py)."""

import asyncio
import json
import os
import shutil
import socket
import tempfile
import time
from pathlib import Path

import pytest

from flocks.sandbox import engine
from flocks.sandbox import setup

pytestmark = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="the helper is asked over a unix socket")


class Helper:
    """What `setup-helper.sh install --user flocks --restart flocks.service` leaves, as far as the
    service sees it: the state directory and a socket that listens."""

    def __init__(self, directory: Path, path: Path) -> None:
        self.directory = directory
        self.path = path
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(path))
        self.listener.listen(8)
        self.listener.setblocking(False)
        self.asked = 0

    def asks(self) -> int:
        """How many times the socket was connected to so far."""
        while True:
            try:
                connection, _ = self.listener.accept()
            except (BlockingIOError, OSError):
                return self.asked
            connection.close()
            self.asked += 1

    def answer(self, **said) -> None:
        said.setdefault("at", int(time.time()))
        (self.directory / "status").write_text(json.dumps(said))

    def stop(self) -> None:
        """The unit stopped: systemd takes the socket's file away with it."""
        self.listener.close()
        self.path.unlink()

    def deaf(self) -> None:
        """Nobody listens any more, the file is still there."""
        self.listener.close()


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch, tmp_path):
    setup._pending.clear()
    setup._direct.clear()
    monkeypatch.setenv(setup.SETUP_DIR_ENV, str(tmp_path / "setup"))
    monkeypatch.setenv(setup.SETUP_SOCKET_ENV, str(tmp_path / "no-helper.sock"))
    # Not root and no helper, unless a test says otherwise.
    monkeypatch.setattr(setup, "bundle_installer", lambda: None)
    yield
    setup._pending.clear()
    setup._direct.clear()


@pytest.fixture
def helper(monkeypatch, tmp_path):
    directory = tmp_path / "setup"
    directory.mkdir()
    (directory / "info").write_text("user=flocks\nrestart=flocks.service\n")
    # A unix socket's path is short (104 bytes on macOS): not under pytest's own directory.
    short = Path(tempfile.mkdtemp(prefix="fsb", dir="/tmp"))
    there = Helper(directory, short / "s.sock")
    monkeypatch.setenv(setup.SETUP_SOCKET_ENV, str(there.path))
    monkeypatch.setattr(setup.sys, "platform", "linux")
    yield there
    there.listener.close()
    shutil.rmtree(short, ignore_errors=True)


async def test_without_a_helper_and_not_root_nothing_is_offered():
    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)

    assert status.available is False and status.mode is None and status.state == setup.SETUP_IDLE
    with pytest.raises(setup.SetupUnavailable):
        await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)


@pytest.mark.parametrize(
    ("engine_state", "bundle", "offered"),
    [
        (engine.ENGINE_NOT_INSTALLED, True, True),
        # No Docker and none in the package: there is nothing to install.
        (engine.ENGINE_NOT_INSTALLED, False, False),
        # A Docker that is there and does not let the account on: the helper adds it to the group.
        (engine.ENGINE_PERMISSION_DENIED, False, True),
        (engine.ENGINE_NOT_RUNNING, True, False),
        (engine.ENGINE_READY, True, False),
    ],
)
async def test_the_helper_is_offered_for_what_it_mends(helper, engine_state, bundle, offered):
    status = await setup.setup_status(engine_state, "flocks", bundle)

    assert status.mode == setup.MODE_HELPER
    assert status.available is offered
    assert status.restarts_service is True
    # Looking asks for nothing.
    assert helper.asks() == 0


async def test_a_helper_left_for_another_account_or_stopped_is_not_this_services(helper):
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "someone-else", True)).mode is None
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "root", True)).mode is None

    helper.stop()
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).mode is None
    # A file of that name that is no socket is no helper either.
    helper.path.write_text("")
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).mode is None


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="root connects to any socket")
async def test_a_socket_the_account_may_not_connect_to_is_no_helper(helper):
    helper.path.chmod(0o600 & ~0o200)

    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).mode is None


async def test_asking_connects_and_the_run_is_followed_through_the_helpers_answer(helper):
    await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)

    assert helper.asks() == 1
    # Not taken up yet: no answer of a run after the asking, the run counts as under way.
    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    assert status.state == setup.SETUP_RUNNING
    with pytest.raises(setup.SetupRunning):
        await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    assert helper.asks() == 1

    helper.answer(run=1, state="running", exit=None, restart=False)
    (helper.directory / "log").write_text("安装自带的 Docker 29.9.3 到 /opt/flocks-docker ...\n")
    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    assert status.state == setup.SETUP_RUNNING
    assert status.detail == "安装自带的 Docker 29.9.3 到 /opt/flocks-docker ..."

    # Installed; the account has just joined the group, so Docker still refuses this process.
    helper.answer(run=1, state="succeeded", exit=0, restart=True)
    status = await setup.setup_status(engine.ENGINE_PERMISSION_DENIED, "flocks", True)
    assert status.state == setup.SETUP_SUCCEEDED and status.detail is None
    # The helper says a restart follows: that is what the page waits for.
    assert status.restarting is True
    helper.answer(run=1, state="succeeded", exit=0, restart=False)
    assert (await setup.setup_status(engine.ENGINE_PERMISSION_DENIED, "flocks", True)).restarting is False


async def test_an_earlier_runs_answer_is_not_taken_for_this_ones(helper):
    helper.answer(run=5, state="failed", exit=1, restart=False)

    await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)

    # The failure on disk is run 5's; this asking is answered by a run after it.
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).state == setup.SETUP_RUNNING
    helper.answer(run=6, state="succeeded", exit=0, restart=True)
    assert (await setup.setup_status(engine.ENGINE_PERMISSION_DENIED, "flocks", True)).state == setup.SETUP_SUCCEEDED


@pytest.mark.parametrize(
    ("said", "age", "state", "detail"),
    [
        # The daemon answers before the image is loaded and the trial container has run.
        ("running", 0, setup.SETUP_RUNNING, "导入沙箱镜像 python:slim ..."),
        ("failed", 0, setup.SETUP_FAILED, "导入沙箱镜像 python:slim ..."),
        ("succeeded", 0, setup.SETUP_SUCCEEDED, None),
        # Not this page's news any more.
        ("failed", setup.RECENT_S + 5, setup.SETUP_IDLE, None),
        ("succeeded", setup.RECENT_S + 5, setup.SETUP_IDLE, None),
    ],
)
async def test_a_run_of_now_is_told_to_its_end_whatever_docker_says_by_then(helper, said, age, state, detail):
    helper.answer(run=1, state=said, exit=None, restart=False, at=int(time.time() - age))
    (helper.directory / "log").write_text("导入沙箱镜像 python:slim ...\n")

    status = await setup.setup_status(engine.ENGINE_READY, "flocks", True)

    # Docker answers: nothing is left for an install to mend, so none is offered.
    assert status.available is False
    assert (status.state, status.detail) == (state, detail)


async def test_a_failed_run_shows_what_the_installer_said(helper):
    await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    helper.answer(run=1, state="failed", exit=1, restart=False)
    (helper.directory / "log").write_text("\n".join(f"line {n}" for n in range(1, 31)) + "\n\n错误：Docker 没有启动起来\n")

    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)

    assert status.state == setup.SETUP_FAILED and status.available is True
    assert status.detail.splitlines()[-1] == "错误：Docker 没有启动起来"
    assert len(status.detail.splitlines()) == 12
    # It can be asked for again, and the answer awaited is then a later run's.
    await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    assert helper.asks() == 2
    assert setup._pending["after"] == 1
    # While nothing mends it, a failure stays on the page however old it is.
    setup._pending.clear()
    helper.answer(run=1, state="failed", exit=1, restart=False, at=int(time.time() - setup.RECENT_S - 5))
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).state == setup.SETUP_FAILED


async def test_a_helper_that_does_not_take_the_request_up_is_said_so(helper):
    await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    setup._pending["at"] = time.monotonic() - setup.PICKUP_S - 1

    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)

    assert status.state == setup.SETUP_FAILED
    assert "did not take the request up" in status.detail


async def test_a_helper_that_is_not_listening_cannot_be_asked(helper):
    helper.deaf()

    with pytest.raises(setup.SetupUnavailable, match="could not be reached"):
        await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "flocks", True)
    # Nothing is awaited then.
    assert setup._pending == {}
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).state == setup.SETUP_IDLE


async def test_a_run_that_says_running_for_too_long_has_died(helper):
    helper.answer(run=3, state="running", exit=None, restart=False, at=int(time.time() - setup.STALE_S - 5))

    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)

    assert status.state == setup.SETUP_FAILED


async def test_an_old_success_is_not_news(helper):
    """The account was taken off Docker again some day later: the page shows that, not a restart under way."""
    helper.answer(run=3, state="succeeded", exit=0, restart=True, at=int(time.time() - setup.RECENT_S - 5))

    status = await setup.setup_status(engine.ENGINE_PERMISSION_DENIED, "flocks", True)

    assert status.state == setup.SETUP_IDLE and status.available is True and status.restarting is False


async def test_an_answer_that_is_not_what_the_helper_writes_is_ignored(helper):
    (helper.directory / "status").write_text("not json")
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).state == setup.SETUP_IDLE
    (helper.directory / "status").write_text("[1, 2]")
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "flocks", True)).state == setup.SETUP_IDLE
    helper.answer(run="7; rm", state="succeeded", exit=0, restart=True)
    assert setup._run_number(setup._read_status(helper.directory)) == 0


def _installer(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "install-docker.sh"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return script


@pytest.fixture
def as_root(monkeypatch):
    """The service runs as root on a machine that has systemd."""
    if not hasattr(os, "geteuid"):
        pytest.skip("no accounts of this kind here")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 0)
    monkeypatch.setattr(setup, "_has_systemd", lambda: True)


@pytest.mark.skipif(os.name == "nt", reason="a shell script stands in for install-docker.sh")
@pytest.mark.parametrize(("code", "state"), [(0, setup.SETUP_SUCCEEDED), (3, setup.SETUP_FAILED)])
async def test_a_service_run_by_root_runs_the_packaged_installer_itself(monkeypatch, tmp_path, as_root, code, state):
    ran = tmp_path / "ran"
    script = _installer(tmp_path, f'echo "args: $*" > "{ran}"\necho one\necho two >&2\nexit {code}\n')
    monkeypatch.setattr(setup, "bundle_installer", lambda: script)

    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "root", True)
    assert status.mode == setup.MODE_DIRECT and status.available is True and status.restarts_service is False
    # Root is on Docker by itself: an account that is refused is not a thing this mends.
    assert (await setup.setup_status(engine.ENGINE_PERMISSION_DENIED, "root", True)).available is False

    await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "root", True)
    assert (await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "root", True)).state == setup.SETUP_RUNNING
    with pytest.raises(setup.SetupRunning):
        await setup.start_setup(engine.ENGINE_NOT_INSTALLED, "root", True)
    await asyncio.wait_for(setup._direct["task"], timeout=10)

    # Told to its end even with Docker answering by then: as root it answers once the daemon is up.
    status = await setup.setup_status(engine.ENGINE_READY, "root", True)
    assert status.state == state and status.available is False
    # Root needs no group: no --user.
    assert ran.read_text() == "args: \n"
    if state == setup.SETUP_FAILED:
        assert status.detail == "one\ntwo"


async def test_a_package_that_is_not_roots_own_is_not_run_by_a_root_service(as_root):
    """bundle_installer gives none for a bundle another account can rewrite (tests/sandbox/test_sandbox_engine.py)."""
    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "root", True)

    assert status.mode is None and status.available is False


async def test_a_root_service_on_a_machine_without_systemd_offers_nothing(monkeypatch, tmp_path, as_root):
    """install-docker.sh installs Docker as a systemd unit: without systemd it would only fail."""
    monkeypatch.setattr(setup, "bundle_installer", lambda: _installer(tmp_path, "exit 0\n"))
    monkeypatch.setattr(setup, "_has_systemd", lambda: False)

    status = await setup.setup_status(engine.ENGINE_NOT_INSTALLED, "root", True)

    assert status.mode is None and status.available is False
