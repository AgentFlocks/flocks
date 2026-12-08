"""``sudo`` on an install another account owns.

``install.sh`` installs per account: the program in the account's directory, the
data in its ``~/.flocks``, the service run by that account. Under ``sudo`` that
account's ``flocks`` runs as root with ``HOME=/root``: ``restart`` brings up a
second service on root's own, empty data directory and clears the account's
running backend off the port as a leftover, ``status``/``logs`` look at root's
directory and report nothing running, ``update`` would write root-owned program
files into the account's directory. Under ``sudo -E`` root takes over the
account's data directory instead and leaves root-owned files there. These
commands refuse under ``sudo`` and say whose install it is.

Only ``sudo`` is refused: a root login or a unit that runs the install as root
on purpose has run that way all along, on root's own data. Containers are left
alone: there the image decides who owns what.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import typer

#: Exit status of a refused command (usage error, as for a bad argument).
REFUSAL_EXIT_CODE = 2


def foreign_install_owner() -> str | None:
    """The account owning this install when ``sudo`` runs it as root and that account is not root."""
    if sys.platform == "win32" or os.geteuid() != 0:
        return None
    if os.environ.get("SUDO_USER", "root") in ("", "root"):
        return None
    from flocks.updater.deploy import detect_deploy_mode

    if detect_deploy_mode() == "docker":
        return None
    from flocks.cli.service_manager import repo_root

    try:
        uid = repo_root().stat().st_uid
    except OSError:
        return None
    if uid == 0:
        return None
    try:
        import pwd

        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _command_line() -> str:
    """The command as typed, without ``sudo``: options kept, quoted for the shell."""
    invoked = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    cli = str(invoked.absolute()) if invoked is not None and invoked.name == "flocks" else "flocks"
    return shlex.join([cli, *sys.argv[1:]])


def foreign_install_message(command: str, owner: str) -> str:
    from flocks.cli.service_manager import repo_root

    if os.environ.get("SUDO_USER") == owner:
        how = f"不用 sudo，直接执行：{_command_line()}"
    else:
        how = f"请以 {owner} 身份执行：sudo -u {shlex.quote(owner)} -H {_command_line()}"
    return (
        f"[flocks] error: 这份 Flocks 装在 {owner} 账号下（{repo_root()}），服务和数据都是 {owner} 的。"
        f"用 sudo 执行 flocks {command} 是以 root 身份、用 root 自己的 ~/.flocks：会另起一份服务、"
        f"把 {owner} 正在运行的那份当残留进程清掉，带 sudo -E 时还会在 {owner} 的目录里留下 root 的文件。{how}"
    )


def refuse_root_on_foreign_install(command: str) -> None:
    """Exit with :data:`REFUSAL_EXIT_CODE` when sudo runs *command* on another account's install."""
    owner = foreign_install_owner()
    if owner is None:
        return
    typer.echo(foreign_install_message(command, owner), err=True)
    raise typer.Exit(REFUSAL_EXIT_CODE)


__all__ = [
    "REFUSAL_EXIT_CODE",
    "foreign_install_message",
    "foreign_install_owner",
    "refuse_root_on_foreign_install",
]
