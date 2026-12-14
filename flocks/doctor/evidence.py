"""What ``flocks doctor --ai`` gives the model before it asks for anything.

The installation's install, upgrade and runtime records and logs, digested:
which version the service ran when (a start of the service ran what was
installed then, and every ``flocks`` command logs what is installed as it
starts: ``version=... flocks.start``), the
last upgrade (``run/upgrade-result.json``: from which version to which, its
steps, its output), the old versions' backups, an installer's receipt, the
service's own logs, the error lines of the last days and the upgrade lines
among them.  An upgrade leaves the old version's lines beside the new one's,
so every line with a time is marked with the version that was running then.
The enterprise core adds its own (``FLOCKS_DOCTOR_FACTS``): its releases, the
last switch, and where its installer, core and upgrade logs are -- files, or
service units whose journal is read the way the model's ``service_logs``
diagnostic reads it.

Read only, bounded in size, masked before it goes anywhere.
"""

from __future__ import annotations

import json
import os
import re
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from flocks.doctor import diagnostics
from flocks.doctor.model import Context, home_relative

DAYS = 3
TAIL_BYTES = 256_000
SECTION_LIMIT = 6_000
DIGEST_LIMIT = 32_000

_STAMP = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")
_INSTALLED = re.compile(r"version=(\S+)\s+flocks\.start\b")
# A start of the service: the backend's, the daemon's.
_SERVICE_START = re.compile(r"\bserver\.startup\b(?!\.)|\bdaemon\.started\b")
UNKNOWN = "版本不明"
_ERRORISH = re.compile(r"\b(ERROR|CRITICAL|FATAL|Traceback|Exception)\b|Error:|失败|错误")
_UPGRADEISH = re.compile(r"restart_handoff|updater|upgrade|update\b|升级|回滚|恢复")


def log_directories(context: Context) -> tuple[Path, Path]:
    """Where the structured logs (``<date>/flocks.log``, ``errors.log``) and the service's own
    (``daemon.log``, ``backend.log``, ``webui.log``) are written, each by the rule of what
    writes them (flocks/utils/log.py, flocks/cli/service_manager.runtime_paths)."""
    explicit = os.environ.get("FLOCKS_LOG_DIR")
    structured = Path(explicit).expanduser() if explicit else context.flocks_root / "logs"
    return structured, context.flocks_root / "logs"


def _tail_lines(path: Path, count: int, skipped: Optional[list] = None) -> list[str]:
    try:
        size = path.stat().st_size
        with open(path, "rb") as stream:
            stream.seek(max(0, size - TAIL_BYTES))
            data = stream.read(TAIL_BYTES)
    except FileNotFoundError:
        return []
    except OSError:
        if skipped is not None:
            skipped.append(home_relative(path))
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    if size > TAIL_BYTES:
        lines = lines[1:]  # the first one is cut
    return lines[-count:] if count else lines


def _stamp(line: str) -> Optional[datetime]:
    match = _STAMP.search(line[:64])
    if not match:
        return None
    try:
        return datetime.fromisoformat(f"{match.group(1)} {match.group(2)}")
    except ValueError:
        return None


class Timeline:
    """Which version the service ran from when; local time, as the logs write it.

    A start of the service ran the version installed then, and what was installed when is
    what each ``flocks`` command logged as it started.  ``flocks status`` run after an
    upgrade made while the service was stopped says what is installed, not what runs: only
    a start moves the version on.  A line from before the first start the logs keep is of a
    version not known.
    """

    def __init__(self, installed: list[tuple[datetime, str]], starts: list[datetime]) -> None:
        self.installed = sorted(installed)
        times = [when for when, _ in self.installed]
        runs = []
        for start in sorted(starts):
            index = bisect_right(times, start)
            runs.append((start, self.installed[index - 1][1] if index else ""))
        self.times = [when for when, _ in runs]
        self.versions = [version for _, version in runs]

    def version_at(self, when: datetime) -> str:
        index = bisect_right(self.times, when)
        return self.versions[index - 1] if index else ""

    def runs(self) -> list[tuple[datetime, str]]:
        """The starts that changed the running version, in order."""
        out: list[tuple[datetime, str]] = []
        for when, version in zip(self.times, self.versions):
            if not out or out[-1][1] != version:
                out.append((when, version))
        return out

    def installs(self) -> list[tuple[datetime, str]]:
        """When each version first answered a ``flocks`` command."""
        out: list[tuple[datetime, str]] = []
        for when, version in self.installed:
            if not out or out[-1][1] != version:
                out.append((when, version))
        return out

    def mark(self, lines: list[str]) -> list[str]:
        """*lines* each led by the version the service ran when it was written; a line
        without a time of its own goes with the one above it."""
        if not self.times:
            return lines
        marked, label = [], UNKNOWN
        for line in lines:
            when = _stamp(line)
            if when is not None:
                version = self.version_at(when)
                label = f"v{version}" if version else UNKNOWN
            marked.append(f"[{label}] {line}")
        return marked


def _day_dirs(log_dir: Path, skipped: list) -> list[Path]:
    days = []
    today = datetime.now().date()
    for offset in range(DAYS - 1, -1, -1):
        path = log_dir / (today - timedelta(days=offset)).isoformat()
        try:
            if path.is_dir():
                days.append(path)
        except OSError:  # a directory above it out of this account's reach
            skipped.append(home_relative(log_dir))
            return []
    return days


def _clip(text: str, limit: int = SECTION_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return "…（前面省略）…\n" + text[-limit:]


def _read_json(path: Path) -> Optional[dict]:
    try:
        with open(path, "rb") as stream:
            data = json.loads(stream.read(1 << 20).decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _when(value: object) -> str:
    """An ISO time or epoch seconds/milliseconds a record keeps, in local time."""
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000 if value > 10_000_000_000 else value
            moment = datetime.fromtimestamp(seconds, timezone.utc)
        else:
            moment = datetime.fromisoformat(str(value))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return str(value)


class Digest:
    def __init__(self) -> None:
        self.sections: list[str] = []
        self.sources: list[str] = []
        self.skipped: list[str] = []  # sources there that this account could not read

    def add(self, title: str, body: str, source: str = "") -> None:
        from flocks.doctor.ai import mask

        body = mask(body.strip())  # before it is cut: a cut may leave a value without its name
        if not body:
            return
        self.sections.append(f"## {title}\n{_clip(body)}")
        if source:
            self.sources.append(source)

    def text(self) -> str:
        sections = list(self.sections)
        if self.skipped:
            sections.append("## 读不了的日志来源（当前账号进不去）\n" + "\n".join(dict.fromkeys(self.skipped)))
        text = "\n\n".join(sections)
        if len(text) > DIGEST_LIMIT:
            text = text[:DIGEST_LIMIT] + "\n…（日志摘要到上限，后面省略；需要时用工具读）"
        return text


def collect(context: Context, facts: Optional[dict] = None) -> Digest:
    """The digest of what this installation recorded; *facts* is what the enterprise core adds."""
    digest = Digest()
    log_dir, service_dir = log_directories(context)
    days = _day_dirs(log_dir, digest.skipped)

    # What was installed when, and which version each start of the service ran.
    installed: list[tuple[datetime, str]] = []
    starts: list[datetime] = []
    for day in days:
        for line in _tail_lines(day / "flocks.log", 0, digest.skipped):
            when = _stamp(line)
            if when is None:
                continue
            match = _INSTALLED.search(line)
            if match:
                installed.append((when, match.group(1)))
            elif _SERVICE_START.search(line):
                starts.append(when)
    for line in _tail_lines(service_dir / "daemon.log", 0, digest.skipped):
        when = _stamp(line) if _SERVICE_START.search(line) else None
        if when is not None:
            starts.append(when)
    timeline = Timeline(installed, starts)
    runs = timeline.runs()
    if runs:
        digest.add("最近几天服务启动时跑的版本（日志里每行前的 [v版本] 按这个标出）",
                   "\n".join(f"{when:%Y-%m-%d %H:%M:%S} 起 v{version or '?'}" for when, version in runs[-12:]),
                   f"{home_relative(log_dir)}/<日期>/flocks.log、{home_relative(service_dir / 'daemon.log')} 的启动记录")
    installs = timeline.installs()
    if installs:
        digest.add("装着的版本（flocks 命令启动时记下的版本；装上新版本不等于服务已经换成新版本）",
                   "\n".join(f"{when:%Y-%m-%d %H:%M:%S} 起 v{version}" for when, version in installs[-12:]))

    # The last upgrade, the old versions kept, an installer's receipt.
    record = _read_json(context.run_dir / "upgrade-result.json")
    if record:
        lines = [f"阶段 {record.get('phase')}，从 v{str(record.get('current_version') or '?').lstrip('v')} "
                 f"升到 v{str(record.get('version') or '?').lstrip('v')}，最后更新 {_when(record.get('updated_at'))}"]
        for key, words in (("step", "停在步骤"), ("failed_stage", "失败在"), ("last_error", "原因"),
                           ("recovery", "恢复"), ("restore_error", "恢复失败的原因"), ("backup_path", "升级前的备份")):
            if record.get(key):
                lines.append(f"{words}：{record[key]}")
        for step in record.get("steps") or []:
            if isinstance(step, dict):
                lines.append(f"  步骤 {step.get('id')}：{step.get('status')}"
                             + (f"，开始 {_when(step['started_at'])}" if step.get("started_at") else "")
                             + (f"，结束 {_when(step['finished_at'])}" if step.get("finished_at") else ""))
        from flocks.doctor.ai import mask

        for key in ("stdout", "stderr"):
            if record.get(key):  # masked whole: the cut may leave a value without its name
                lines.append(f"{key}（最后一段）：\n" + mask(str(record[key]))[-2000:])
        digest.add("上次升级的记录（run/upgrade-result.json）", "\n".join(lines),
                   home_relative(context.run_dir / "upgrade-result.json"))
    backups = context.flocks_root / "version"
    try:
        kept = sorted(((path.stat().st_mtime, path.name) for path in backups.iterdir()))[-8:]
    except FileNotFoundError:
        kept = []
    except OSError:
        kept = []
        digest.skipped.append(home_relative(backups))
    if kept:
        digest.add("留着的旧版本备份", "\n".join(
            f"{name}  {datetime.fromtimestamp(mtime):%Y-%m-%d %H:%M}" for mtime, name in kept), home_relative(backups))
    receipt = _read_json(context.run_dir / "installation-result.json")
    if receipt:
        messages = receipt.get("messages") if isinstance(receipt.get("messages"), dict) else {}
        zh = messages.get("zh-CN") if isinstance(messages.get("zh-CN"), dict) else {}
        digest.add("安装程序留下的结果（run/installation-result.json）", "\n".join(filter(None, [
            f"阶段 {receipt.get('phase')}，恢复 {receipt.get('recovery') or '无'}，时间 {_when(receipt.get('updated_at'))}",
            str(zh.get("title") or ""), str(zh.get("message") or ""), f"原因：{receipt.get('detail')}" if receipt.get("detail") else "",
        ])), home_relative(context.run_dir / "installation-result.json"))

    # The enterprise core's own records and logs.
    if facts:
        _collect_core(digest, facts, timeline)

    # Upgrade lines and error lines of the last days, then the service's own logs.
    upgrade_lines, error_lines = [], []
    for day in days:
        for line in _tail_lines(day / "errors.log", 0, digest.skipped):
            if _UPGRADEISH.search(line):
                upgrade_lines.append(line)
            elif _ERRORISH.search(line):
                error_lines.append(line)
    if upgrade_lines:
        digest.add("升级过程写下的记录（<日期>/errors.log 里和升级有关的行）",
                   "\n".join(timeline.mark(upgrade_lines[-80:])), f"{home_relative(log_dir)}/<日期>/errors.log")
    if error_lines:
        digest.add(f"最近 {DAYS} 天的错误（<日期>/errors.log）", "\n".join(timeline.mark(error_lines[-60:])),
                   f"{home_relative(log_dir)}/<日期>/errors.log")
    for name, count in (("daemon.log", 40), ("backend.log", 80), ("webui.log", 20)):
        lines = _tail_lines(service_dir / name, count, digest.skipped)
        if lines:
            digest.add(f"{name} 最后 {len(lines)} 行", "\n".join(timeline.mark(lines)), home_relative(service_dir / name))
    return digest


def _collect_core(digest: Digest, facts: dict, timeline: Timeline) -> None:
    lines = []
    current = facts.get("current") if isinstance(facts.get("current"), dict) else {}
    previous = facts.get("previous") if isinstance(facts.get("previous"), dict) else {}
    if current:
        lines.append(f"当前发布 {current.get('release')}（版本 {current.get('version')}）")
    if previous:
        lines.append(f"上一版 {previous.get('release')}（版本 {previous.get('version')}）")
    last = facts.get("last") if isinstance(facts.get("last"), dict) else {}
    if last:
        lines.append(f"最近一次切换：{last.get('action')}，{last.get('from') or '-'} → {last.get('to') or '-'}，"
                     f"{_when(last.get('at_unix_ms'))}" + (f"，{last.get('detail')}" if last.get("detail") else ""))
    pending = facts.get("pending") if isinstance(facts.get("pending"), dict) else {}
    if pending:
        lines.append(f"没做完的切换：{pending.get('from') or '-'} → {pending.get('to')}，阶段 {pending.get('phase')}，"
                     f"开始于 {_when(pending.get('started_at_unix_ms'))}" + (f"，原因 {pending.get('reason')}" if pending.get("reason") else ""))
    if facts.get("upgrade_in_progress"):
        lines.append(f"现在：{facts['upgrade_in_progress']}")
    if facts.get("service_account"):
        lines.append(f"服务账号：{facts['service_account']}（服务以它运行；数据、配置、日志归它所有）")
    if lines:
        digest.add("企业版的发布和切换（state/upgrade.json）", "\n".join(lines), "state/upgrade.json")
    private = [Path(os.path.realpath(str(path))) for path in facts.get("private_paths") or [] if path]

    def declared_private(raw: str) -> bool:
        real = Path(os.path.realpath(raw))
        return any(real == root or root in real.parents for root in private)

    for source in facts.get("logs") or []:
        if not isinstance(source, dict):
            continue
        if source.get("path") and declared_private(str(source["path"])):
            continue  # what the installer declared private (the bundled database's files) never goes
        name = str(source.get("name") or "日志")
        try:
            count = int(source.get("lines") or 120)
        except (TypeError, ValueError):
            count = 120
        if isinstance(source.get("text"), str):
            # Read by the core before it handed over: the account this runs as may not reach it.
            output = source["text"]
            where = str(source.get("path") or source.get("unit") or name)
        elif source.get("unit"):
            unit, user = str(source["unit"]), bool(source.get("user"))
            try:
                where = " ".join(diagnostics.journal_argv(unit, user, count))  # the unit checked first
            except diagnostics.Refused:
                continue
            code, output = diagnostics.journal(unit, user, count)
            if code != 0:
                continue
        elif source.get("path"):
            path = Path(str(source["path"]))
            output = "\n".join(_tail_lines(path, count, digest.skipped))
            where = str(path)
        else:
            continue
        lines = output.splitlines()[-count:]
        if lines:
            digest.add(name, "\n".join(timeline.mark(lines)), where)
