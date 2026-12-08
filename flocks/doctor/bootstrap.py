"""Run ``flocks doctor`` before the runtime is imported.

``flocks/__init__.py`` calls :func:`run_if_invoked` ahead of its own imports of
the runtime.  When the process is the ``flocks`` command asked for ``doctor``,
the doctor runs here and the process ends: the command then needs nothing but
the standard library, which is the point when an upgrade stopped half way and
the next import would fail.  Every other process returns at once.
"""

from __future__ import annotations

import sys
from typing import Optional

COMMAND = "doctor"
_CLI_MODULE = "flocks.cli.main"
# ``python -m flocks.doctor``: what the enterprise core runs for the model part.
_DOCTOR_MODULE = "flocks.doctor"
_CONSOLE_SCRIPTS = frozenset({"flocks", "flocks.exe", "flocks-script.py", "flocks-script.pyw"})
HINT = "[flocks] 运行环境不完整，程序没能启动。执行 `flocks doctor` 检查并修复。"


def cli_arguments() -> Optional[list[str]]:
    """What follows the program name when this process is the ``flocks`` command, else ``None``."""
    # Either separator: the launcher on Windows passes its own path with backslashes.
    program = (sys.argv[0] or "").replace("\\", "/").rsplit("/", 1)[-1].lower() if sys.argv else ""
    if program in _CONSOLE_SCRIPTS:
        return list(sys.argv[1:])
    # ``python -m flocks.cli.main ...``: the package is imported before runpy
    # puts the module's path in sys.argv[0], which still reads "-m" here.
    original = list(getattr(sys, "orig_argv", ()) or ())
    index = 1  # after the interpreter: its options, then -m, -c or a script
    while index < len(original):
        argument = original[index]
        if argument == "-m":
            if index + 1 < len(original) and original[index + 1] == _CLI_MODULE:
                return original[index + 2:]
            if index + 1 < len(original) and original[index + 1] == _DOCTOR_MODULE:
                return [COMMAND, *original[index + 2:]]
            return None
        if argument == "-c" or not argument.startswith("-"):
            return None
        index += 2 if argument in ("-W", "-X") else 1
    return None


def doctor_arguments(arguments: list[str]) -> Optional[list[str]]:
    """The arguments of ``doctor`` when it is the subcommand asked for, else ``None``."""
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--log-level":
            index += 2
            continue
        if argument == "--print-logs" or argument.startswith("--log-level="):
            index += 1
            continue
        if argument.startswith("-"):
            return None  # --help, --version and the like: the CLI's own
        return arguments[index + 1:] if argument == COMMAND else None
    return None


def _install_startup_hint() -> None:
    """Say what to do after the traceback of an import that fails while the CLI starts.

    Typer installs its own hook once the application runs, so this one only
    covers the imports before that.
    """
    previous = sys.excepthook

    def hook(exc_type, exc, traceback) -> None:
        previous(exc_type, exc, traceback)
        if sys.excepthook is hook and isinstance(exc, ImportError):
            try:
                sys.stderr.write(HINT + "\n")
            except Exception:
                pass

    sys.excepthook = hook


def run_if_invoked() -> None:
    arguments = cli_arguments()
    if arguments is None:
        return
    rest = doctor_arguments(arguments)
    if rest is None:
        _install_startup_hint()
        return
    from flocks.doctor import runner

    raise SystemExit(runner.main(rest))
