"""``sudo`` on an install another account owns.

Measured on Debian 12 (2026-12-04): alice installed with install.sh and started
Flocks; ``sudo ~/.local/bin/flocks restart`` then ran as root with HOME=/root,
cleared alice's backend off port 5173 as a "leftover" and served root's empty
data directory in its place. Service commands and ``update`` now refuse there.
``sudo ~/.local/bin/flocks restart --help`` left root-owned ``__pycache__`` in
alice's venv, after which her ``uv sync`` could not remove that package: under
sudo nothing writes bytecode into another account's tree any more.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

import flocks.cli.main as cli_main
import flocks.cli.service_manager as service_manager
from flocks.updater import deploy

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or os.getuid() == 0,
    reason="root and file owners are POSIX; the install must belong to an account other than root",
)

runner = CliRunner()
SERVICE_ARGV = [["start", "--no-browser"], ["stop"], ["restart"], ["restart", "--server-only"], ["status"], ["logs", "--no-follow"]]


@pytest.fixture
def install(monkeypatch, tmp_path: Path) -> Path:
    """An install owned by the account running the tests (not root), run by "root" through sudo."""
    root = tmp_path / "home" / "alice" / "flocks"
    root.mkdir(parents=True)
    monkeypatch.setattr(service_manager, "repo_root", lambda: root)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_USER", "bob")
    monkeypatch.setenv("FLOCKS_ROOT", str(tmp_path / "root-home" / ".flocks"))
    monkeypatch.setenv("FLOCKS_DEPLOY_MODE", "source")
    monkeypatch.delenv("FLOCKS_OFFLINE_INSTALL", raising=False)
    deploy.detect_deploy_mode.cache_clear()
    yield root
    deploy.detect_deploy_mode.cache_clear()


def _owner_name(path: Path) -> str:
    import pwd

    return pwd.getpwuid(path.stat().st_uid).pw_name


def _nothing_may_run(monkeypatch) -> None:
    def must_not_run(*args, **kwargs):
        raise AssertionError("the command ran")

    for name in ("start_all", "stop_all", "restart_all", "restart_server", "show_status", "show_logs"):
        monkeypatch.setattr(cli_main, name, must_not_run)
        monkeypatch.setattr(service_manager, name, must_not_run, raising=False)


CLI = "/home/alice/.local/bin/flocks"


def _invoke(monkeypatch, argv: list[str], cli: str = CLI):
    """Run the CLI the way ``sudo <cli> <argv...>`` does: sys.argv is what the hint repeats."""
    monkeypatch.setattr(sys, "argv", [cli, *argv])
    return runner.invoke(cli_main.app, argv)


@pytest.mark.parametrize("argv", SERVICE_ARGV)
def test_root_service_commands_refuse_on_another_accounts_install(install, monkeypatch, argv) -> None:
    _nothing_may_run(monkeypatch)

    result = _invoke(monkeypatch, argv)

    owner = _owner_name(install)
    assert result.exit_code == 2, result.output
    assert f"装在 {owner} 账号下（{install}）" in result.output
    # the command to run instead is the one typed, options and all: --server-only is not a full restart
    assert result.output.rstrip().endswith(f"sudo -u {owner} -H {CLI} {shlex.join(argv)}")


def test_the_owner_using_sudo_is_told_to_drop_it(install, monkeypatch) -> None:
    owner = _owner_name(install)
    monkeypatch.setenv("SUDO_USER", owner)
    _nothing_may_run(monkeypatch)

    result = _invoke(monkeypatch, ["--print-logs", "restart", "--server-only"], cli="/home/alice/my tools/flocks")

    assert result.exit_code == 2, result.output
    assert result.output.rstrip().endswith("不用 sudo，直接执行：'/home/alice/my tools/flocks' --print-logs restart --server-only")
    assert "sudo -u" not in result.output


def test_root_update_refuses_on_another_accounts_install(install, monkeypatch) -> None:
    import flocks.updater as updater

    async def must_not_check(*args, **kwargs):
        raise AssertionError("update checked for a release")

    monkeypatch.setattr(updater, "check_update", must_not_check)

    result = _invoke(monkeypatch, ["update", "--yes"])

    assert result.exit_code == 2, result.output
    assert result.output.rstrip().endswith(f"sudo -u {_owner_name(install)} -H {CLI} update --yes")


def test_refusal_comes_before_the_logger_writes_anywhere(install, monkeypatch) -> None:
    """Under ``sudo -E`` the log directory is the other account's: root must not create files there."""
    initialised: list[bool] = []

    async def record(*args, **kwargs):
        initialised.append(True)

    monkeypatch.setattr(cli_main.Log, "init", record)
    _nothing_may_run(monkeypatch)

    for argv in (["restart"], ["update", "--yes"]):
        assert runner.invoke(cli_main.app, argv).exit_code == 2

    assert initialised == []


@pytest.mark.parametrize("command", ["start", "stop", "restart", "status", "logs", "update"])
def test_help_still_answers(install, monkeypatch, command) -> None:
    result = runner.invoke(cli_main.app, [command, "--help"])

    assert result.exit_code == 0, result.output
    assert "Usage" in result.output


def test_root_on_its_own_install_runs_as_before(install, monkeypatch) -> None:
    monkeypatch.setattr(service_manager, "repo_root", lambda: Path("/"))
    calls: list[str] = []
    monkeypatch.setattr(cli_main, "show_status", lambda console: calls.append("status"))

    result = runner.invoke(cli_main.app, ["status"])

    assert result.exit_code == 0, result.output
    assert calls == ["status"]


def test_the_owner_itself_runs_as_before(install, monkeypatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 1001)
    calls: list[str] = []
    monkeypatch.setattr(cli_main, "show_status", lambda console: calls.append("status"))

    result = runner.invoke(cli_main.app, ["status"])

    assert result.exit_code == 0, result.output
    assert calls == ["status"]


@pytest.mark.parametrize("sudo_user", [None, "root"])
def test_root_without_sudo_runs_as_before(install, monkeypatch, sudo_user) -> None:
    """A root login, or a unit that runs the install as root on purpose, keeps working."""
    if sudo_user is None:
        monkeypatch.delenv("SUDO_USER", raising=False)
    else:
        monkeypatch.setenv("SUDO_USER", sudo_user)
    calls: list[str] = []
    monkeypatch.setattr(cli_main, "show_status", lambda console: calls.append("status"))

    result = runner.invoke(cli_main.app, ["status"])

    assert result.exit_code == 0, result.output
    assert calls == ["status"]


@pytest.mark.parametrize(
    ("sudo_user", "euid", "writes"),
    [("bob", 0, False), (None, 0, True), ("root", 0, True), ("bob", 1001, True)],
)
def test_sudo_writes_no_bytecode_into_another_accounts_tree(monkeypatch, sudo_user, euid, writes) -> None:
    """The checkout under test belongs to the account running the tests, not root."""
    import flocks

    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    if sudo_user is None:
        monkeypatch.delenv("SUDO_USER", raising=False)
    else:
        monkeypatch.setenv("SUDO_USER", sudo_user)

    flocks._no_bytecode_under_sudo_in_another_accounts_tree()

    assert sys.dont_write_bytecode is (not writes)


def test_containers_are_left_alone(install, monkeypatch) -> None:
    monkeypatch.setenv("FLOCKS_DEPLOY_MODE", "docker")
    deploy.detect_deploy_mode.cache_clear()
    calls: list[str] = []
    monkeypatch.setattr(cli_main, "show_status", lambda console: calls.append("status"))

    result = runner.invoke(cli_main.app, ["status"])

    assert result.exit_code == 0, result.output
    assert calls == ["status"]
