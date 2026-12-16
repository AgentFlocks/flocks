"""The one-click repair script ``flocks doctor --ai`` writes out of the model's plan.

The model puts every change it wants into batches; the doctor turns them into a
script of the shell the system has (``sh`` on Linux and macOS, PowerShell on
Windows) and keeps it beside the logs, so it can be read, run later, run again
or handed to whoever may change the machine.  Run, the script

* lists every batch first, then goes through them in order;
* stops before each batch, shows all of it and asks once for the whole batch
  (``y`` run / ``n`` skip / ``a`` this one and the rest / ``q`` quit), never
  once per command;
* asks the doctor before each batch whether an upgrade is under way and runs
  nothing while one is;
* runs each step in its own shell in the program directory and stops at the
  first step that fails: what comes after it may count on it;
* writes all it printed to ``<name>.log`` and how each batch ended to
  ``<name>.status``, which the doctor reads back for the model;
* ends with ``flocks doctor --check`` (``--no-check`` leaves it out).

Nothing in the script is run without its batch approved but the doctor's own
read-only commands: the upgrade gate and the check at the end.

On an install the enterprise core manages, the core writes the script (as root,
out of the plan the model's session hands it) and runs it: the gate, the check
and the doctor's batches are then the core's (``flocks doctor ...``), whose
gates also hold the model's batches while a switch is left half done.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from flocks.doctor.model import Context, home_relative

NAME_PREFIX = "doctor-repair-"
# What `python -m flocks.doctor --upgrade-gate` exits with while an upgrade is under way.
GATE_BLOCKED = 3
# How the script ends, as its exit code says.
EXIT_FINISHED = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 3
EXIT_QUIT = 4

# sudo as a command word, by its name or by its path (/usr/bin/sudo).
SUDO = re.compile(r"(^|[\s;&|(`])(\S*/)?sudo\b")


@dataclass
class Step:
    explain: str
    command: str
    rule_batch: str = ""  # the doctor's own repair batch this step runs, by id


@dataclass
class ScriptBatch:
    title: str
    purpose: str
    reversible: bool
    steps: list[Step]

    @property
    def needs_root(self) -> bool:
        return any(SUDO.search(step.command) for step in self.steps)


@dataclass
class Plan:
    title: str
    cause: str
    problem: str
    batches: list[ScriptBatch]

    def record(self) -> dict:
        return {
            "title": self.title, "cause": self.cause,
            "batches": [{"title": batch.title, "purpose": batch.purpose, "reversible": batch.reversible,
                         "steps": [{"command": step.command, "explain": step.explain,
                                    **({"rule_batch": step.rule_batch} if step.rule_batch else {})}
                                   for step in batch.steps]}
                        for batch in self.batches],
        }


@dataclass
class Results:
    """What one run of a script left in its ``.status`` file."""

    batches: dict = field(default_factory=dict)  # index -> started, done, skipped, failed, blocked, quit, dry
    steps: list = field(default_factory=list)  # (batch, step, exit code)
    end: str = ""  # finished, failed, blocked, quit, interrupted; "" when it never got there

    @property
    def changed(self) -> bool:
        """A step ran: the machine may not be what it was, whatever the step's exit code."""
        return bool(self.steps)

    def count(self, state: str) -> int:
        return sum(1 for value in self.batches.values() if value == state)


def windows() -> bool:
    return sys.platform == "win32"


def rule_batch_command(python: Path | str, batch_id: str, core: tuple = ()) -> str:
    """The step that runs one of the doctor's own batches, as the script's shell writes it.

    *core* is the enterprise core's ``flocks`` command line, whose doctor runs the batch there."""
    if core:
        return _core_line(core, "doctor", "--only", batch_id, "--yes", "--no-ai")
    if windows():
        return f"& {_ps_quote(str(python))} -B -m flocks.doctor --only {batch_id} --yes --no-ai"
    return f"{_sh_quote(str(python))} -B -m flocks.doctor --only {batch_id} --yes --no-ai"


def _core_line(core: tuple, *arguments: str) -> str:
    return " ".join(_sh_quote(str(part)) for part in (*core, *arguments))


def run_command(path: Path, *extra: str) -> list[str]:
    """How the script is run, for the doctor and as the person is told to run it."""
    if windows():
        import shutil

        shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path), *extra]
    return ["/bin/sh", str(path), *extra]


def run_hint(path: Path, prefix: str = "") -> str:
    """The command a person types to run the script (*prefix*: ``sudo `` where root's)."""
    if windows():
        return f'powershell -NoProfile -ExecutionPolicy Bypass -File "{path}"'
    return f"{prefix}sh {_sh_quote(str(path))}"


def write(plan: Plan, context: Context, *, core: tuple = (), directory: Optional[Path] = None,
          run_prefix: str = "") -> Path:
    """The script on disk: in the log directory, or the temporary directory when that cannot be written.

    The enterprise core names its own *directory* (root's alone), with no fallback."""
    if core and windows():
        raise OSError("Windows 上没有企业版核心的修复脚本")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = ".ps1" if windows() else ".sh"
    text = render_powershell(plan, context) if windows() else render_posix(plan, context, core, run_prefix)
    # PowerShell 5 reads a script without a byte order mark in the system's code page.
    encoding = "utf-8-sig" if windows() else "utf-8"
    last: Optional[OSError] = None
    places = (directory,) if directory is not None else (context.log_dir, Path(tempfile.gettempdir()))
    for directory in places:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            for number in range(100):
                path = directory / f"{NAME_PREFIX}{stamp}{'' if number == 0 else f'-{number}'}{suffix}"
                try:
                    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
                except FileExistsError:
                    continue
                with os.fdopen(descriptor, "w", encoding=encoding, newline="\r\n" if windows() else "\n") as stream:
                    stream.write(text)
                return path
        except OSError as error:
            last = error
    raise OSError(f"修复脚本写不进 {'、'.join(home_relative(place) for place in places)}：{last}")


def companion(path: Path, kind: str) -> Path:
    """``<name>.log`` or ``<name>.status`` beside the script, as the script itself names them."""
    return path.with_suffix(f".{kind}")


def read_results(path: Path) -> Results:
    try:
        return parse_results(companion(path, "status").read_text(encoding="utf-8-sig", errors="replace"))
    except OSError:
        return Results()


def parse_results(text: str) -> Results:
    """A ``.status`` file's lines, as the script wrote them."""
    results = Results()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "batch" and parts[1].isdigit():
            results.batches[int(parts[1])] = parts[2]
        elif len(parts) == 4 and parts[0] == "step" and parts[1].isdigit() and parts[2].isdigit():
            try:
                results.steps.append((int(parts[1]), int(parts[2]), int(parts[3])))
            except ValueError:
                results.steps.append((int(parts[1]), int(parts[2]), -1))
        elif len(parts) == 2 and parts[0] == "end":
            results.end = parts[1]
    return results


# ------------------------------------------------------------------ #
# sh
# ------------------------------------------------------------------ #


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _comment(text: str, indent: str = "  ") -> list[str]:
    """*text* as comment lines: every line of it, so nothing the model wrote becomes code."""
    return [f"# {indent}{line}".rstrip() for line in text.strip().splitlines()] or [f"# {indent}（没有）"]


def _header(plan: Plan, context: Context, path_hint: str, options: list[str]) -> list[str]:
    out = _comment(f"Flocks 修复脚本：{plan.title}", "")
    out += _comment(f"flocks doctor --ai 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}，"
                    f"程序目录 {context.install_root}", "")
    out.append("# 遇到的现象：")
    out += _comment(plan.problem or "（没有描述）")
    out.append("# 查到的原因：")
    out += _comment(plan.cause or "（见各批的目的）")
    out += [
        "#",
        f"# 运行：{path_hint}",
        "#   一共 " + str(len(plan.batches)) + " 批改动，每一批执行前停下来，整批列出来问一次：",
        "#   y 执行 / n 跳过 / a 这批和后面的都执行 / q 退出（直接回车是跳过）",
        *[f"#   {option}" for option in options],
        "# 每一步在程序目录里单独起一个 shell 执行；有一步失败就停下，后面的批次不再执行。",
        "# 升级正在进行时什么都不执行。所有输出记在同名的 .log，各批的结果记在同名的 .status。",
    ]
    return out


def _sh_say(text: str) -> str:
    return f"  say {_sh_quote(text)}"


def _batch_lines(batch: ScriptBatch, index: int, total: int) -> list[str]:
    """What a batch shows before it asks, the same in both shells."""
    notes = []
    if batch.needs_root:
        notes.append("要管理员权限，sudo 会要你输入密码")
    if any(step.rule_batch for step in batch.steps):
        notes.append("含 doctor 自己的修复批次")
    notes.append("可以撤回" if batch.reversible else "不能撤回")
    lines = ["", f"[{index}/{total}] {batch.title}"]
    if batch.purpose:
        lines += [f"      {line}" for line in batch.purpose.strip().splitlines()]
    lines.append(f"      （{'，'.join(notes)}）")
    for number, step in enumerate(batch.steps, 1):
        lines.append(f"        {number}. {step.explain or '（没有说明）'}")
        for command_line in step.command.splitlines() or [""]:
            lines.append(f"           $ {command_line}")
    return lines


_SH_FUNCTIONS = r"""
BASE=${0%.sh}
LOG="$BASE.log"
STATUS="$BASE.status"
YES=0
DRY=0
CHECK=1
for arg in "$@"; do
  case "$arg" in
    -y|--yes) YES=1 ;;
    -n|--dry-run) DRY=1 ;;
    --no-check) CHECK=0 ;;
    -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) printf '%s\n' "不认识的参数：${arg}（--help 看用法）" >&2; exit 2 ;;
  esac
done
[ -x "$PY" ] || PY=$(command -v python3 2>/dev/null || printf '%s' python3)
: >> "$LOG" 2>/dev/null || LOG=/dev/null
: > "$STATUS" 2>/dev/null || STATUS=/dev/null
RC=$(mktemp "${TMPDIR:-/tmp}/doctor-repair-rc.XXXXXX" 2>/dev/null) || RC="$BASE.rc"

say() { printf '%s\n' "$1"; printf '%s\n' "$1" >> "$LOG" 2>/dev/null; }
note() { printf '%s\n' "$*" >> "$STATUS" 2>/dev/null; }
trap 'rm -f "$RC"' EXIT
trap 'note "end interrupted"; say "已中断：正在执行的这一批可能只做了一部分，再运行 flocks doctor 看现在的状态。"; exit 130' INT TERM

ask() {
  while :; do
    printf '%s\n' "      执行这一批？ y 执行 / n 跳过 / a 这批和后面的都执行 / q 退出（直接回车是跳过）"
    if ! IFS= read -r ANSWER; then
      say "      读不到回答（不在终端里运行？）：跳过这一批；要全部同意就加 --yes"
      ANSWER=n
      return
    fi
    ANSWER=$(printf '%s' "$ANSWER" | tr -d ' \t\r' | tr 'A-Z' 'a-z')
    case "$ANSWER" in
      ""|n|no) ANSWER=n; return ;;
      y|yes) ANSWER=y; return ;;
      a|all) ANSWER=a; return ;;
      q|quit) ANSWER=q; return ;;
    esac
  done
}

gate() {  # index
  reason=$("gate_$1" 2>&1 </dev/null)
  code=$?
  if [ "$code" -eq 0 ]; then return 0; fi
  if [ "$code" -eq 3 ]; then
    say "      现在不能执行：${reason}"
    return 1
  fi
  say "      没法确认有没有升级在进行（检查升级的命令退出码 ${code}），这一批没有执行：${reason}"
  return 1
}

step() {  # batch, step, command
  say "      [${2}] \$ ${3}"
  { sh -c "$3" </dev/null 2>&1; printf '%s\n' "$?" > "$RC"; } | tee -a "$LOG"
  code=$(cat "$RC" 2>/dev/null)
  code=${code:-1}
  note "step $1 $2 $code"
  if [ "$code" -ne 0 ]; then
    say "      ✗ 第 ${2} 步失败（退出码 ${code}），这一批后面的步骤没有执行"
    return 1
  fi
  return 0
}

run_batch() {  # index
  "show_$1"
  if [ "$DRY" = 1 ]; then note "batch $1 dry"; return 0; fi
  if [ "$YES" != 1 ]; then
    ask
    case "$ANSWER" in
      q) say "      已退出，后面的批次没有执行。"; note "batch $1 quit"; return 4 ;;
      n) say "      跳过。"; note "batch $1 skipped"; return 0 ;;
      a) YES=1 ;;
    esac
  fi
  if ! gate "$1"; then note "batch $1 blocked"; return 3; fi
  note "batch $1 started"
  if "steps_$1"; then
    say "      ✓ 这一批执行完了"
    note "batch $1 done"
    return 0
  fi
  note "batch $1 failed"
  return 1
}
""".strip("\n")


def render_posix(plan: Plan, context: Context, core: tuple = (), run_prefix: str = "") -> str:
    total = len(plan.batches)
    out = ["#!/bin/sh"]
    out += _header(plan, context, f"{run_prefix}sh <这个文件> [选项]", [
        "--yes       所有批次都同意，不再逐批确认",
        "--dry-run   只列出要做的，不执行",
        "--no-check  最后不跑 flocks doctor --check 复查",
    ])
    out += ["", "set -u", f"ROOT={_sh_quote(str(context.install_root))}", f"PY={_sh_quote(str(context.python))}",
            _SH_FUNCTIONS, ""]
    # The doctor's read-only commands: the core's on an install it manages.
    if core:
        out.append(f"check_run() {{ {_core_line(core, 'doctor', '--check', '--no-ai')}; }}")
    else:
        out.append('check_run() { "$PY" -B -m flocks.doctor --check --no-ai; }')
    out.append("")
    for index, batch in enumerate(plan.batches, 1):
        rules = [step.rule_batch for step in batch.steps if step.rule_batch]
        if not core:
            out.append(f'gate_{index}() {{ "$PY" -B -m flocks.doctor --upgrade-gate; }}')
        elif len(rules) == len(batch.steps):
            # The core's own batches only: they wait for an upgrade, the rest of their gates is theirs.
            out.append(f"gate_{index}() {{ {_core_line(core, 'doctor', '--upgrade-gate', '--only', ','.join(rules))}; }}")
        else:
            out.append(f"gate_{index}() {{ {_core_line(core, 'doctor', '--upgrade-gate')}; }}")
        out.append(f"show_{index}() {{")
        out += [_sh_say(line) for line in _batch_lines(batch, index, total)]
        out.append("}")
        out.append(f"steps_{index}() {{")
        for number, step in enumerate(batch.steps, 1):
            out.append(f"  step {index} {number} {_sh_quote(step.command)} || return 1")
        out.append("}")
        out.append("")
    out += [
        'cd "$ROOT" || { say "进不去程序目录 ${ROOT}"; note "end failed"; exit 1; }',
        'printf \'%s\\n\' "" "==== $(date \'+%Y-%m-%d %H:%M:%S\') 开始运行 ${0} ====" >> "$LOG" 2>/dev/null',
        _sh_say(f"Flocks 修复脚本：{plan.title}").strip(),
        _sh_say(f"一共 {total} 批：").strip(),
        *[_sh_say(f"  {index}. {batch.title}").strip() for index, batch in enumerate(plan.batches, 1)],
        "END=finished",
        'if [ "$DRY" = 1 ]; then say "（--dry-run：只列出来，不执行）"; END=dry; fi',
        f"for i in {' '.join(str(index) for index in range(1, total + 1))}; do",
        '  run_batch "$i"',
        "  case $? in",
        '    1) say ""; say "后面的批次不再执行：先看上面的报错（完整输出在 ${LOG}）。"; END=failed; break ;;',
        "    3) END=blocked; break ;;",
        "    4) END=quit; break ;;",
        "  esac",
        "done",
        'if [ "$CHECK" = 1 ] && [ "$DRY" != 1 ] && [ "$END" != quit ] && [ "$END" != blocked ]; then',
        '  say ""',
        '  say "复查（flocks doctor --check）："',
        '  check_run </dev/null 2>&1 | tee -a "$LOG"',
        "fi",
        'note "end $END"',
        'case $END in',
        f"  finished|dry) exit {EXIT_FINISHED} ;;",
        f"  failed) exit {EXIT_FAILED} ;;",
        f"  blocked) exit {EXIT_BLOCKED} ;;",
        f"  *) exit {EXIT_QUIT} ;;",
        "esac",
        "",
    ]
    return "\n".join(out)


# ------------------------------------------------------------------ #
# PowerShell
# ------------------------------------------------------------------ #


def _ps_quote(value: str) -> str:
    # PowerShell ends a single-quoted string at any of these, the typographic ones too.
    return "'" + re.sub("['\u2018\u2019\u201a\u201b]", lambda quote: quote.group(0) * 2, value) + "'"


_PS_FUNCTIONS = r"""
$ErrorActionPreference = 'Continue'
if ($Help) {
  foreach ($line in (Get-Content -LiteralPath $PSCommandPath -Encoding UTF8 | Select-Object -Skip 1)) {
    if ($line -notlike '#*') { break }
    Write-Host ($line -replace '^# ?', '')
  }
  exit 0
}
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
$Base = $PSCommandPath.Substring(0, $PSCommandPath.Length - 4)
$Log = "$Base.log"
$Status = "$Base.status"
$Shell = if (Get-Command pwsh -ErrorAction SilentlyContinue) { 'pwsh' } else { 'powershell' }
if (-not (Test-Path -LiteralPath $Py)) { $Py = 'python' }
try { Add-Content -LiteralPath $Log -Value '' -Encoding UTF8 -ErrorAction Stop } catch { $Log = $null }
try { [IO.File]::WriteAllText($Status, '') } catch { $Status = $null }
$script:YesAll = [bool]$Yes

function Say([string]$Text) {
  Write-Host $Text
  if ($Log) { Add-Content -LiteralPath $Log -Value $Text -Encoding UTF8 -ErrorAction SilentlyContinue }
}
function Note([string]$Text) {
  if ($Status) { Add-Content -LiteralPath $Status -Value $Text -Encoding UTF8 -ErrorAction SilentlyContinue }
}

function Ask {
  while ($true) {
    Write-Host '      执行这一批？ y 执行 / n 跳过 / a 这批和后面的都执行 / q 退出（直接回车是跳过）'
    $answer = [Console]::In.ReadLine()
    if ($null -eq $answer) {
      Say '      读不到回答（不在终端里运行？）：跳过这一批；要全部同意就加 -Yes'
      return 'n'
    }
    $answer = $answer.Trim().ToLowerInvariant()
    if ($answer -eq '' -or $answer -eq 'n' -or $answer -eq 'no') { return 'n' }
    if ($answer -eq 'y' -or $answer -eq 'yes') { return 'y' }
    if ($answer -eq 'a' -or $answer -eq 'all') { return 'a' }
    if ($answer -eq 'q' -or $answer -eq 'quit') { return 'q' }
  }
}

function Gate {
  $code = -1
  $reason = ''
  try {
    $reason = (& $Py -B -m flocks.doctor --upgrade-gate 2>&1 | Out-String).Trim()
    $code = $LASTEXITCODE
  } catch { $reason = "$_" }
  if ($code -eq 0) { return $true }
  if ($code -eq 3) { Say "      现在不能执行：$($reason)"; return $false }
  Say "      没法确认有没有升级在进行（$($Py) -m flocks.doctor 退出码 $($code)），这一批没有执行：$($reason)"
  return $false
}

function Step([int]$Batch, [int]$Number, [string]$Command) {
  Say "      [$($Number)] `$ $($Command)"
  $code = -1
  try {
    $global:LASTEXITCODE = 0
    & $Shell -NoProfile -NonInteractive -Command $Command 2>&1 | ForEach-Object {
      $line = "$_"
      Write-Host $line
      if ($Log) { Add-Content -LiteralPath $Log -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue }
    }
    $code = $LASTEXITCODE
  } catch { Say "      启动不了：$($_)" }
  Note "step $Batch $Number $code"
  if ($code -ne 0) {
    Say "      ✗ 第 $($Number) 步失败（退出码 $($code)），这一批后面的步骤没有执行"
    return $false
  }
  return $true
}

function Run-Batch([int]$Index) {
  & "Show-$Index"
  if ($DryRun) { Note "batch $Index dry"; return 0 }
  if (-not $script:YesAll) {
    $answer = Ask
    if ($answer -eq 'q') { Say '      已退出，后面的批次没有执行。'; Note "batch $Index quit"; return 4 }
    if ($answer -eq 'n') { Say '      跳过。'; Note "batch $Index skipped"; return 0 }
    if ($answer -eq 'a') { $script:YesAll = $true }
  }
  if (-not (Gate)) { Note "batch $Index blocked"; return 3 }
  Note "batch $Index started"
  if (& "Steps-$Index") {
    Say '      ✓ 这一批执行完了'
    Note "batch $Index done"
    return 0
  }
  Note "batch $Index failed"
  return 1
}
""".strip("\n")


def render_powershell(plan: Plan, context: Context) -> str:
    total = len(plan.batches)
    out = _header(plan, context, "powershell -NoProfile -ExecutionPolicy Bypass -File <这个文件> [选项]", [
        "-Yes      所有批次都同意，不再逐批确认",
        "-DryRun   只列出要做的，不执行",
        "-NoCheck  最后不跑 flocks doctor --check 复查",
    ])
    out = ["# Flocks repair script (flocks doctor --ai)", *out]
    out += ["", "param([switch]$Yes, [switch]$DryRun, [switch]$NoCheck, [switch]$Help)",
            f"$Root = {_ps_quote(str(context.install_root))}", f"$Py = {_ps_quote(str(context.python))}",
            _PS_FUNCTIONS, ""]
    for index, batch in enumerate(plan.batches, 1):
        out.append(f"function Show-{index} {{")
        out += [f"  Say {_ps_quote(line)}" for line in _batch_lines(batch, index, total)]
        out.append("}")
        out.append(f"function Steps-{index} {{")
        for number, step in enumerate(batch.steps, 1):
            out.append(f"  if (-not (Step {index} {number} {_ps_quote(step.command)})) {{ return $false }}")
        out.append("  return $true")
        out.append("}")
        out.append("")
    out += [
        "try { Set-Location -LiteralPath $Root -ErrorAction Stop } catch { Say \"进不去程序目录 $($Root)\"; Note 'end failed'; exit 1 }",
        "if ($Log) { Add-Content -LiteralPath $Log -Value \"==== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') 开始运行 $PSCommandPath ====\" -Encoding UTF8 -ErrorAction SilentlyContinue }",
        f"Say {_ps_quote(f'Flocks 修复脚本：{plan.title}')}",
        f"Say {_ps_quote(f'一共 {total} 批：')}",
        *[f"Say {_ps_quote(f'  {index}. {batch.title}')}" for index, batch in enumerate(plan.batches, 1)],
        "$End = 'finished'",
        "if ($DryRun) { Say '（-DryRun：只列出来，不执行）'; $End = 'dry' }",
        f"foreach ($i in 1..{total}) {{",
        "  $result = Run-Batch $i",
        "  if ($result -eq 1) { Say ''; Say \"后面的批次不再执行：先看上面的报错（完整输出在 $($Log)）。\"; $End = 'failed'; break }",
        "  if ($result -eq 3) { $End = 'blocked'; break }",
        "  if ($result -eq 4) { $End = 'quit'; break }",
        "}",
        "if (-not $NoCheck -and -not $DryRun -and $End -ne 'quit' -and $End -ne 'blocked') {",
        "  Say ''",
        "  Say '复查（flocks doctor --check）：'",
        "  & $Py -B -m flocks.doctor --check --no-ai 2>&1 | ForEach-Object { $line = \"$_\"; Write-Host $line; "
        "if ($Log) { Add-Content -LiteralPath $Log -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue } }",
        "}",
        "Note \"end $End\"",
        f"if ($End -eq 'finished' -or $End -eq 'dry') {{ exit {EXIT_FINISHED} }}",
        f"if ($End -eq 'failed') {{ exit {EXIT_FAILED} }}",
        f"if ($End -eq 'blocked') {{ exit {EXIT_BLOCKED} }}",
        f"exit {EXIT_QUIT}",
        "",
    ]
    return "\n".join(out)
