"""``flocks doctor`` starts before the runtime is imported, and nothing else does.

The subprocess tests run the real entry point with a ``pydantic`` that cannot
be imported, which is what an upgrade cut off half way leaves behind.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from flocks.doctor import bootstrap

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("argv", "orig_argv", "expected"),
    [
        (["/opt/flocks/.venv/bin/flocks", "doctor", "--check"], [], ["doctor", "--check"]),
        (["/home/u/.local/bin/flocks", "start"], [], ["start"]),
        ([r"C:\flocks\.venv\Scripts\flocks.exe", "doctor"], [], ["doctor"]),
        (["-m"], ["python3", "-B", "-X", "utf8", "-m", "flocks.cli.main", "doctor", "-y"], ["doctor", "-y"]),
        (["-m"], ["python3", "-m", "flocks.server.app"], None),
        (["-c"], ["python3", "-c", "import flocks"], None),
        (["/usr/bin/pytest", "doctor"], ["python3", "/usr/bin/pytest", "doctor"], None),
    ],
)
def test_cli_arguments(monkeypatch, argv, orig_argv, expected) -> None:
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "orig_argv", orig_argv, raising=False)

    assert bootstrap.cli_arguments() == expected


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["doctor"], []),
        (["doctor", "--check", "-v"], ["--check", "-v"]),
        (["--log-level", "DEBUG", "doctor", "--yes"], ["--yes"]),
        (["--log-level=DEBUG", "--print-logs", "doctor"], []),
        (["--help"], None),
        (["--version"], None),
        (["start", "doctor"], None),
        ([], None),
    ],
)
def test_doctor_arguments(arguments, expected) -> None:
    assert bootstrap.doctor_arguments(arguments) == expected


def test_other_processes_return_at_once(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["/opt/flocks/.venv/bin/flocks", "status"])
    hook = sys.excepthook
    try:
        bootstrap.run_if_invoked()  # returns: status is the CLI's own
    finally:
        sys.excepthook = hook


def _broken_environment(tmp_path: Path) -> dict[str, str]:
    """A process environment whose ``pydantic`` fails to import, in a home of its own."""
    broken = tmp_path / "broken"
    (broken / "pydantic").mkdir(parents=True)
    (broken / "pydantic" / "__init__.py").write_text(
        "raise ImportError('simulated: pydantic was removed half way through an upgrade')\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    home.mkdir()
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("FLOCKS_", "PYTHON", "UV_", "VIRTUAL_ENV"))
    }
    environment.update(
        HOME=str(home),
        USERPROFILE=str(home),
        FLOCKS_ROOT=str(tmp_path / "root"),
        TMPDIR=str(tmp_path),
        PYTHONPATH=os.pathsep.join([str(broken), str(REPO)]),
        PYTHONDONTWRITEBYTECODE="1",
        FLOCKS_CONSOLE_BASE_URL="",
    )
    return environment


def test_doctor_runs_when_the_runtime_cannot_be_imported(tmp_path) -> None:
    environment = _broken_environment(tmp_path)

    completed = subprocess.run(
        [sys.executable, "-m", "flocks.cli.main", "doctor", "--check"],
        cwd=str(tmp_path), env=environment, capture_output=True, text=True, timeout=300,
    )

    assert "Traceback" not in completed.stdout + completed.stderr, completed.stderr
    assert "Flocks 检查" in completed.stdout
    assert "导入失败" in completed.stdout and "simulated" in completed.stdout
    assert "只检查，没有改动" in completed.stdout
    assert completed.returncode == 1
    # Reading only: no log file, no runtime directories.
    assert not (tmp_path / "root").exists()


def test_other_commands_in_a_broken_environment_point_at_doctor(tmp_path) -> None:
    environment = _broken_environment(tmp_path)

    completed = subprocess.run(
        [sys.executable, "-m", "flocks.cli.main", "--help"],
        cwd=str(tmp_path), env=environment, capture_output=True, text=True, timeout=300,
    )

    assert completed.returncode != 0
    assert "ImportError" in completed.stderr
    assert completed.stderr.rstrip().endswith(bootstrap.HINT)


def test_importing_flocks_elsewhere_never_runs_the_doctor(tmp_path) -> None:
    environment = _broken_environment(tmp_path)
    environment["PYTHONPATH"] = str(REPO)

    completed = subprocess.run(
        [sys.executable, "-c", "import flocks; print('imported')", "doctor"],
        cwd=str(tmp_path), env=environment, capture_output=True, text=True, timeout=300,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "imported"
