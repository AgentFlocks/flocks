"""``flocks doctor``: check, show the repair plan, ask once per batch, repair, check again."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence, TextIO

from flocks.doctor import fixes
from flocks.doctor.checks import run_checks
from flocks.doctor.environment import build_context, managed_install_to_ask, upgrade_in_progress
from flocks.doctor.model import (
    FAIL,
    OK,
    OPERATION_WORDS,
    SKIP,
    WARN,
    Batch,
    Context,
    Finding,
    FixError,
    HandoffStarted,
    home_relative,
)

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_USAGE = 2
EXIT_UPGRADE_UNDER_WAY = 3  # --upgrade-gate: repair_script.GATE_BLOCKED
EXIT_INTERRUPTED = 130
TITLE_COLUMNS = 12
# Operations of one batch shown before the rest is counted; --verbose shows all.
SHOWN_OPERATIONS = 12

# Handed to this process and not to what it runs: the model's key, what the enterprise core
# passed.  Out of the environment for the run, put back after it.
_HELD = ("FLOCKS_DOCTOR_FROM_CORE", "FLOCKS_DOCTOR_FINDINGS", "FLOCKS_DOCTOR_FACTS", "FLOCKS_DOCTOR_EXTRA_ROOTS",
         "FLOCKS_DOCTOR_CORE_CHANNEL",
         "FLOCKS_DOCTOR_MODEL", "FLOCKS_DOCTOR_BASE_URL", "FLOCKS_DOCTOR_API_KEY", "FLOCKS_DOCTOR_API")

_MARKS = {OK: "✓", WARN: "!", FAIL: "✗", SKIP: "-"}
_PLAIN_MARKS = {OK: "[ok]", WARN: "[!!]", FAIL: "[xx]", SKIP: "[--]"}


class _Output:
    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        encoding = getattr(stream, "encoding", None) or "utf-8"
        try:
            "✓✗→".encode(encoding)
            self.marks, self.arrow = _MARKS, "→"
        except (UnicodeError, LookupError):
            # A console that cannot print the marks gets ones it can.
            self.marks, self.arrow = _PLAIN_MARKS, "->"

    def line(self, text: str = "") -> None:
        try:
            self._stream.write(text + "\n")
        except UnicodeError:
            encoding = getattr(self._stream, "encoding", None) or "ascii"
            self._stream.write(text.encode(encoding, "replace").decode(encoding) + "\n")
        self._stream.flush()


def _columns(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def _pad(text: str, columns: int) -> str:
    return text + " " * max(columns - _columns(text), 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flocks doctor",
        description=(
            "检查这份 Flocks 的安装和升级有没有问题，服务没启动、依赖不全时也能用。"
            "检查不改安装、配置和数据（只会照常用到临时目录：Python 导入时试写一次，uv 留一个空的环境锁）；"
            "要改动的修复按批列出来，每批确认一次再执行。"
        ),
        add_help=False,
        allow_abbrev=False,  # --y is no --yes
    )
    parser.add_argument("-h", "--help", action="help", help="显示这段说明")
    parser.add_argument("--check", action="store_true", help="只检查并列出修复计划，不执行任何修复")
    parser.add_argument("-y", "--yes", action="store_true", help="所有批次都同意，不再逐批确认（给脚本用）")
    parser.add_argument("-v", "--verbose", action="store_true", help="每一批要做的操作全部列出来")
    parser.add_argument("--json", action="store_true", help="用 JSON 输出检查结果和修复计划（只检查）")
    parser.add_argument("--ai", action="store_true",
                        help="规则查完后让模型接着查（用这份安装配好的默认模型），规则认不出的问题也能查；"
                             "模型要改东西时写成一键修复脚本（存在日志目录），脚本每一批改动前停下来确认一次；"
                             "和 --check 一起用、或不在终端里时只写脚本不运行")
    parser.add_argument("--problem", default="", metavar="现象", help="遇到的现象，给模型看（和 --ai 一起用）")
    parser.add_argument("--no-ai", action="store_true", help="规则修不了时也不问要不要让模型接着查（给脚本用）")
    parser.add_argument("--ai-session", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--only", default="", help=argparse.SUPPRESS)
    # What a repair script asks before each batch: exit 3 and why while an upgrade is under way.
    parser.add_argument("--upgrade-gate", action="store_true", help=argparse.SUPPRESS)
    # The enterprise core's: a plan the model's session handed it (JSON on stdin) as a script on disk.
    parser.add_argument("--render-repair-script", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: Optional[Sequence[str]] = None, *, stdin: Optional[TextIO] = None, stdout: Optional[TextIO] = None) -> int:
    parser = build_parser()
    try:
        options = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else EXIT_USAGE
    stdin = stdin if stdin is not None else sys.stdin
    out = _Output(stdout if stdout is not None else sys.stdout)
    progress = _Progress()
    held = {key: os.environ.pop(key) for key in _HELD if key in os.environ}
    try:
        return _run(options, stdin, out, progress, held)
    except KeyboardInterrupt:
        out.line()
        if progress.current is not None:
            context, batch = progress.current
            _journal(context, [(batch, "中断")])
            out.line(f"已中断：「{batch.title}」这一批可能只做了一部分，再运行一次 flocks doctor 看现在的状态。")
        elif progress.done:
            out.line(f"已中断：前面执行过的 {progress.done} 批记在 doctor.log 里，后面的没有执行。")
        else:
            out.line("已中断，没有改动。")
        return EXIT_INTERRUPTED
    except Exception as error:  # a fault of the doctor itself: say so plainly, keep the trace for support
        out.line(f"flocks doctor 自己出错了：{type(error).__name__}: {error}")
        import traceback

        out.line("".join(traceback.format_exception(type(error), error, error.__traceback__)).rstrip())
        return EXIT_PROBLEMS
    finally:
        os.environ.update(held)


class _HandedOff(Exception):
    """A batch goes on in a helper once this process has exited (Windows)."""


class _Progress:
    """Where a run is, for the message after Ctrl-C."""

    def __init__(self) -> None:
        self.current: Optional[tuple[Context, Batch]] = None
        self.done = 0


@dataclass
class _RuleResult:
    code: int
    findings: list
    failed: set
    interactive: bool
    executed: frozenset = frozenset()  # batches that ran to the end
    quit: bool = False  # the person answered q: the run ends here
    planned: frozenset = frozenset()  # the batches the first checks planned


def _run(options: argparse.Namespace, stdin: TextIO, out: _Output, progress: _Progress, held: dict) -> int:
    if options.json and (options.ai or options.ai_session):
        out.line("--json 只输出规则检查的结果，不能和 --ai 一起用")
        return EXIT_USAGE
    if options.render_repair_script:
        return _render_for_core(stdin, out)
    context = build_context(verbose=options.verbose)
    if options.upgrade_gate:
        if context.upgrade_in_progress:
            out.line(context.upgrade_in_progress)
            return EXIT_UPGRADE_UNDER_WAY
        return EXIT_OK
    interactive = bool(getattr(stdin, "isatty", lambda: False)())
    if options.ai_session:
        # The enterprise core ran its own checks and hands the model part over.
        if held.get("FLOCKS_DOCTOR_FROM_CORE") != "1":
            out.line("--ai-session 只给企业版核心用：运行 flocks doctor --ai")
            return EXIT_USAGE
        try:
            findings = json.loads(held.get("FLOCKS_DOCTOR_FINDINGS") or "[]")
        except ValueError:
            findings = []
        roots = [root for root in held.get("FLOCKS_DOCTOR_EXTRA_ROOTS", "").split(os.pathsep) if root]
        base = _RuleResult(EXIT_PROBLEMS if any(item.get("status") == FAIL for item in findings) else EXIT_OK,
                           [], set(), interactive)
        from flocks.doctor import ai

        # Handed down when the core runs the model's repair scripts itself.  Used only at a
        # terminal and without --check: the core takes any character device (/dev/null) for one.
        core = ai.CoreChannel.from_environment(held["FLOCKS_DOCTOR_CORE_CHANNEL"]) \
            if held.get("FLOCKS_DOCTOR_CORE_CHANNEL") and interactive and not options.check else None
        return _model_phase(options, stdin, out, context, base, held, findings_json=findings, extra_roots=roots,
                            managed=True, core=core)
    # A batch named with --only is this copy's own, whoever else is on the machine.
    other = managed_install_to_ask(context) if not options.only else None
    if other is not None:
        return _hand_over(options, out, context, other, interactive, held)
    if context.deploy_mode == "managed":
        if options.json:
            out.line(json.dumps({"deploy_mode": "managed", "findings": []}, ensure_ascii=False))
            return EXIT_OK
        marker = home_relative(context.config_dir / "deployment.json")
        out.line("这台机器是受管安装（企业版）：程序、服务和数据库由企业版核心管理，这里不检查也不修。")
        out.line("用企业版自带的 flocks doctor（要模型帮忙查加 --ai）；核心版本较旧、还没有这个命令时，用 flocks status 和 flocks logs。")
        out.line("flocks 命令被换成了这一份、找不到企业版的：重新运行一次企业版安装包，同一个版本也行，它会把命令接回去。")
        out.line(f"企业版已经卸载、只想用这一份的：{marker} 是它留下的标记，把这个文件改个名再启动。")
        return EXIT_OK
    try:
        result = _rules(options, stdin, out, progress, context, interactive)
    except _HandedOff:
        return EXIT_OK
    if options.only and not options.check and not options.json:
        # A repair script runs one batch with --only: its exit code says whether that batch
        # did what it is for, not whether anything else is still wrong.
        wanted = {item for item in options.only.split(",") if item}
        if not wanted & result.planned:
            out.line(f"要执行的修复批次（{options.only}）现在不需要：检查没有发现它要修的问题。")
        result.code = EXIT_OK if (wanted & result.planned) <= result.executed else EXIT_PROBLEMS
    if options.json or options.no_ai or result.quit:
        return result.code
    return _model_phase(options, stdin, out, context, result, held)


_CMD_SYNTAX = str.maketrans({**{ch: chr(ord(ch) + 0xFEE0) for ch in '"%!&|<>^'}, "\r": " ", "\n": " "})


def _hand_over(options: argparse.Namespace, out: _Output, context: Context, other, interactive: bool, held: dict) -> int:
    """Let the managed install's own doctor answer, with what was asked of this one."""
    command = [*other.command, "doctor"]
    for name in ("check", "yes", "verbose", "json", "ai", "no_ai"):
        if getattr(options, name):
            command.append("--" + name.replace("_", "-"))
    if options.problem:
        # cmd.exe reads a batch file's arguments once more, quotes or not: what it acts on goes in as
        # its full-width twin, which a person and a model read the same.
        batch = command[0].lower().endswith((".cmd", ".bat"))
        command += ["--problem", options.problem.translate(_CMD_SYNTAX) if batch else options.problem]
    # The machine's install is root's; one declared in a runtime root is this account's own.
    if hasattr(os, "geteuid") and os.geteuid() != 0 and other.machine:
        sudo = shutil.which("sudo")
        if options.json:
            out.line(json.dumps({
                "deploy_mode": context.deploy_mode, "findings": [], "managed_install": other.install_root,
                "error": f"检查要 root，没有查。以 root 运行：{shlex.join(command)}",
            }, ensure_ascii=False))
            return EXIT_PROBLEMS
        # The packaged command (packaging/linux/installer/flocks-cli-wrapper.sh) came here from root,
        # as a service account that has no password to give sudo.
        if sudo is None or not interactive or os.environ.get("FLOCKS_RUN_BY_ROOT"):
            out.line(f"这台机器的 Flocks 是受管安装（{other.install_root}），检查要 root。在终端里以 root 运行：")
            out.line(f"  {shlex.join(command)}")
            return EXIT_PROBLEMS
        command = [sudo, "--", *command]
    if not options.json:
        out.line(f"这台机器的 Flocks 是受管安装（{other.install_root}），交给它自己的 doctor 检查"
                 + ("（要 root，下面可能会问你的登录密码）。" if command[0].endswith("/sudo") else "。"))
        if context.deploy_mode != "managed":
            out.line("要检查的是这一份、两份本来就打算一起用的：设 FLOCKS_ALLOW_BESIDE_MANAGED=1 再运行。")
        out.line()
    return _run_in_place(command, {**os.environ, **held})


def _run_in_place(command: list[str], environ: dict) -> int:
    """Run *command* on this terminal in place of this process; its exit code is this one's."""
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        if sys.platform != "win32":
            os.execve(command[0], command, environ)
        return subprocess.call(command, env=environ)  # Windows has no exec that keeps the console
    except OSError as error:
        raise RuntimeError(f"没能运行 {command[0]}：{error}") from error


def _render_for_core(stdin: TextIO, out: _Output) -> int:
    """Write the script for the enterprise core, as root, out of the plan a model session handed it.

    The plan is built again from the model's own arguments, with every refusal the session
    applied: the session runs as the service account, the core as root, and only the plan
    crosses.  The script is all this module's own text but for what the model wrote, which
    goes only into comments, quoted strings shown before a batch and the batches' commands."""
    from types import SimpleNamespace

    from flocks.doctor import ai, repair_script

    try:
        request = json.loads(stdin.read())
        arguments, known = request["arguments"], {str(batch) for batch in request.get("rule_batches") or []}
        core = tuple(str(part) for part in request["core"])
        target = SimpleNamespace(install_root=Path(request["install_root"]), python=Path(request["python"]),
                                 log_dir=Path(request["dir"]))
        if not isinstance(arguments, dict) or not core:
            raise ValueError("arguments, core")
    except (ValueError, KeyError, TypeError) as error:
        out.line(json.dumps({"error": f"请求不对：{error}"}, ensure_ascii=False))
        return EXIT_USAGE
    try:
        plan = ai.build_plan(arguments, ai.mask(str(request.get("problem") or "")),
                             lambda batch, explain: ai.rule_step(
                                 batch, explain, known, lambda rule: repair_script.rule_batch_command("", rule, core)))
        prefix = str(request.get("run_prefix") or "")
        path = repair_script.write(plan, target, core=core, directory=target.log_dir, run_prefix=prefix)
    except (ai.ToolRefused, OSError) as error:
        out.line(json.dumps({"error": str(error)}, ensure_ascii=False))
        return EXIT_PROBLEMS
    out.line(json.dumps({"path": str(path), "run": repair_script.run_hint(path, prefix)}, ensure_ascii=False))
    return EXIT_OK


def _core_checks(core, fallback: list) -> list:
    """The core's checks again, as JSON findings; *fallback* when it cannot answer."""
    try:
        findings = core.request({"type": "checks"}).get("findings")
    except (OSError, ValueError):
        return fallback
    return findings if isinstance(findings, list) else fallback


def _findings_json(findings: list) -> list:
    return [
        {"check": finding.check, "title": finding.title, "status": finding.status, "summary": finding.summary,
         "details": finding.details, "hint": finding.hint,
         "batch": finding.batch.id if finding.batch is not None else None}
        for finding in findings
    ]


def _read_answer(stdin: TextIO) -> str:
    try:
        return stdin.readline().strip()
    except (OSError, ValueError):
        return ""


def _model_phase(options: argparse.Namespace, stdin: TextIO, out: _Output, context: Context, result: _RuleResult,
                 held: dict, *, findings_json: Optional[list] = None, extra_roots: Optional[list] = None,
                 managed: bool = False, core=None) -> int:
    """Hand what the rules could not settle to the installation's own model, when asked or agreed to."""
    from flocks.doctor import ai, llm

    interactive = result.interactive
    if not options.ai and not options.ai_session:
        # Offered at a terminal only, for failures the rules have no working repair for.
        unhandled = [
            finding for finding in result.findings
            if finding.status == FAIL and (finding.batch is None or finding.batch.blocked
                                           or finding.batch.id in result.failed or finding.batch.id in result.executed)
        ]
        if not unhandled or not interactive or options.check:
            return result.code
        out.line()
        out.line(f"还有 {len(unhandled)} 处规则修不了：{'、'.join(finding.title for finding in unhandled)}。"
                 "要不要让模型接着查？ y 查 / n 不查（直接回车是不查）")
        if _read_answer(stdin).lower() not in ("y", "yes"):
            return result.code
    try:
        endpoint = llm.resolve_endpoint(context.config_dir, environ={**os.environ, **held})
    except llm.ModelUnavailable as unavailable:
        out.line()
        out.line(f"没法让模型来查：{unavailable}")
        return result.code
    from flocks.doctor import evidence

    try:
        facts = json.loads(held.get("FLOCKS_DOCTOR_FACTS") or "null") if managed else None
    except ValueError:
        facts = None
    facts = facts if isinstance(facts, dict) else None
    try:
        digest = evidence.collect(context, facts)
    except Exception as error:  # the digest is a help, never a reason the model cannot look
        digest = evidence.Digest()
        digest.skipped.append(f"日志摘要没收集成：{type(error).__name__}: {error}")
    # The enterprise core's model part runs nothing itself: a batch run here would get past the
    # core's own gates (a switch left half done that a start would settle, among them).  The
    # core runs the scripts when it handed a channel down; without one it only diagnoses.
    diagnose_only = options.check or not interactive or (managed and core is None)
    out.line()
    out.line(f"模型：{endpoint.describe()}。会发过去的有：规则检查的结果，安装、升级、运行日志的摘要"
             f"（{len(digest.sources)} 处，按服务启动时跑的版本标好）；之后它要看的程序、配置、日志、运行记录里的文件，"
             "进程、端口、磁盘、Python 环境、服务单元这些诊断的输出，数据库的表结构和行数。"
             "数据目录里的文件只列名字不读内容，数据库表里的数据不发；密钥文件不读、密钥会遮掉。"
             + ("这里只诊断：它提出的改动会列在结论里，不在这里执行。" if managed and core is None
                else "这里只诊断：它要改东西时写成修复脚本存起来，不在这里运行。" if diagnose_only
                else "它要改东西时，由企业版核心写成一键修复脚本并运行，脚本每一批改动前停下来等你确认。" if managed
                else "它要改东西时写成一键修复脚本并运行，脚本每一批改动前停下来等你确认。"))
    for source in digest.sources:
        out.line(f"  · {source}")
    for source in dict.fromkeys(digest.skipped):
        out.line(f"  · 读不了，跳过：{source}")
    if interactive:
        out.line("继续？ y 继续 / n 不用了（直接回车是不用了）")
        if _read_answer(stdin).lower() not in ("y", "yes"):
            return result.code
    elif not options.yes:
        out.line("这里不是终端：加 --yes 同意把这些内容发给模型（只诊断，模型提出的改动不会执行）。")
        return result.code
    problem = options.problem
    if not problem and interactive:
        out.line("遇到了什么现象？一句话描述（直接回车：让模型按检查结果查）")
        problem = _read_answer(stdin)
    known_units = frozenset(str(source.get("unit")) for source in (facts or {}).get("logs") or []
                            if isinstance(source, dict) and source.get("unit"))
    settings = ai.Settings(
        problem=problem,
        diagnose_only=diagnose_only,
        findings=findings_json if findings_json is not None else _findings_json(result.findings),
        extra_roots=list(extra_roots or []),
        managed=managed,
        evidence=digest.text(),
        recheck=(None if core is None else (lambda: _core_checks(core, findings_json or []))) if managed
        else (lambda: _reload_dotenv() or _findings_json(run_checks(build_context()))),
        upgrade_gate=None if managed else (lambda: upgrade_in_progress(context)),  # managed: nothing runs
        known_units=known_units,
        private_paths=[str(path) for path in (facts or {}).get("private_paths") or [] if path],
        core=core,
    )
    session = ai.Session(context, endpoint, settings, out.line, stdin, interactive)
    out.line()
    outcome = session.run()
    out.line()
    if outcome.summary:
        out.line("模型的结论：")
        for line in outcome.summary.splitlines():
            out.line(f"  {line}")
    listed = [proposal for proposal in outcome.proposals if not proposal.get("script")]
    if listed:  # the enterprise core's: nothing written
        out.line("模型建议的改动（这次没有执行）：")
        for proposal in listed:
            out.line(f"  {proposal['title']}")
            for batch in proposal["batches"]:
                out.line(f"    {batch['title']}")
                for step in batch["steps"]:
                    out.line(f"      $ {step['command']}")
    for record in outcome.scripts:
        ran = record not in outcome.proposals
        out.line(f"修复脚本{'' if ran else '（这次没有运行）'}：{home_relative(record['script'])}")
        switches = "-Yes 全部同意，-DryRun 只列出来" if sys.platform == "win32" else "--yes 全部同意，--dry-run 只列出来"
        out.line(f"  {'再运行一次' if ran else '检查后运行'}：{record['run']}（每一批改动前会停下来问；{switches}）")
    if session.journal_written:
        out.line(f"排查过程记在 {home_relative(session.journal_path)}")
    code = result.code
    if outcome.changed and managed and outcome.findings is not None:  # the core's checks after its script
        code = EXIT_PROBLEMS if any(isinstance(item, dict) and item.get("status") == FAIL
                                    for item in outcome.findings) else EXIT_OK
    if outcome.changed and not managed:
        out.line()
        out.line("模型改动后再检查一遍：")
        _reload_dotenv()  # the batch may have changed the .env this process loaded at start
        after = run_checks(build_context(verbose=options.verbose))
        _print_findings(out, after)
        code = _exit_code(after)
    if not outcome.resolved:
        return EXIT_PROBLEMS
    return code


def _reload_dotenv() -> None:
    try:
        from flocks import startup_env

        startup_env.reload()
    except Exception:  # the check runs on what the environment holds
        pass
    for key in _HELD:  # a .env that sets one gives it to no check either; main puts back what it held
        os.environ.pop(key, None)


def _rules(options: argparse.Namespace, stdin: TextIO, out: _Output, progress: _Progress, context: Context,
           interactive: bool) -> _RuleResult:
    findings = run_checks(context)
    batches = _plan(findings)
    if options.json:
        out.line(json.dumps(_as_json(context, findings, batches), ensure_ascii=False, indent=2))
        return _RuleResult(_exit_code(findings), findings, set(), interactive)

    _print_header(out, context)
    _print_findings(out, findings)
    problems = [finding for finding in findings if finding.status in (WARN, FAIL)]
    if not problems:
        out.line()
        out.line("没有发现问题。")
        if not options.ai and interactive and not options.no_ai:
            out.line("还是不对劲？运行 flocks doctor --ai --problem \"看到的现象\"，让模型接着查。")
        return _RuleResult(EXIT_OK, findings, set(), interactive)
    out.line()
    failures = sum(1 for finding in problems if finding.status == FAIL)
    out.line(
        f"发现 {len(problems)} 处要留意" + (f"，其中 {failures} 处会影响使用" if failures else "")
        + (f"；可以修复的分成 {len(batches)} 批：" if batches else "；没有可以自动修复的，按上面的提示处理。")
    )
    if not batches:
        return _RuleResult(_exit_code(findings), findings, set(), interactive)
    planned = frozenset(batch.id for batch in batches)

    only = {item for item in options.only.split(",") if item}
    approve_all = options.yes
    executed: list[tuple[Batch, str]] = []
    failed: set[str] = set()
    asked = False
    quit_ = False
    for index, batch in enumerate(batches, 1):
        out.line()
        _print_batch(out, batch, index, len(batches), verbose=options.verbose)
        if options.check:
            continue
        if batch.blocked:
            continue
        if only and batch.id not in only:
            out.line("      这次不执行这一批。")
            continue
        if not approve_all:
            if not interactive:
                continue
            asked = True
            answer = _ask(out, stdin)
            if answer == "q":
                out.line("      已退出，后面的批次没有执行。")
                quit_ = True
                break
            if answer == "a":
                approve_all = True
            elif answer != "y":
                out.line("      跳过。")
                continue
        progress.current = (context, batch)
        try:
            batch.run(context, batch, lambda text: out.line(f"      {text}"))
        except HandoffStarted as handoff:
            out.line(f"      {handoff}")
            _journal(context, [(batch, "交给接手的进程继续")])
            raise _HandedOff() from handoff
        except FixError as error:
            out.line(f"      {out.marks[FAIL]} 没有完成：{error}")
            outcome = f"失败：{error}"
            failed.add(batch.id)
        except Exception as error:  # a repair that breaks is reported, never a traceback over the plan
            out.line(f"      {out.marks[FAIL]} 没有完成：{type(error).__name__}: {error}")
            outcome = f"失败：{type(error).__name__}: {error}"
            failed.add(batch.id)
        else:
            out.line(f"      {out.marks[OK]} 完成")
            outcome = "完成"
        progress.current = None  # not in a finally: Ctrl-C has to find the batch it cut off
        progress.done += 1
        executed.append((batch, outcome))
        _journal(context, [(batch, outcome)])

    if options.check:
        out.line()
        out.line("只检查，没有改动。去掉 --check 运行可以逐批确认后修复。")
        return _RuleResult(_exit_code(findings), findings, failed, interactive, planned=planned)
    if not executed:
        out.line()
        if not interactive and not approve_all and any(not batch.blocked for batch in batches):
            out.line("没有改动：这里不是终端，没法逐批确认。在终端里运行，或者加 --yes 全部同意。")
        elif asked or all(batch.blocked for batch in batches):
            out.line("没有改动。")
        return _RuleResult(_exit_code(findings), findings, failed, interactive, quit=quit_, planned=planned)

    out.line()
    out.line("修复后再检查一遍：")
    after = run_checks(build_context(verbose=options.verbose))
    _print_findings(out, after)
    remaining = [finding for finding in after if finding.status in (WARN, FAIL)]
    out.line()
    if not remaining:
        out.line("现在没有问题了。")
    elif _plan(after):
        out.line("还有可以修复的，再运行一次 flocks doctor。")
    else:
        out.line("剩下的按上面的提示处理。")
    done = frozenset(batch.id for batch, outcome in executed if outcome == "完成")
    if any(batch.id in failed for batch in _plan(after)):
        return _RuleResult(EXIT_PROBLEMS, after, failed, interactive, done, quit_, planned)  # a repair that did not work and is still needed
    return _RuleResult(_exit_code(after), after, failed, interactive, done, quit_, planned)


def _exit_code(findings: list[Finding]) -> int:
    return EXIT_PROBLEMS if any(finding.status == FAIL for finding in findings) else EXIT_OK


def _plan(findings: list[Finding]) -> list[Batch]:
    batches: dict[str, Batch] = {}
    for finding in findings:
        if finding.batch is not None and finding.status in (WARN, FAIL):
            batches.setdefault(finding.batch.id, finding.batch)
    return list(batches.values())


def _print_header(out: _Output, context: Context) -> None:
    words = {"source": "源码安装", "offline": "离线包安装", "docker": "容器部署"}
    out.line(
        f"Flocks 检查（{words.get(context.deploy_mode, context.deploy_mode)}，"
        f"程序 {home_relative(context.install_root)}，数据 {home_relative(context.flocks_root)}）"
    )
    out.line()


def _print_findings(out: _Output, findings: list[Finding]) -> None:
    indent = " " * (4 + TITLE_COLUMNS)
    for finding in findings:
        out.line(f"  {out.marks[finding.status]} {_pad(finding.title, TITLE_COLUMNS)}{finding.summary}")
        for detail in finding.details:
            if detail != finding.summary:
                out.line(f"{indent}{detail}")
        if finding.hint and finding.status != OK:
            out.line(f"{indent}{out.arrow} {finding.hint}")


def _print_batch(out: _Output, batch: Batch, index: int, total: int, *, verbose: bool) -> None:
    out.line(f"[{index}/{total}] {batch.title}")
    out.line(f"      {batch.summary}")
    notes = []
    if batch.needs_network:
        notes.append("要联网")
    if batch.estimate:
        notes.append(batch.estimate)
    if batch.stops_service:
        notes.append("会先停掉服务")
    elif batch.needs_service_stopped:
        notes.append("服务要先停着")
    notes.append("可以撤回" if batch.reversible else "不能撤回")
    out.line(f"      （{'，'.join(notes)}）")
    shown = batch.operations if verbose else batch.operations[:SHOWN_OPERATIONS]
    for operation in shown:
        line = f"        {_pad(OPERATION_WORDS.get(operation.kind, operation.kind), 8)}{operation.target}"
        if operation.destination and "\n" not in operation.destination:
            line += f" {out.arrow} {operation.destination}"
        if operation.detail:
            line += f"    {operation.detail}"
        out.line(line)
    hidden = len(batch.operations) - len(shown)
    if hidden > 0:
        out.line(f"        … 另有 {hidden} 项，这一批会一起处理（加 --verbose 全部列出）")
    if batch.blocked:
        out.line(f"      现在不能执行：{batch.blocked}")


def _ask(out: _Output, stdin: TextIO) -> str:
    """One answer for the whole batch: ``y``, ``n``, ``a`` (this and the rest) or ``q``."""
    while True:
        out.line("      执行这一批？ y 执行 / n 跳过 / a 这批和后面的都执行 / q 退出（直接回车是跳过）")
        try:
            answer = stdin.readline()
        except (OSError, ValueError):
            return "n"
        if answer == "":  # end of input
            return "n"
        answer = answer.strip().lower()
        if answer in ("", "n", "no"):
            return "n"
        if answer in ("y", "yes"):
            return "y"
        if answer in ("a", "all"):
            return "a"
        if answer in ("q", "quit"):
            return "q"


def _journal(context: Context, executed: list[tuple[Batch, str]]) -> None:
    lines = []
    for batch, outcome in executed:
        lines.append(f"batch={batch.id} title={batch.title} outcome={outcome}")
        for operation in batch.operations:
            target = operation.target + (f" -> {operation.destination}" if operation.destination and "\n" not in operation.destination else "")
            lines.append(f"  {operation.kind} {target}")
    if lines:
        fixes.append_journal(context, lines)


def _as_json(context: Context, findings: list[Finding], batches: list[Batch]) -> dict:
    service = context.service
    return {
        "deploy_mode": context.deploy_mode,
        "install_root": str(context.install_root),
        "flocks_root": str(context.flocks_root),
        "service_running": service.running if service is not None else None,
        "upgrade_in_progress": bool(context.upgrade_in_progress),
        "findings": [
            {
                "check": finding.check,
                "title": finding.title,
                "status": finding.status,
                "summary": finding.summary,
                "details": finding.details,
                "hint": finding.hint,
                "batch": finding.batch.id if finding.batch is not None else None,
            }
            for finding in findings
        ],
        "batches": [
            {
                "id": batch.id,
                "title": batch.title,
                "summary": batch.summary,
                "reversible": batch.reversible,
                "needs_service_stopped": batch.needs_service_stopped,
                "stops_service": batch.stops_service,
                "needs_network": batch.needs_network,
                "blocked": batch.blocked,
                "operations": [
                    {"kind": operation.kind, "target": operation.target, "detail": operation.detail,
                     "destination": operation.destination}
                    for operation in batch.operations
                ],
            }
            for batch in batches
        ],
    }
