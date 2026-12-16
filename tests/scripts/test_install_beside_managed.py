"""The source installers beside a managed install: they refuse before changing anything, and
installed there on purpose they leave its ``flocks`` command and its service alone."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"
INSTALL_PS1 = REPO_ROOT / "scripts" / "install.ps1"
PWSH = shutil.which("pwsh")


def _functions(*names: str) -> str:
    """The named functions of install.sh, as it defines them."""
    lines, kept, inside = INSTALL_SH.read_text(encoding="utf-8").splitlines(), [], False
    for line in lines:
        inside = inside or any(line == f"{name}() {{" for name in names)
        if inside:
            kept.append(line)
            inside = line != "}"
    return "\n".join(kept)


def _bash(home: Path, body: str, **environment: str) -> subprocess.CompletedProcess[str]:
    script = (
        "set -euo pipefail\nINSTALL_LANGUAGE=${INSTALL_LANGUAGE:-zh-CN}\nMACHINE_DECLARATION=$HOME/etc/managed-install.json\n"
        + _functions("info", "fail", "is_zh_install", "managed_install_here", "managed_declared_in", "configured_port",
                     "beside_managed_allowed", "refuse_beside_managed_install", "install_flocks_cli",
                     "stop_flocks_processes")
        + "\n" + body)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", **environment}
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)


def _declare(home: Path, *, machine: bool = False, gone: bool = False, port: int = 5173, indent: int | None = 2) -> Path:
    program = home / "enter prise"
    core = program / "current" / "core"
    core.parent.mkdir(parents=True, exist_ok=True)
    if not gone:
        core.write_text("", encoding="utf-8")
    path = home / ("etc" if machine else ".flocks/config") / "managed-install.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "mode": "managed", "install_root": str(program), "runtime_root": str(home),
                                "command": [str(core), "flocks", "--"], "port": port}, indent=indent), encoding="utf-8")
    return program


REFUSE = "refuse_beside_managed_install; echo went on"


@pytest.mark.parametrize("machine", [True, False])
def test_installing_beside_a_managed_install_is_refused(tmp_path: Path, machine: bool) -> None:
    assert _bash(tmp_path, REFUSE).stdout == "went on\n"

    program = _declare(tmp_path, machine=machine)
    for language, expected in (("zh-CN", "重新运行一次企业版安装包"), ("en", "run its installer again")):
        refused = _bash(tmp_path, REFUSE, INSTALL_LANGUAGE=language)
        assert refused.returncode == 1 and refused.stdout == ""
        assert str(program) in refused.stderr and expected in refused.stderr

    allowed = _bash(tmp_path, REFUSE, FLOCKS_ALLOW_BESIDE_MANAGED="1")
    assert allowed.stdout == "went on\n", allowed.stderr


@pytest.mark.parametrize("machine, port, settings, refused", [
    (True, 5173, {"FLOCKS_PORT": "6273"}, False),
    (True, 6273, {}, False),
    (True, 6273, {"FLOCKS_PORT": "6273"}, True),
    (True, 6273, {"FLOCKS_WEBUI_PORT": "6273"}, True),
    # its own data directory is the managed install's: another port does not help
    (False, 6273, {}, True),
])
def test_one_on_another_port_with_other_data_is_in_nobodys_way(tmp_path, machine, port, settings, refused) -> None:
    for indent in (2, None):
        _declare(tmp_path, machine=machine, port=port, indent=indent)
        result = _bash(tmp_path, REFUSE, **settings)
        assert (result.returncode, result.stdout) == ((1, "") if refused else (0, "went on\n")), result.stderr


def test_a_managed_install_that_is_gone_is_in_nobodys_way(tmp_path: Path) -> None:
    """Its directory alone does not make one: deploy.py asks for the program too."""
    _declare(tmp_path, gone=True)
    _declare(tmp_path, machine=True, gone=True)
    assert _bash(tmp_path, REFUSE).stdout == "went on\n"


def test_the_marker_of_a_managed_data_directory_is_enough(tmp_path: Path) -> None:
    """Managed installs from before the declaration leave only this."""
    config = tmp_path / ".flocks" / "config"
    config.mkdir(parents=True)
    marker = config / "deployment.json"
    marker.write_text(json.dumps({"mode": "managed", "managed_by": "core"}, indent=2), encoding="utf-8")
    refused = _bash(tmp_path, REFUSE)
    assert refused.returncode == 1 and str(marker) in refused.stderr and "改个名" in refused.stderr

    marker.write_text(json.dumps({"mode": "source"}), encoding="utf-8")
    assert _bash(tmp_path, REFUSE).stdout == "went on\n"


def test_the_managed_installs_command_stays(tmp_path: Path) -> None:
    root = tmp_path / "source"
    (root / ".venv" / "bin").mkdir(parents=True)
    target = root / ".venv" / "bin" / "flocks"
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    target.chmod(0o755)
    command = tmp_path / ".local" / "bin" / "flocks"
    command.parent.mkdir(parents=True)
    command.write_text("the managed one\n", encoding="utf-8")
    body = f"""
has_cmd() {{ [[ "$1" == flocks ]]; }}
append_path() {{ :; }}
ensure_path_persisted() {{ :; }}
ROOT_DIR={root}
install_flocks_cli
"""
    _declare(tmp_path, machine=True, port=6273)
    kept = _bash(tmp_path, body)
    assert kept.returncode == 0, kept.stderr
    assert command.read_text(encoding="utf-8") == "the managed one\n" and str(target) in kept.stdout

    (tmp_path / "etc" / "managed-install.json").unlink()
    assert _bash(tmp_path, body).returncode == 0
    assert os.path.realpath(command) == os.path.realpath(target), "without one the command is this copy's"


def test_a_locked_file_does_not_stop_the_managed_service(tmp_path: Path) -> None:
    """The retry's ``flocks stop`` is of whatever ``flocks`` is on PATH: beside one, the managed install's."""
    body = """
has_cmd() { return 0; }
flocks() { echo "stopped by flocks $*" >&2; }
sleep() { :; }
get_runtime_pid_file_paths() { :; }
list_flocks_process_ids() { :; }
stop_flocks_processes
"""
    body = body.replace("flocks() { echo", "flocks() { touch \"$HOME/stopped\"; echo")
    for declared in (False, True):
        if declared:
            _declare(tmp_path, machine=True, port=6273)
        assert _bash(tmp_path, body).returncode == 0
        assert (tmp_path / "stopped").exists() is not declared
        (tmp_path / "stopped").unlink(missing_ok=True)


def test_both_installers_ask_before_they_change_anything() -> None:
    shell = INSTALL_SH.read_text(encoding="utf-8")
    main = shell[shell.index("main() {"):]
    assert main.index("refuse_beside_managed_install") < main.index('[[ "$PREFLIGHT" -eq 0 ]]') < main.index("write_install_profile")
    powershell = INSTALL_PS1.read_text(encoding="utf-8-sig")
    main = powershell[powershell.index("function Main {"):]
    assert main.index("Assert-NoManagedInstall") < main.index("if ($Preflight)") < main.index("Write-InstallProfile")


@pytest.mark.parametrize("script", ["install.ps1", "install_zh.ps1"])
def test_the_powershell_bootstraps_ask_before_they_remove_the_old_install(script: str) -> None:
    text = (REPO_ROOT / script).read_text(encoding="utf-8-sig")
    main = text[text.index("function Main {"):]
    asked = main.index('-InstallerArgs @("-Preflight")')
    assert asked < main.index("New-Item -ItemType Directory -Path $installParent")
    assert asked < main.index("Remove-ExistingInstallDirectory -TargetDir")
    if script == "install_zh.ps1":
        assert main.index("Set-CnInstallerEnvironment") < asked, "refused in Chinese"


@pytest.mark.skipif(PWSH is None, reason="pwsh is required")
@pytest.mark.parametrize("marker, declared, settings, refused", [
    ("managed", None, {}, True),
    ("managed", None, {"FLOCKS_ALLOW_BESIDE_MANAGED": "1"}, False),
    ("source", None, {}, False),
    (None, {"port": 5173}, {}, True),
    (None, {"port": 5173}, {"FLOCKS_PORT": "6273"}, False),
    (None, {"port": 6273}, {}, False),
    (None, {"port": 6273}, {"FLOCKS_PORT": "6273"}, True),
    (None, {"port": 5173, "command": ["/nowhere/flocks.cmd"]}, {}, False),
])
def test_the_powershell_installer_refuses_too(tmp_path: Path, marker, declared, settings, refused: bool) -> None:
    source = INSTALL_PS1.read_text(encoding="utf-8-sig")
    functions = source[source.index("function Get-MachineDeclaration {"):source.index("function Main {")]
    config = tmp_path / "config"
    config.mkdir()
    if marker:
        (config / "deployment.json").write_text(json.dumps({"mode": marker}), encoding="utf-8")
    declaration = tmp_path / "declaration.json"
    if declared:
        command = tmp_path / "flocks.cmd"
        command.write_text("", encoding="utf-8")
        declaration.write_text(json.dumps({"install_root": str(tmp_path), "command": [str(command)], **declared}, indent=2), encoding="utf-8")
    script = (
        "function Fail { param($Message) Write-Output \"refused: $Message\"; exit 1 }\n"
        "function Get-LocalizedText { param($English, $Chinese) return $Chinese }\n"
        + functions
        # HKLM, which only Windows has
        + f"\nfunction Get-MachineDeclaration {{ if (Test-Path '{declaration}') {{ return [System.IO.File]::ReadAllText('{declaration}') }} }}"
        + "\nAssert-NoManagedInstall\nWrite-Output 'went on'\n"
    )
    path = tmp_path / "run.ps1"
    path.write_text(script, encoding="utf-8-sig")
    env = {name: value for name, value in os.environ.items() if not name.startswith("FLOCKS_")}
    env.update({"FLOCKS_ROOT": str(tmp_path), **settings})
    result = subprocess.run([PWSH, "-NoProfile", "-File", str(path)], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == (1 if refused else 0), result.stdout + result.stderr
    assert ("refused:" in result.stdout) is refused and ("went on" in result.stdout) is not refused
