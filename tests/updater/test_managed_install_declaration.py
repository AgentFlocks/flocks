"""What a managed install declares about itself, and what ``flocks start`` makes of it:
its service is never a leftover to stop, and its port is not ours to take."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from flocks.cli import service_manager
from flocks.updater import deploy

ENTERPRISE = "{root}/releases/3/python/bin/python3 -I -B -m flocks.cli.main serve --host 127.0.0.1 --port 5173"
OPEN = "/home/a/flocks/.venv/bin/python -m flocks.cli.main serve --host 127.0.0.1 --port 5173"

posix = pytest.mark.skipif(sys.platform == "win32", reason="the registry declares it on Windows")


class _Console:
    def print(self, *_args, **_kwargs) -> None:
        pass


@pytest.fixture
def machine(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """A runtime root and a managed install's program, neither declared yet."""
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    program = tmp_path / "enterprise"
    core = program / "bin" / "core"
    core.parent.mkdir(parents=True)
    core.write_text("", encoding="utf-8")
    monkeypatch.setenv("FLOCKS_ROOT", str(root))
    monkeypatch.delenv(deploy.BESIDE_MANAGED_ENV, raising=False)
    monkeypatch.delenv("FLOCKS_DEPLOY_MODE", raising=False)
    monkeypatch.setattr(deploy, "MACHINE_DECLARATION", tmp_path / "etc" / "managed-install.json")
    payload = {"version": 1, "mode": "managed", "managed_by": "core", "install_root": str(program),
               "command": [str(core), "flocks", "--"], "port": 5173}

    def declare(**changes) -> Path:
        path = root / deploy.ROOT_DECLARATION
        path.write_text(json.dumps({**payload, **changes}), encoding="utf-8")
        path.chmod(0o644)
        return path

    return SimpleNamespace(root=root, program=program, core=core, payload=payload, declare=declare)


@posix
def test_nothing_declared_is_no_managed_install(machine) -> None:
    assert deploy.managed_installs() == []
    assert deploy.managed_install_on_port(5173) is None


@posix
def test_a_declared_install_is_read_whole(machine) -> None:
    path = machine.declare()

    assert deploy.managed_installs() == [deploy.ManagedInstall(
        source=str(path), machine=False, install_root=str(machine.program),
        command=(str(machine.core), "flocks", "--"), port=5173,
    )]
    assert deploy.managed_install_on_port(5173) is not None
    assert deploy.managed_install_on_port(5174) is None
    assert deploy.managed_install_on_port(None) is None


@posix
@pytest.mark.parametrize("changes", [
    {"version": 2},
    {"command": []},
    {"command": ["flocks"]},
    {"command": ["/nowhere/core", "--"]},  # uninstalled, the declaration left behind
    {"command": "rm"},
    {"install_root": "relative"},
    {"install_root": None},
])
def test_a_declaration_that_names_no_install_is_none(machine, changes) -> None:
    machine.declare(**changes)
    assert deploy.managed_installs() == []


@posix
def test_a_declaration_without_a_usable_port_owns_none(machine) -> None:
    for port in (None, "5173", True, 0, 70000):
        machine.declare(port=port)
        assert [install.port for install in deploy.managed_installs()] == [None]


@posix
def test_a_declaration_others_can_write_is_not_believed(machine) -> None:
    """Its command is run, by root too: whoever can write the file must not choose it."""
    path = machine.declare()
    path.chmod(0o666)
    assert deploy.managed_installs() == []

    path.chmod(0o644)
    elsewhere = path.with_name("real.json")
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    assert deploy.managed_installs() == []

    path.unlink()
    path.write_text("{", encoding="utf-8")
    assert deploy.managed_installs() == []


@posix
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root owns what it writes")
def test_the_machines_declaration_is_roots(machine) -> None:
    deploy.MACHINE_DECLARATION.parent.mkdir()
    deploy.MACHINE_DECLARATION.write_text(json.dumps(machine.payload), encoding="utf-8")
    assert deploy.managed_installs() == [], "this account's file cannot speak for the machine"


@posix
def test_this_runtime_roots_declaration_comes_before_the_machines(machine, monkeypatch) -> None:
    own = machine.declare(port=6000)
    texts = {own: own.read_text(encoding="utf-8"), deploy.MACHINE_DECLARATION: json.dumps(machine.payload)}
    monkeypatch.setattr(deploy, "_read_trusted", lambda path, owners: texts[path])

    assert [(install.machine, install.port) for install in deploy.managed_installs()] == [(False, 6000), (True, 5173)]
    assert deploy.managed_install_on_port(5173).machine is True


def test_windows_reads_the_registry(machine, monkeypatch) -> None:
    monkeypatch.setattr(deploy.sys, "platform", "win32")
    monkeypatch.setattr(deploy, "_registry_declaration", lambda: json.dumps(machine.payload))

    found = deploy.managed_install_on_port(5173)

    assert found is not None and found.machine is True
    assert found.source == r"HKLM\SOFTWARE\Flocks\ManagedInstall"


# ------------------------------------------------------------------ leftovers
@posix
def test_a_managed_service_is_no_leftover(machine) -> None:
    command = ENTERPRISE.format(root=machine.program)
    assert deploy.supervised_process(command), "its interpreter is isolated, declared or not"
    assert not deploy.supervised_process(OPEN)
    assert not deploy.supervised_process("python3 -I -m http.server 5173"), "isolated, and no flocks"
    assert not deploy.supervised_process("python3 -i -m flocks.cli.main serve"), "-i is another option"
    assert deploy.supervised_process(OPEN, {"FLOCKS_DEPLOY_MODE": "managed"})

    under_root = f"{machine.program}/current/python -m flocks.cli.main serve"
    assert not deploy.supervised_process(under_root)
    machine.declare()
    assert deploy.supervised_process(under_root)
    assert not deploy.supervised_process(f"{machine.program}-old/python -m flocks.cli.main serve")


@pytest.mark.parametrize("command, stopped", [
    (r'"C:\Program Files\FlocksPro\releases\3\python\python.exe" -I -B -m flocks.cli.main serve --port 5173', False),
    (ENTERPRISE.format(root="/opt/flockspro"), False),
    (r'"C:\Users\a\flocks\.venv\Scripts\python.exe" -m flocks.cli.main serve --port 5173', True),
    (OPEN, True),
])
def test_start_and_stop_never_end_a_managed_service(machine, monkeypatch, tmp_path, command, stopped) -> None:
    """The fault itself: ``flocks start`` took the enterprise backend on its port for its own leftover."""
    ended: list[int] = []
    owners = iter([[4242], []])
    monkeypatch.setattr(service_manager, "port_owner_pids", lambda _port: next(owners, []))
    monkeypatch.setattr(service_manager, "_process_command_line", lambda _pid: command)
    monkeypatch.setattr(service_manager, "_process_environment", lambda _pid: None)
    monkeypatch.setattr(service_manager, "_terminate_orphan_pid", lambda pid, *_args, **_kwargs: ended.append(pid))

    service_manager.cleanup_trusted_port_owners(5173, service="backend", label="后端", console=_Console(), root=tmp_path)

    assert ended == ([4242] if stopped else [])


# ------------------------------------------------------------------ the port
@posix
@pytest.mark.parametrize("command", ["start_all", "restart_all"])
def test_the_managed_installs_port_is_refused_before_anything_changes(machine, monkeypatch, command) -> None:
    machine.declare()
    touched: list[str] = []
    monkeypatch.setattr(service_manager, "ensure_runtime_dirs", lambda: touched.append("dirs"))

    with pytest.raises(service_manager.ServiceError) as refused:
        getattr(service_manager, command)(service_manager.ServiceConfig(), _Console())

    assert touched == []
    message = str(refused.value)
    assert f"{machine.core} flocks -- start" in message
    assert "flocks doctor" in message and deploy.BESIDE_MANAGED_ENV in message


@posix
def test_both_run_side_by_side_on_another_port_or_when_told(machine, monkeypatch) -> None:
    machine.declare()
    service_manager.refuse_port_of_managed_install(5273)
    monkeypatch.setenv(deploy.BESIDE_MANAGED_ENV, "1")
    service_manager.refuse_port_of_managed_install(5173)


@posix
def test_restarting_the_backend_alone_asks_for_the_port_it_is_on(machine, monkeypatch, tmp_path) -> None:
    """``restart --server-only`` reaches the daemon's own configuration, not a command line's."""
    from types import SimpleNamespace

    machine.declare()
    asked: list[str] = []
    serving = SimpleNamespace(config=service_manager.ServiceConfig(backend_port=5173), raw={})
    monkeypatch.setattr(service_manager, "ensure_runtime_dirs", lambda: service_manager.runtime_paths())
    monkeypatch.setattr(service_manager, "service_lock", lambda _paths: contextlib.nullcontext())
    monkeypatch.setattr(service_manager, "supervisor_is_running", lambda _paths: True)
    monkeypatch.setattr(service_manager, "read_supervisor_status", lambda **_kwargs: serving)
    monkeypatch.setattr(service_manager, "request_restart_backend", lambda **_kwargs: asked.append("restart") or serving)
    monkeypatch.setattr(service_manager, "_print_status_payload", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(service_manager, "_startup_payload_is_ready", lambda _raw: True)

    with pytest.raises(service_manager.ServiceError, match="5173"):
        service_manager.restart_server(_Console())
    assert asked == []

    serving.config = service_manager.ServiceConfig(backend_port=5273)
    service_manager.restart_server(_Console())
    assert asked == ["restart"]


@posix
def test_the_port_asked_for_is_the_one_a_start_from_here_uses(machine, monkeypatch) -> None:
    machine.declare()
    with pytest.raises(service_manager.ServiceError, match="5173"):
        service_manager.refuse_port_of_managed_install()
    monkeypatch.setenv("FLOCKS_PORT", "6273")
    service_manager.refuse_port_of_managed_install()


@posix
def test_a_refused_service_command_names_the_one_to_use(machine) -> None:
    from flocks.cli.managed import managed_service_message

    assert "重新运行一次它的安装包" in managed_service_message("start")
    machine.declare()
    assert f"{machine.core} flocks -- start" in managed_service_message("start")


@posix
def test_a_starting_server_leaves_the_managed_installs_command(machine, monkeypatch, tmp_path: Path) -> None:
    """Every start of the server points the flocks command at its own copy (server/app.py)."""
    from flocks.updater import updater

    monkeypatch.setattr(updater.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(updater.shutil, "which", lambda _name: None)
    ours = tmp_path / "ours" / ".venv" / "bin" / "flocks"
    ours.parent.mkdir(parents=True)
    ours.write_text("", encoding="utf-8")
    command = tmp_path / "home" / ".local" / "bin" / "flocks"
    declaration = machine.declare()
    updater._refresh_global_cli_entry(tmp_path / "ours")
    assert command.resolve() == ours.resolve()  # none there: it takes nobody's
    command.unlink()
    command.write_text("the managed install's", encoding="utf-8")
    updater._refresh_global_cli_entry(tmp_path / "ours")
    assert command.read_text(encoding="utf-8") == "the managed install's"
    declaration.unlink()  # that install is gone
    updater._refresh_global_cli_entry(tmp_path / "ours")
    assert command.resolve() == ours.resolve()
