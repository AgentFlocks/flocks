"""``flocks doctor`` as the CLI lists it.

The command itself lives in :mod:`flocks.doctor` and normally runs before this
module is ever imported (``flocks/doctor/bootstrap.py``), so that it works on
an environment the rest of the CLI cannot start in.  This wrapper is what
``flocks --help`` shows and what runs when the command is reached through the
application instead.
"""

from __future__ import annotations

import typer


def doctor_command(
    check: bool = typer.Option(False, "--check", help="只检查并列出修复计划，不执行任何修复"),
    yes: bool = typer.Option(False, "--yes", "-y", help="所有批次都同意，不再逐批确认（给脚本用）"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="每一批要做的操作全部列出来"),
    json_output: bool = typer.Option(False, "--json", help="用 JSON 输出检查结果和修复计划（只检查）"),
    ai: bool = typer.Option(False, "--ai", help="规则查完后让模型接着查（用配好的默认模型），要改的写成一键修复脚本，每批改动前确认"),
    problem: str = typer.Option("", "--problem", help="遇到的现象，给模型看（和 --ai 一起用）"),
    no_ai: bool = typer.Option(False, "--no-ai", help="规则修不了时也不问要不要让模型接着查"),
    only: str = typer.Option("", "--only", hidden=True),
) -> None:
    """检查安装和升级有没有问题（服务没启动、依赖不全时也能用）；修复按批确认后执行。"""
    from flocks.doctor import runner

    arguments = []
    if check:
        arguments.append("--check")
    if yes:
        arguments.append("--yes")
    if verbose:
        arguments.append("--verbose")
    if json_output:
        arguments.append("--json")
    if ai:
        arguments.append("--ai")
    if problem:
        arguments.extend(["--problem", problem])
    if no_ai:
        arguments.append("--no-ai")
    if only:
        arguments.extend(["--only", only])
    raise typer.Exit(runner.main(arguments))
