"""``flocks doctor --ai``: a model looks into what the rules could not explain.

The model reads through tools that only read: files of the installation's
program, configuration, logs and run records (secret files refused, key-like
strings masked; the data directory only listed, never read), a fixed set of
diagnostics whose commands the doctor builds itself (flocks/doctor/
diagnostics.py: flocks.db only as its tables and row counts) and the doctor's
own checks.  To
change anything it proposes a batch -- the commands, what each is for,
whether it can be undone -- which is shown whole and runs only once the person
approved it, once for the whole batch, and never while an upgrade is under
way.  Without a terminal, or with --check, nothing it proposes runs: the
batches go into its conclusion for a person to run.  Everything sent is
masked first, the person's own words too.  The session is kept in memory;
from the first batch the person approves it is also journaled in
<log dir>/doctor-ai-<time>.log.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, TextIO

from flocks.doctor import diagnostics
from flocks.doctor.diagnostics import child_environment
from flocks.doctor.llm import Chat, ModelEndpoint, ModelError, ToolCall
from flocks.doctor.model import Context, home_relative

MAX_STEPS = 40
TOOL_OUTPUT_LIMIT = 12_000
FILE_READ_DEFAULT = 20_000
FILE_READ_LIMIT = 60_000
SEARCH_SECONDS = 10
BATCH_STEP_TIMEOUT_SECONDS = 15 * 60
BATCH_STEPS_LIMIT = 20
SHOWN_OUTPUT_LINES = 40

# Never read, whatever directory they are in.
_SECRET_NAMES = {".secret.json", ".netrc", ".npmrc", ".pypirc", "credentials.json", "id_rsa", "id_ed25519",
                 "id_ecdsa", "build-secrets.json"}
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")

# Whole values that are credentials whatever names them.
_MASKS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[私钥已遮掉]"),
    # A key the end of a log cut into: what is before its end marker, what is after its start.
    (re.compile(r"\A[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[私钥已遮掉]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*\Z"), "[私钥已遮掉]"),
    # An Authorization header, its scheme and credentials, as sent or as pasted from one.
    (re.compile(r"(?i)\b((?:proxy-)?authorization\s*[:=]\s*)(?:(?:basic|bearer|token|digest|negotiate|apikey)\s+)?"
                r"[^\s,;\"']+"), r"\1***"),
    (re.compile(r"(?i)\b((?:set-)?cookie\s*:\s*)[^\r\n]+"), r"\1***"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=\-]{8,}"), r"\1***"),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{12,}"), "sk-***"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "AIza***"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"), "gh_***"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"), "xox-***"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA***"),
    (re.compile(r"(?i)(?<![a-z0-9+.\-])([a-z][a-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),
]
# name=value, name: value, "name": "value", 'name': 'value', NAME="value" ...: the value of a
# name that says it is a credential.  The name starts where a run of name characters starts,
# so a long line is gone through once; the value of any other name is gone through as well
# (DR_ENV="... API_KEY=..." holds one).
_ASSIGNMENT = re.compile(r"""(?<![\w\-.])(?P<quote>["']?)(?P<name>[\w\-.]+)(?P=quote)\s*[=:]\s*""")
_VALUE = re.compile(r""""(?:[^"\\\r\n]|\\.)*"|'(?:[^'\\\r\n]|\\.)*'|[^\s,;"'&]+""")
_SECRET_NAME = re.compile(
    r"(?i)api[_\-.]?key|apikey|secret|token|passw|passphrase|(?:^|[_\-.])pass(?:$|[_\-.])|access[_\-.]?key"
    r"|private[_\-.]?key|credential|auth[_\-.]?key|session[_\-.]?key|cookie|authorization|signature")
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=]{32,}")

# Commands a batch never runs, approved or not.
_REFUSED_COMMANDS = [
    (re.compile(r"(^|[\s;&|(])sudo\b"), "不用 sudo：要 root 的操作写进结论，让人自己执行"),
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*(/|~|\$HOME)(\s|$|/\*)"), "不删根目录或主目录"),
    (re.compile(r"\b(mkfs|fdisk|diskutil\s+erase|shutdown|reboot|halt)\b"), "不碰磁盘分区、不关机重启"),
    (re.compile(r"\bdd\b.*\bof=/dev/"), "不写设备"),
    (re.compile(r"(curl|wget)[^|]*\|\s*(sh|bash|zsh|python)"), "不下载脚本直接执行"),
    (re.compile(r":\(\)\s*\{"), "不执行 fork 炸弹"),
]


def mask(text: str) -> str:
    """*text* as it may be sent to a model or journaled: keys, tokens and passwords masked."""
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)

    parts, position = [], 0
    while (match := _ASSIGNMENT.search(text, position)) is not None:
        end = match.end()
        value = _VALUE.match(text, end) if _SECRET_NAME.search(match.group("name")) else None
        if value is not None and value.group(0) not in ("***", '"***"', "'***'"):
            raw = value.group(0)
            parts += [text[position:end], raw[0] + "***" + raw[0] if raw[0] in "\"'" else "***"]
            position = value.end()
        else:
            parts.append(text[position:end])
            position = end
    text = "".join(parts) + text[position:]

    def long_token(match: re.Match) -> str:
        token = match.group(0)
        digits = sum(char.isdigit() for char in token)
        letters = sum(char.isalpha() for char in token)
        return "[长串已遮掉]" if digits >= 6 and letters >= 6 and "/" not in token.strip("/") else token

    return _LONG_TOKEN.sub(long_token, text)


def _clip(text: str, limit: int = TOOL_OUTPUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n…（中间省略 {len(text) - limit} 个字符）…\n" + text[-half:]


class ToolRefused(Exception):
    """A tool call the session does not carry out; the reason goes back to the model."""


@dataclass
class Settings:
    problem: str = ""
    diagnose_only: bool = False
    findings: list = field(default_factory=list)
    extra_roots: list = field(default_factory=list)
    managed: bool = False
    # The install, upgrade and runtime logs digested (flocks/doctor/evidence.py), masked when sent.
    evidence: str = ""
    # Re-runs the rule checks for the model; None where it cannot (a managed install).
    recheck: Optional[Callable[[], list]] = None
    # Why nothing may be changed now ("" when it may), asked again before every batch runs.
    upgrade_gate: Optional[Callable[[], str]] = None
    # Service units the enterprise core named as this installation's.
    known_units: frozenset = frozenset()
    # Paths the enterprise installer declared private (keys, database passwords): never read or listed.
    private_paths: list = field(default_factory=list)


@dataclass
class Outcome:
    resolved: bool = False
    summary: str = ""
    executed: int = 0  # batches that ran to the end
    failed: int = 0
    declined: int = 0
    changed: bool = False  # a step of a batch ran, whether or not the batch got to its end
    proposals: list = field(default_factory=list)  # batches written into the conclusion, never run


TOOLS = [
    {"name": "run_checks", "description": "重新跑一遍 flocks doctor 的规则检查，返回每一项的结果（JSON）。",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "read_file",
     "description": ("读程序目录、配置目录、日志目录、运行记录目录里的一个文本文件。密钥文件读不了，密钥会被遮掉；"
                     "数据目录（会话、数据库这些用户数据）只能用 list_dir 看有哪些文件，不能读内容。"),
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string", "description": "绝对路径，或以 ~ 开头"},
         "tail_lines": {"type": "integer", "description": "只读最后多少行；日志一般 200～500"},
         "max_bytes": {"type": "integer", "description": f"最多读多少字节，默认 {FILE_READ_DEFAULT}"}},
         "required": ["path"]}},
    {"name": "list_dir", "description": "列一个目录：名字、类型、大小、修改时间（数据目录也能列）。",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "search_file", "description": "在一个文件里按正则找行，返回行号和内容（最多 max_matches 行）。",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "pattern": {"type": "string"},
         "max_matches": {"type": "integer"}}, "required": ["path", "pattern"]}},
    {"name": "run_diagnostic",
     "description": ("跑一项固定的只读诊断，命令由 doctor 自己拼，不改动机器。可选的有："
                     + "；".join(f"{name}：{words}" for name, words in diagnostics.DIAGNOSTICS.items())
                     + "。别的命令都不能直接跑：要改东西用 propose_batch。"),
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string", "enum": list(diagnostics.DIAGNOSTICS)},
         "unit": {"type": "string", "description": "service_logs、service_unit：服务单元名或 launchd 标签（名字里有 flocks 或 postgres）"},
         "user": {"type": "boolean", "description": "service_logs、service_unit：是不是用户级单元（systemctl --user）"},
         "lines": {"type": "integer", "description": "service_logs：最后多少行，默认 200，最多 500"},
         "packages": {"type": "array", "items": {"type": "string"}, "description": "python_packages：只看这几个包"},
         "port": {"type": "integer", "description": "service_probe：要探的本机端口"}},
         "required": ["name"]}},
    {"name": "propose_batch",
     "description": ("提出一批要改动机器的操作（删、移、写文件、改权限、装依赖、启停服务、改数据库都算）。"
                     "整批给用户看，用户确认一次后按顺序在 shell 里执行，遇到失败就停，结果返回给你。"
                     "一批只放为同一个目的服务的步骤；动数据库或删数据前先放一步备份。"),
     "parameters": {"type": "object", "properties": {
         "title": {"type": "string", "description": "这一批做什么，一句话"},
         "purpose": {"type": "string", "description": "为什么要这样改：查到了什么"},
         "reversible": {"type": "boolean", "description": "做完能不能撤回"},
         "steps": {"type": "array", "items": {"type": "object", "properties": {
             "command": {"type": "string", "description": "在 shell 里执行的一条命令"},
             "explain": {"type": "string", "description": "这一步做什么"}},
             "required": ["command", "explain"]}}},
         "required": ["title", "purpose", "reversible", "steps"]}},
    {"name": "finish",
     "description": "结束排查：用中文写原因、做了什么、还要用户做什么。",
     "parameters": {"type": "object", "properties": {
         "summary": {"type": "string"},
         "resolved": {"type": "boolean", "description": "问题是不是已经解决"}},
         "required": ["summary", "resolved"]}},
]


def _system_prompt(context: Context, settings: Settings) -> str:
    if settings.managed:
        service = "由企业版核心管理（systemd、launchd 或核心自己的监管进程），状态见规则检查结果里的「服务」"
    else:
        service = context.service.summary if context.service is not None else "没判断"
    as_root = hasattr(os, "geteuid") and os.geteuid() == 0
    facts = [
        f"系统：{platform.platform()}，Python {platform.python_version()}，{'以 root 运行' if as_root else '以普通账号运行'}",
        f"安装方式：{'受管安装（企业版，核心管理服务和发布）' if settings.managed else context.deploy_mode}",
        f"程序目录：{context.install_root}",
        f"运行时根：{context.flocks_root}；配置 {context.config_dir}；数据 {context.data_dir}；"
        f"日志 {context.log_dir}；运行记录 {context.run_dir}",
        f"服务：{service}",
    ]
    if settings.extra_roots:
        facts.append("另外可以读：" + "、".join(str(root) for root in settings.extra_roots))
    if settings.diagnose_only:
        facts.append("这次只诊断：propose_batch 不会执行，提出的批次会写进结论让人自己执行")
    return (
        "你是 Flocks 的安装、升级和运行故障排查助手，通过 flocks doctor 在用户的机器上工作，服务可能没在运行。\n"
        "做法：先用只读工具查清原因（规则检查结果、日志、配置、目录、进程、端口），再给出最小的修法。"
        "要改动机器时只能用 propose_batch，把为同一个目的服务的改动放成一批，写清每一步做什么、能不能撤回；"
        "用户确认一次整批执行，拒绝了就换别的办法或结束。不删除会话、配置、数据库这些用户数据，除非是唯一的办法而且先备份。"
        "不要索取或输出密钥，工具输出里的密钥已经遮掉。不要用 sudo。查清并处理完，或确定修不了时，调用 finish。"
        "第一条消息里附了这份安装的安装、升级和运行日志摘要，每行前的 [v版本] 是写下这行时服务在跑的版本"
        "（按服务每次启动时装着的版本算；[版本不明] 是摘要里找不到那之前的启动记录）："
        "升级前旧版本写的和升级后新版本写的要分开看，判断问题出在哪个版本、是不是升级带来的；"
        "装上了新版本但服务没重启时，在跑的还是旧版本。不够再用工具读原文。"
        "全程用中文，说话简短。\n环境：\n- " + "\n- ".join(facts)
    )


class Session:
    def __init__(self, context: Context, endpoint: ModelEndpoint, settings: Settings, out: Callable[[str], None],
                 stdin: TextIO, interactive: bool, chat: Optional[Chat] = None) -> None:
        self.context = context
        self.endpoint = endpoint
        self.settings = settings
        self.say = out
        self.stdin = stdin
        self.interactive = interactive
        self.chat = chat or Chat(endpoint, _system_prompt(context, settings), TOOLS)
        self.outcome = Outcome()
        self.journal_path = context.log_dir / f"doctor-ai-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
        # The session's record stays in memory until a batch the person approved runs: a
        # diagnosis leaves nothing behind.
        self.journal_written = False
        self._journal: list[str] = []
        self.batches = 0
        self._quit = False

    # -------------------------------------------------------------- journal

    def journal(self, text: str) -> None:
        self._journal.append(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {mask(text)}\n")
        if self.journal_written:
            self._flush_journal()

    def _keep_journal(self) -> None:
        """From the first approved batch on, the record is kept in the log directory."""
        self.journal_written = True
        self._flush_journal()

    def _flush_journal(self) -> None:
        try:
            self.context.log_dir.mkdir(parents=True, exist_ok=True)
            with open(self.journal_path, "a", encoding="utf-8") as stream:
                stream.writelines(self._journal)
            self._journal = []
        except OSError:
            pass

    def _tell(self, text: str) -> None:
        """What goes to the model as the person's turn: masked like every tool result."""
        self.chat.add_user(mask(text))

    # -------------------------------------------------------------- the loop

    def run(self) -> Outcome:
        problem = self.settings.problem.strip() or "（用户没有描述，先根据规则检查的结果判断哪里不对）"
        opening = (f"用户描述的问题：{problem}\n\nflocks doctor 规则检查的结果（JSON）：\n"
                   + json.dumps(self.settings.findings, ensure_ascii=False, indent=1))
        if self.settings.evidence:
            opening += ("\n\n安装、升级、运行日志摘要（密钥已遮掉；行首 [v版本] 是写下这行时在跑的版本）：\n"
                        + self.settings.evidence)
        self._tell(opening)
        self.journal(f"session model={self.endpoint.describe()} problem={problem}")
        for _ in range(MAX_STEPS):
            try:
                reply = self.chat.send()
            except ModelError as error:
                self.say(f"模型调用失败：{error}")
                self.journal(f"model_error {error}")
                return self.outcome
            if reply.text.strip():
                self._show_model_text(reply.text)
            if not reply.tool_calls:
                if not self._ask_follow_up():
                    return self.outcome
                continue
            results = []
            for call in reply.tool_calls:
                if call.name == "finish":
                    self._finish(call.arguments)
                    results.append((call, "已结束"))
                    self.chat.add_tool_results(results)
                    return self.outcome
                results.append((call, self._call(call)))
                if call.name == "propose_batch" and self._quit:
                    self.chat.add_tool_results(results)
                    return self.outcome
            self.chat.add_tool_results(results)
        self.say("排查到了轮数上限，先停在这里；可以带上更具体的现象再运行一次 flocks doctor --ai。")
        return self.outcome

    def _show_model_text(self, text: str) -> None:
        self.journal(f"model {text}")
        lines = text.strip().splitlines()
        self.say("模型：" + lines[0])
        for line in lines[1:]:
            self.say("      " + line)

    def _ask_follow_up(self) -> bool:
        if not self.interactive:
            return False
        self.say("回复模型（直接回车结束排查）：")
        try:
            answer = self.stdin.readline()
        except (OSError, ValueError):
            return False
        answer = answer.strip()
        if not answer:
            return False
        self.journal(f"person {answer}")
        self._tell(answer)
        return True

    def _finish(self, arguments: dict) -> None:
        self.outcome.summary = str(arguments.get("summary") or "").strip()
        self.outcome.resolved = bool(arguments.get("resolved"))
        self.journal(f"finish resolved={self.outcome.resolved} {self.outcome.summary}")

    def _call(self, call: ToolCall) -> str:
        handler = {
            "run_checks": self._tool_run_checks, "read_file": self._tool_read_file, "list_dir": self._tool_list_dir,
            "search_file": self._tool_search_file, "run_diagnostic": self._tool_run_diagnostic,
            "propose_batch": self._tool_propose_batch,
        }.get(call.name)
        if handler is None:
            result = f"没有叫 {call.name} 的工具"
        else:
            try:
                result = handler(call.arguments)
            except ToolRefused as refusal:
                result = f"没有执行：{refusal}"
                self.say(f"  · 拒绝了 {call.name}：{refusal}")
            except Exception as error:  # a tool that breaks is reported to the model, never a traceback
                result = f"工具出错：{type(error).__name__}: {error}"
        result = _clip(mask(result))
        self.journal(f"tool {call.name} {json.dumps(call.arguments, ensure_ascii=False)[:500]} -> {result[:2000]}")
        return result

    # -------------------------------------------------------------- read-only tools

    @staticmethod
    def roots_for(context: Context, extra_roots: list) -> list[Path]:
        """What the model's tools may read: the program, configuration, logs and run records of
        the installation, the old versions kept, and what the core adds -- not its data."""
        from flocks.doctor.evidence import log_directories

        roots = [context.install_root, context.config_dir, context.log_dir, *log_directories(context),
                 context.run_dir, context.flocks_root / "version", Path.home() / ".local" / "bin",
                 *[Path(root) for root in extra_roots]]
        return [Path(os.path.realpath(root)) for root in roots]

    def _roots(self, listing: bool = False) -> list[Path]:
        roots = self.roots_for(self.context, self.settings.extra_roots)
        if listing:  # what is there, not what it holds
            roots += [Path(os.path.realpath(path)) for path in (self.context.flocks_root, self.context.data_dir)]
        return roots

    def _private(self, path: Path) -> bool:
        """The installation's user data, wherever a setting put it: the data directory, the
        session records, and the runtime root outside its configuration, logs, run records
        and old versions.  Inside a readable directory too (FLOCKS_DATA_DIR in the source tree)."""
        from flocks.doctor.evidence import log_directories

        context = self.context

        def places(raw) -> list[Path]:
            """Where a setting points: a relative one is resolved by each process against its
            own directory, and the service ``flocks start`` starts runs in the program directory."""
            raw = Path(raw)
            found = [Path(os.path.realpath(raw))]
            if not raw.is_absolute():
                found.append(Path(os.path.realpath(context.install_root / raw)))
            return found

        def under(root: Path) -> bool:
            return path == root or root in path.parents

        private = places(context.data_dir)
        if os.environ.get("FLOCKS_RECORD_DIR"):
            private += places(os.environ["FLOCKS_RECORD_DIR"])
        if any(under(root) for root in private):
            return True
        roots = [root for root in places(context.flocks_root) if under(root)]
        if not roots:
            return False
        # Inside the runtime root only what lies below it and is not data: a directory above
        # it (a source tree holding FLOCKS_ROOT) keeps nothing of it readable.
        kept = [place for raw in (context.install_root, context.config_dir, context.log_dir, *log_directories(context),
                                  context.run_dir, context.flocks_root / "version", *self.settings.extra_roots)
                for place in places(raw)]
        return not any(place not in roots and any(root in place.parents for root in roots) and under(place)
                       for place in kept)

    def _allowed(self, raw: str, listing: bool = False) -> Path:
        if not raw:
            raise ToolRefused("没给路径")
        path = Path(os.path.realpath(os.path.expanduser(raw)))
        name = path.name.lower()
        if name in _SECRET_NAMES or name.endswith(_SECRET_SUFFIXES) or name.startswith("id_rsa"):
            raise ToolRefused(f"{path.name} 是密钥文件，不读")
        for private in self.settings.private_paths:
            root = Path(os.path.realpath(os.path.expanduser(str(private))))
            if path == root or root in path.parents:
                raise ToolRefused(f"{raw} 是安装声明的私有路径（密钥、数据库口令这些），不读也不列")
        if not listing and self._private(path):
            raise ToolRefused(f"{raw} 是用户数据（数据目录、会话记录这些），只能用 list_dir 看有哪些文件，不读内容")
        if path == Path("/etc/os-release"):
            return path
        for root in self._roots(listing):
            if path == root or root in path.parents:
                return path
        raise ToolRefused(f"{raw} 不在程序、配置、日志、运行记录目录里" + ("" if listing else "（数据目录只能列，不能读）"))

    def _tool_run_checks(self, arguments: dict) -> str:
        if self.settings.recheck is None:
            self.say("  · 看规则检查的结果")
            return json.dumps(self.settings.findings, ensure_ascii=False, indent=1)
        self.say("  · 重新跑规则检查")
        return json.dumps(self.settings.recheck(), ensure_ascii=False, indent=1)

    def _tool_read_file(self, arguments: dict) -> str:
        path = self._allowed(str(arguments.get("path") or ""))
        tail = int(arguments.get("tail_lines") or 0)
        limit = max(1000, min(int(arguments.get("max_bytes") or FILE_READ_DEFAULT), FILE_READ_LIMIT))
        if not path.is_file():
            raise ToolRefused(f"{path} 不是文件")
        self.say(f"  · 读 {home_relative(path)}" + (f"（最后 {tail} 行）" if tail else ""))
        size = path.stat().st_size
        with open(path, "rb") as stream:
            if tail:
                stream.seek(max(0, size - limit))
            data = stream.read(limit)
        if b"\x00" in data[:4096]:
            raise ToolRefused(f"{path.name} 是二进制文件")
        text = data.decode("utf-8", "replace")
        if tail:
            text = "\n".join(text.splitlines()[-tail:])
        header = f"{path}（{size} 字节" + ("，只返回了一部分" if size > limit else "") + "）\n"
        return header + text

    def _tool_list_dir(self, arguments: dict) -> str:
        path = self._allowed(str(arguments.get("path") or ""), listing=True)
        if not path.is_dir():
            raise ToolRefused(f"{path} 不是目录")
        self.say(f"  · 列 {home_relative(path)}")
        rows = []
        for entry in sorted(os.scandir(path), key=lambda item: item.name)[:300]:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                rows.append(f"?  {entry.name}")
                continue
            kind = "链接" if entry.is_symlink() else ("目录" if entry.is_dir(follow_symlinks=False) else "文件")
            stamp = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M")
            rows.append(f"{kind}  {entry.name}  {info.st_size}  {stamp}  {oct(info.st_mode & 0o777)}  uid={info.st_uid}")
        return f"{path}\n" + "\n".join(rows)

    def _tool_search_file(self, arguments: dict) -> str:
        path = self._allowed(str(arguments.get("path") or ""))
        try:
            pattern = re.compile(str(arguments.get("pattern") or ""))
        except re.error as exc:
            raise ToolRefused(f"正则写错了：{exc}") from exc
        limit = max(1, min(int(arguments.get("max_matches") or 50), 200))
        self.say(f"  · 在 {home_relative(path)} 里找 {pattern.pattern}")
        found = []
        deadline = time.monotonic() + SEARCH_SECONDS
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            for number, line in enumerate(stream, 1):
                if pattern.search(line):
                    found.append(f"{number}: {line.rstrip()[:500]}")
                    if len(found) >= limit:
                        break
                if number % 1000 == 0 and time.monotonic() > deadline:
                    found.append(f"（找了 {SEARCH_SECONDS} 秒，停在第 {number} 行；文件太大时缩小范围或用 read_file 读末尾）")
                    break
        return "\n".join(found) or "没有匹配的行"

    def _tool_run_diagnostic(self, arguments: dict) -> str:
        name = str(arguments.get("name") or "")
        self.say(f"  · 诊断：{diagnostics.DIAGNOSTICS.get(name, name)}"
                 + (f"（{arguments['unit']}）" if arguments.get("unit") else ""))
        try:
            return diagnostics.run(name, self.context, arguments, self.settings.known_units)
        except diagnostics.Refused as refusal:
            raise ToolRefused(str(refusal)) from refusal

    # -------------------------------------------------------------- the one tool that changes things

    def _tool_propose_batch(self, arguments: dict) -> str:
        title = str(arguments.get("title") or "").strip() or "模型提议的修复"
        purpose = str(arguments.get("purpose") or "").strip()
        reversible = bool(arguments.get("reversible"))
        steps = arguments.get("steps") if isinstance(arguments.get("steps"), list) else []
        steps = [step for step in steps if isinstance(step, dict) and str(step.get("command") or "").strip()]
        if not steps:
            raise ToolRefused("一批至少要有一步")
        if len(steps) > BATCH_STEPS_LIMIT:
            raise ToolRefused(f"一批最多 {BATCH_STEPS_LIMIT} 步，拆开提")
        for step in steps:
            command = str(step["command"])
            for pattern, reason in _REFUSED_COMMANDS:
                if pattern.search(command):
                    raise ToolRefused(f"{reason}（{command[:120]}）")
        self.batches += 1
        self.say("")
        self.say(f"[模型提议 {self.batches}] {title}")
        if purpose:
            self.say(f"      {purpose}")
        self.say(f"      （{'可以撤回' if reversible else '不能撤回'}）")
        for step in steps:
            self.say(f"        $ {step['command']}")
            if step.get("explain"):
                self.say(f"          {step['explain']}")
        record = {"title": title, "purpose": purpose, "steps": [{"command": s["command"], "explain": s.get("explain", "")}
                                                                 for s in steps]}
        self.journal(f"batch proposed {json.dumps(record, ensure_ascii=False)}")
        if self.settings.diagnose_only or not self.interactive:
            self.outcome.proposals.append(record)
            self.say("      这次只诊断，没有执行；结论里会列出来。")
            return "没有执行：这次只诊断（不是终端，或用了 --check）。把这批写进结论，让人自己执行。"
        blocked = self._blocked(record)
        if blocked:
            return blocked
        if not self.journal_written:
            self.say(f"      执行的话，这次排查的经过会记到 {home_relative(self.journal_path)}")
        answer = self._ask_batch()
        if answer == "q":
            self._quit = True
            self.outcome.declined += 1
            self.journal("batch declined, session ended by the person")
            self.say("      没有执行，排查结束。")
            return "用户没有执行这一批，并结束了排查。"
        if answer != "y":
            self.outcome.declined += 1
            self.journal("batch declined")
            self.say("      没有执行。")
            return "用户没有执行这一批。换个办法，或者调用 finish 把建议写进结论。"
        blocked = self._blocked(record)  # the person may have taken a while to answer
        if blocked:
            return blocked
        self._keep_journal()
        return self._execute(steps)

    def _blocked(self, record: dict) -> str:
        """While an upgrade is under way nothing is changed, as the rules' batches are held."""
        reason = self.settings.upgrade_gate() if self.settings.upgrade_gate is not None else ""
        if not reason:
            return ""
        self.outcome.proposals.append(record)
        self.journal(f"batch held: {reason}")
        self.say(f"      现在不能执行：{reason}。结论里会列出来。")
        return f"没有执行：{reason}。升级进行中不改动这台机器：把这批写进结论，等升级结束后再处理。"

    def _ask_batch(self) -> str:
        while True:
            self.say("      执行这一批？ y 执行 / n 不执行 / q 结束排查（直接回车是不执行）")
            try:
                answer = self.stdin.readline()
            except (OSError, ValueError):
                return "n"
            if answer == "":
                return "n"
            answer = answer.strip().lower()
            if answer in ("", "n", "no"):
                return "n"
            if answer in ("y", "yes"):
                return "y"
            if answer in ("q", "quit"):
                return "q"

    def _execute(self, steps: list[dict]) -> str:
        reports = []
        for index, step in enumerate(steps, 1):
            command = str(step["command"])
            self.say(f"      [{index}/{len(steps)}] $ {command}")
            if sys.platform == "win32":
                argv = [shutil.which("pwsh") or "powershell", "-NoProfile", "-Command", command]
            else:
                argv = ["/bin/sh", "-c", command]
            started = time.monotonic()
            self.outcome.changed = True
            try:
                completed = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                           timeout=BATCH_STEP_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL,
                                           cwd=str(self.context.install_root), env=child_environment())
                code, output = completed.returncode, (completed.stdout or "") + (completed.stderr or "")
            except subprocess.TimeoutExpired:
                code, output = -1, f"{BATCH_STEP_TIMEOUT_SECONDS // 60} 分钟没跑完，已经停掉"
            except OSError as exc:
                code, output = -1, f"启动不了：{exc}"
            shown = output.rstrip().splitlines()[-SHOWN_OUTPUT_LINES:]
            for line in shown:
                self.say(f"          {mask(line)}")
            seconds = time.monotonic() - started
            reports.append(f"第 {index} 步（{command}）退出码 {code}，用时 {seconds:.0f} 秒\n{_clip(output, 6000)}")
            self.journal(f"batch step {index} exit={code} {command}")
            if code != 0:
                self.outcome.failed += 1
                self.say(f"      ✗ 第 {index} 步失败，后面的没有执行")
                return "\n\n".join(reports) + f"\n\n第 {index} 步失败，后面的步骤没有执行。"
        self.outcome.executed += 1
        self.say("      ✓ 这一批执行完了")
        return "\n\n".join(reports) + "\n\n整批执行完了。"
