"""``flocks doctor --ai``: a model looks into what the rules could not explain.

The model reads through tools that only read: files of the installation's
program, configuration, logs and run records (secret files refused, key-like
strings masked; the data directory only listed, never read), a fixed set of
diagnostics whose commands the doctor builds itself (flocks/doctor/
diagnostics.py: flocks.db only as its tables and row counts) and the doctor's
own checks.  To
change anything it writes a repair script (flocks/doctor/repair_script.py):
its changes in batches -- the commands, what each is for, whether it can be
undone, whether it needs root -- kept as a file beside the logs.  At a
terminal the doctor runs it at once; the script stops before every batch,
shows all of it and runs it only once the person approved it, once for the
whole batch, and never while an upgrade is under way.  What it did and the
checks run again go back to the model, which may write another.  Without a
terminal, or with --check, the script is only written, for a person to read
and run.  Everything sent is masked first, the person's own words too.  The
session is kept in memory; once a step of a script ran it is also journaled
in <log dir>/doctor-ai-<time>.log.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, TextIO

from flocks.doctor import diagnostics, repair_script
from flocks.doctor.diagnostics import child_environment
from flocks.doctor.llm import Chat, ModelEndpoint, ModelError, ToolCall
from flocks.doctor.model import Context, home_relative

MAX_STEPS = 40
TOOL_OUTPUT_LIMIT = 12_000
FILE_READ_DEFAULT = 20_000
FILE_READ_LIMIT = 60_000
SEARCH_SECONDS = 10
BATCH_STEPS_LIMIT = 20
SCRIPT_BATCHES_LIMIT = 10
SCRIPT_STEPS_LIMIT = 60
# How much of what a script printed goes back to the model.
SCRIPT_OUTPUT_LIMIT = 6_000
_RULE_BATCH_ID = re.compile(r"[a-z][a-z0-9_\-]{0,40}")
# Colours a command printed (PowerShell's errors among them): not for the model.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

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

# Commands a repair script never holds, approved or not.  sudo it may: the person runs
# the script, sees every command of the batch first, and sudo asks for the password itself.
_REFUSED_COMMANDS = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*(/|~|\$HOME)(\s|$|/\*)"), "不删根目录或主目录"),
    (re.compile(r"\b(mkfs|fdisk|diskutil\s+erase|shutdown|reboot|halt)\b"), "不碰磁盘分区、不关机重启"),
    (re.compile(r"\bdd\b.*\bof=/dev/"), "不写设备"),
    *[(pattern, "不下载脚本直接执行") for pattern in (
        # piped into an interpreter, sudo / env / a path in front of it or not
        re.compile(r"\b(curl|wget)\b[^|]*\|\s*((\S*/)?(sudo|doas|env)\b(\s+-{1,2}\S+(\s+[^\s-]\S*)?)*\s+)*"
                   r"(\S*/)?(sh|bash|zsh|dash|ksh|python[0-9.]*)\b"),
        # handed to one: bash -c "$(curl …)", bash <(curl …)
        re.compile(r"\b(sh|bash|zsh|dash|ksh|python[0-9.]*)\s+(-\S+\s+)*[\"']?(\$\(|`|<\()\s*(curl|wget)\b"),
    )],
    (re.compile(r":\(\)\s*\{"), "不执行 fork 炸弹"),
]
_WINDOWS_SUDO = (repair_script.SUDO,
                 "Windows 上不提权：要管理员权限的步骤写进结论，让人在管理员终端里执行")


def _refusals() -> list:
    return [_WINDOWS_SUDO, *_REFUSED_COMMANDS] if sys.platform == "win32" else list(_REFUSED_COMMANDS)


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
    # The enterprise core, when it runs the model's repair scripts itself (a managed install at a terminal).
    core: Optional["CoreChannel"] = None


@dataclass
class Outcome:
    resolved: bool = False
    summary: str = ""
    executed: int = 0  # batches that ran to the end
    failed: int = 0
    declined: int = 0
    changed: bool = False  # a step of a batch ran, whether or not the batch got to its end
    proposals: list = field(default_factory=list)  # plans not run here: a script to run later, or the core's list
    scripts: list = field(default_factory=list)  # every repair script written, as plan records with "script", "run"
    findings: Optional[list] = None  # the checks as last run again (the enterprise core's JSON findings)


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
                     + "。别的命令都不能直接跑：要改东西用 propose_repair_script。"),
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string", "enum": list(diagnostics.DIAGNOSTICS)},
         "unit": {"type": "string", "description": "service_logs、service_unit：服务单元名或 launchd 标签（名字里有 flocks 或 postgres）"},
         "user": {"type": "boolean", "description": "service_logs、service_unit：是不是用户级单元（systemctl --user）"},
         "lines": {"type": "integer", "description": "service_logs：最后多少行，默认 200，最多 500"},
         "packages": {"type": "array", "items": {"type": "string"}, "description": "python_packages：只看这几个包"},
         "port": {"type": "integer", "description": "service_probe：要探的本机端口"}},
         "required": ["name"]}},
    {"name": "propose_repair_script",
     "description": ("把要改动机器的操作（删、移、写文件、改权限、装依赖、启停服务、改数据库都算）写成一份修复脚本。"
                     "doctor 把它存成文件（Linux、macOS 是 sh，Windows 是 PowerShell），在终端里直接运行："
                     "脚本按顺序一批一批来，每一批执行前把整批列给用户，用户确认一次才执行；有一步失败就停下，后面的批次不执行。"
                     "运行结果和改动后重新跑的规则检查会返回给你，没修好可以再提一份。"
                     "一批只放为同一个目的服务的步骤；动数据库或删数据前先放一步备份；"
                     "每一步在程序目录里单独起一个 shell 执行（cd、变量不会带到下一步）。"
                     "规则检查结果里带 batch 的问题，用 rule_batch 让 doctor 自己执行那个修复批次，不用自己拼命令。"
                     "要 root 的步骤（文件属主成了 root、系统级服务）可以用 sudo，单独放一批。"
                     "服务起不来时，最后一批放启动服务（flocks start）再看状态，启动的报错会随结果返回给你。"),
     "parameters": {"type": "object", "properties": {
         "title": {"type": "string", "description": "这份脚本修什么，一句话"},
         "cause": {"type": "string", "description": "查到的原因，根据什么判断的"},
         "batches": {"type": "array", "description": f"按执行顺序排的改动批次，最多 {SCRIPT_BATCHES_LIMIT} 批",
                     "items": {"type": "object", "properties": {
                         "title": {"type": "string", "description": "这一批做什么，一句话"},
                         "purpose": {"type": "string", "description": "为什么要这样改"},
                         "reversible": {"type": "boolean", "description": "做完能不能撤回"},
                         "steps": {"type": "array", "description": f"最多 {BATCH_STEPS_LIMIT} 步", "items": {
                             "type": "object", "properties": {
                                 "command": {"type": "string",
                                             "description": "执行的一条命令（Linux、macOS 是 sh，Windows 是 PowerShell）"},
                                 "rule_batch": {"type": "string",
                                                "description": "不写 command，改由 doctor 执行规则检查结果里这个 batch（填它的 id）"},
                                 "explain": {"type": "string", "description": "这一步做什么"}},
                             "required": ["explain"]}}},
                         "required": ["title", "purpose", "reversible", "steps"]}}},
         "required": ["title", "cause", "batches"]}},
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
    if settings.managed and settings.core is not None:
        facts.append("修复脚本由企业版核心写好，以运行 flocks doctor 的账号（系统安装是 root）在这个终端里运行；"
                     "程序目录里的发布是只读、带签名的，不要改里面的文件；启停服务用核心的 flocks start / stop / restart，"
                     "续做或退回没做完的升级切换用规则检查结果里的 batch（rule_batch）；"
                     "数据、配置、日志属于服务账号，改了属主要还给它（规则检查结果和第一条消息里有服务账号）")
    elif settings.diagnose_only and settings.managed:
        facts.append("这次只诊断：propose_repair_script 不会执行也不存成文件，提出的改动会写进结论")
    elif settings.diagnose_only:
        facts.append("这次只诊断：propose_repair_script 只把脚本存成文件、不运行，让人检查后自己运行")
    return (
        "你是 Flocks 的安装、升级和运行故障排查助手，通过 flocks doctor 在用户的机器上工作，服务可能没在运行。\n"
        "做法：先用只读工具查清原因（规则检查结果、日志、配置、目录、进程、端口），再给出最小的修法。"
        "目标是让服务能正常启动、正常使用。要改动机器时只能用 propose_repair_script，把所有改动按先后放进一份修复脚本，"
        "为同一个目的服务的改动放成一批，写清每一步做什么、能不能撤回；用户对每一批确认一次再执行，跳过了就换别的办法或结束。"
        "不删除会话、配置、数据库这些用户数据，除非是唯一的办法而且先备份。"
        "不要索取或输出密钥，工具输出里的密钥已经遮掉。要 root 的步骤才用 sudo。查清并处理完，或确定修不了时，调用 finish。"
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
        self.scripts = 0
        self._quit = False
        # The doctor's own repair batches a script may run by id: those the latest checks planned.
        self._rule_batches = _batch_ids(settings.findings)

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
                if call.name == "propose_repair_script" and self._quit:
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
            "propose_repair_script": self._tool_propose_repair_script,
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
        findings = self.settings.recheck()
        self._rule_batches, self.outcome.findings = _batch_ids(findings), findings
        return json.dumps(findings, ensure_ascii=False, indent=1)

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

    def _plan(self, arguments: dict) -> repair_script.Plan:
        """The model's batches as a plan the doctor writes out, or :class:`ToolRefused` saying what is wrong."""
        return build_plan(arguments, mask(self.settings.problem.strip()), self._rule_step)

    def _rule_step(self, rule: str, explain: str) -> repair_script.Step:
        if self.settings.managed and self.settings.core is None:
            raise ToolRefused("企业版的修复批次由企业版核心执行，这次不能写进脚本：写进结论")
        if self.settings.core is not None:
            # As the person reads it here; the core writes its own command line into the script.
            return rule_step(rule, explain, self._rule_batches,
                             lambda batch: f"flocks doctor --only {batch} --yes --no-ai")
        return rule_step(rule, explain, self._rule_batches,
                         lambda batch: repair_script.rule_batch_command(self.context.python, batch))

    def _show_plan(self, plan: repair_script.Plan, heading: str) -> None:
        self.say("")
        self.say(heading)
        if plan.cause:
            for line in plan.cause.splitlines():
                self.say(f"      {line}")
        for index, batch in enumerate(plan.batches, 1):
            notes = ["要管理员权限" if batch.needs_root else "", "可以撤回" if batch.reversible else "不能撤回"]
            self.say(f"      {index}. {batch.title}（{'，'.join(note for note in notes if note)}）")
            for step in batch.steps:
                self.say(f"           $ {step.command}")

    def _tool_propose_repair_script(self, arguments: dict) -> str:
        plan = self._plan(arguments)
        self.scripts += 1
        record = plan.record()
        self.journal(f"script proposed {json.dumps(record, ensure_ascii=False)}")
        if self.settings.managed and self.settings.core is not None:
            return self._run_by_core(arguments, plan, record)
        if self.settings.managed:
            # Without the core to run it (--check, no terminal) nothing is written: a script run
            # beside the core would get past its own gates.  The plan goes into the conclusion.
            self._show_plan(plan, f"[模型提议 {self.scripts}] {plan.title}")
            self.outcome.proposals.append(record)
            self.say("      这次只诊断，没有执行；结论里会列出来。")
            return "没有执行：这次只诊断（企业版核心管理的安装）。把这些改动写进结论，让管理员处理。"
        try:
            path = repair_script.write(plan, self.context)
        except OSError as error:
            raise ToolRefused(f"{error}；把改动写进结论") from error
        record["script"] = str(path)
        record["run"] = repair_script.run_hint(path)
        self.outcome.scripts.append(record)
        self._show_plan(plan, f"[修复脚本 {self.scripts}] {plan.title}：{len(plan.batches)} 批改动，"
                              f"存在 {home_relative(path)}")
        if self.settings.diagnose_only or not self.interactive:
            self.outcome.proposals.append(record)
            self.say(f"      这次只诊断，没有运行；检查后自己运行：{record['run']}")
            return (f"没有运行：这次只诊断（不是终端，或用了 --check）。修复脚本存在 {path}，"
                    f"结论里写上让人检查后运行 {record['run']}。")
        blocked = self._blocked(record)
        if blocked:
            return blocked
        if not self.journal_written:
            self.say(f"      运行后，这次排查的经过会记到 {home_relative(self.journal_path)}")
        self.say("      现在运行：每一批改动前会停下来问你（q 退出，脚本留着，以后可以检查后再运行）")
        return self._run_script(path, plan)

    def _blocked(self, record: dict) -> str:
        """While an upgrade is under way nothing is changed, as the rules' batches are held."""
        reason = self.settings.upgrade_gate() if self.settings.upgrade_gate is not None else ""
        if not reason:
            return ""
        self.outcome.proposals.append(record)
        self.journal(f"script held: {reason}")
        self.say(f"      现在不能运行：{reason}。脚本留着，等升级结束后再运行：{record.get('run', '')}")
        return (f"没有运行：{reason}。升级进行中不改动这台机器：修复脚本存在 {record.get('script', '')}，"
                "结论里写上等升级结束后再运行。")

    def _run_script(self, path: Path, plan: repair_script.Plan) -> str:
        log = repair_script.companion(path, "log")
        try:
            offset = log.stat().st_size
        except OSError:
            offset = 0
        argv = repair_script.run_command(path, "-NoCheck" if repair_script.windows() else "--no-check")
        terminal = _terminal_input(self.stdin)
        interrupted = False
        try:
            if terminal is not None:
                # The script asks the person itself, in the terminal the doctor runs in.
                completed = subprocess.run(argv, cwd=str(self.context.install_root), env=child_environment(),
                                           stdin=terminal)
            else:
                completed = subprocess.run(argv, cwd=str(self.context.install_root), env=child_environment(),
                                           input=self.stdin.read(), capture_output=True, text=True,
                                           encoding="utf-8", errors="replace")
                for line in ((completed.stdout or "") + (completed.stderr or "")).splitlines():
                    self.say(line)
            code = completed.returncode
        except KeyboardInterrupt:
            interrupted, code = True, 130
        except OSError as error:
            self.say(f"      修复脚本没能运行：{error}")
            return f"修复脚本没能运行：{error}。结论里写上让人自己运行 {repair_script.run_hint(path)}。"
        return self._account(path, plan, code, repair_script.read_results(path), interrupted,
                             _read_from(log, offset), None)

    def _run_by_core(self, arguments: dict, plan: repair_script.Plan, record: dict) -> str:
        """The core writes the script out of the same arguments, as root, and runs it at this terminal."""
        self._show_plan(plan, f"[修复脚本 {self.scripts}] {plan.title}：{len(plan.batches)} 批改动，交给企业版核心写好并运行")
        if not self.journal_written:
            self.say(f"      运行后，这次排查的经过会记到 {home_relative(self.journal_path)}")
        self.say("      每一批改动前会停下来问你（q 退出，脚本留着，以后可以检查后再运行）")
        try:
            reply = self.settings.core.request({"type": "script", "arguments": arguments, "problem": plan.problem,
                                                "rule_batches": sorted(self._rule_batches)})
        except KeyboardInterrupt:
            # Ctrl-C reached the script the core runs as well: part of a batch may have run.
            self._quit = self.outcome.changed = True
            self._keep_journal()
            self.say("      已中断：脚本可能只执行了一部分，再运行 flocks doctor 看现在的状态")
            return "用户按 Ctrl-C 中断了脚本，排查到此结束。"
        except (OSError, ValueError) as error:
            self.say(f"      企业版核心没能运行修复脚本：{error}")
            self.outcome.proposals.append(record)
            return f"企业版核心没能运行修复脚本：{error}。把这些改动写进结论，让管理员处理。"
        if reply.get("error"):
            raise ToolRefused(str(reply["error"]))
        path = Path(str(reply.get("path") or ""))
        record["script"], record["run"] = str(path), str(reply.get("run") or "")
        self.outcome.scripts.append(record)
        if not reply.get("ran"):  # written, but held: an upgrade under way, or it could not start
            self.outcome.proposals.append(record)
            reason = str(reply.get("reason") or "没有运行")
            self.say(f"      {reason}。脚本留着：{record['run']}")
            return f"没有运行：{reason}。修复脚本存在 {path}，结论里写上让人检查后运行 {record['run']}。"
        code = int(reply.get("code") or 0)
        results = repair_script.parse_results(str(reply.get("status") or ""))
        findings = reply.get("findings") if isinstance(reply.get("findings"), list) else None
        return self._account(path, plan, code, results, False, str(reply.get("log") or ""), findings)

    def _account(self, path: Path, plan: repair_script.Plan, code: int, results: repair_script.Results,
                 interrupted: bool, output: str, findings: Optional[list]) -> str:
        """How the run went, kept and told to the model."""
        if results.changed or interrupted:
            self.outcome.changed = True
            self._keep_journal()
        self.outcome.executed += results.count("done")
        self.outcome.failed += results.count("failed")
        self.outcome.declined += results.count("skipped")
        self.journal(f"script ran exit={code} end={results.end or '-'} batches={results.batches} steps={results.steps}")
        if interrupted or results.end in ("quit", "interrupted"):
            self._quit = True
        if interrupted:
            self.say(f"      已中断：脚本可能只执行了一部分，输出在 {home_relative(repair_script.companion(path, 'log'))}")
        if findings is None and results.changed and self.settings.recheck is not None:
            findings = self.settings.recheck()
        return self._script_report(path, plan, code, results, interrupted, output, findings)

    def _script_report(self, path: Path, plan: repair_script.Plan, code: int, results: repair_script.Results,
                       interrupted: bool, output: str, findings: Optional[list]) -> str:
        states = {"done": "执行完了", "skipped": "用户跳过了", "failed": "有一步失败", "blocked": "被升级门禁挡住，没有执行（原因见脚本的输出）",
                  "quit": "用户选了退出", "started": "开始执行后被中断"}
        lines = [f"修复脚本 {path} 运行结束，退出码 {code}："]
        for index, batch in enumerate(plan.batches, 1):
            state = states.get(results.batches.get(index, ""), "没有轮到")
            failed = [f"第 {step} 步退出码 {exit_code}" for batch_index, step, exit_code in results.steps
                      if batch_index == index and exit_code != 0]
            lines.append(f"- 第 {index} 批「{batch.title}」：{state}" + (f"（{'，'.join(failed)}）" if failed else ""))
        if interrupted:
            lines.append("用户按 Ctrl-C 中断了脚本，排查到此结束。")
        elif results.end == "quit":
            lines.append("用户在脚本里选了退出，排查到此结束。")
        lines.append("\n脚本的输出：\n" + (_clip(mask(output), SCRIPT_OUTPUT_LIMIT) or "（没有输出）"))
        if findings is not None:
            self._rule_batches, self.outcome.findings = _batch_ids(findings), findings
            lines.append("\n改动后重新跑的规则检查（JSON）：\n" + json.dumps(findings, ensure_ascii=False, indent=1))
        lines.append("\n没修好就查原因再提一份修复脚本；修好了或者确定修不了，调用 finish。")
        return "\n".join(lines)


def _batch_ids(findings: list) -> set:
    return {str(item["batch"]) for item in findings or [] if isinstance(item, dict) and item.get("batch")}


def build_plan(arguments: dict, problem: str,
               rule: Callable[[str, str], repair_script.Step]) -> repair_script.Plan:
    """*arguments* of propose_repair_script as a plan, or :class:`ToolRefused` saying what is wrong.

    *rule* turns a step naming one of the doctor's batches into the step that runs it.  The
    enterprise core builds the plan again from the same arguments before it writes the script."""
    title = str(arguments.get("title") or "").strip() or "模型提议的修复"
    raw_batches = arguments.get("batches") if isinstance(arguments.get("batches"), list) else []
    raw_batches = [raw for raw in raw_batches if isinstance(raw, dict)]
    if not raw_batches:
        raise ToolRefused("至少要有一批改动")
    if len(raw_batches) > SCRIPT_BATCHES_LIMIT:
        raise ToolRefused(f"一份脚本最多 {SCRIPT_BATCHES_LIMIT} 批，合并或分两次提")
    batches = []
    for number, raw in enumerate(raw_batches, 1):
        name = str(raw.get("title") or "").strip() or f"第 {number} 批"
        steps = []
        for raw_step in raw.get("steps") if isinstance(raw.get("steps"), list) else []:
            if not isinstance(raw_step, dict):
                continue
            explain = str(raw_step.get("explain") or "").strip()
            batch_id = str(raw_step.get("rule_batch") or "").strip()
            if batch_id:
                steps.append(rule(batch_id, explain))
                continue
            command = str(raw_step.get("command") or "").strip()
            if not command:  # a step the person reads but the script would leave out
                raise ToolRefused(f"「{name}」里「{explain[:60] or '有一步'}」没有命令：每一步都要有 command 或 rule_batch")
            for pattern, reason in _refusals():
                if pattern.search(command):
                    raise ToolRefused(f"{reason}（{command[:120]}）")
            steps.append(repair_script.Step(explain, command))
        if not steps:
            raise ToolRefused(f"「{name}」这一批没有能执行的步骤")
        if len(steps) > BATCH_STEPS_LIMIT:
            raise ToolRefused(f"一批最多 {BATCH_STEPS_LIMIT} 步，「{name}」拆开提")
        batches.append(repair_script.ScriptBatch(name, str(raw.get("purpose") or "").strip(),
                                                 bool(raw.get("reversible")), steps))
    if sum(len(batch.steps) for batch in batches) > SCRIPT_STEPS_LIMIT:
        raise ToolRefused(f"一份脚本最多 {SCRIPT_STEPS_LIMIT} 步，分两次提")
    return repair_script.Plan(title, str(arguments.get("cause") or "").strip(), problem, batches)


def rule_step(batch_id: str, explain: str, known: set, command: Callable[[str], str]) -> repair_script.Step:
    """A step that runs the doctor's own batch *batch_id*, when the latest checks planned it."""
    if batch_id == "deps" and repair_script.windows():
        # flocks.exe holds its own files there, so the doctor hands this batch to a process that
        # outlives it: the script would go on before the dependencies are back.
        raise ToolRefused("Windows 上依赖批次（deps）不能写进脚本：结论里让人先单独运行 flocks doctor 修依赖，再重跑 doctor --ai")
    if not _RULE_BATCH_ID.fullmatch(batch_id) or batch_id not in known:
        listed = "、".join(sorted(known)) or "没有"
        raise ToolRefused(f"规则检查现在没有叫 {batch_id} 的修复批次（现在有：{listed}）")
    return repair_script.Step(explain or f"执行 doctor 自己的修复批次 {batch_id}", command(batch_id), batch_id)


class CoreChannel:
    """The enterprise core's side of a model session it started: it writes the script out of a
    plan and runs it as the person who ran ``flocks doctor`` (root on a system install), then
    answers with how the run went.  One JSON line each way, over two descriptors it handed down."""

    def __init__(self, write_fd: int, read_fd: int):
        for descriptor in (write_fd, read_fd):
            os.set_inheritable(descriptor, False)  # not the diagnostics' or anyone else's
        self._out = os.fdopen(write_fd, "w", encoding="utf-8")
        self._in = os.fdopen(read_fd, "r", encoding="utf-8")

    @classmethod
    def from_environment(cls, value: str) -> Optional["CoreChannel"]:
        try:
            write_fd, read_fd = (int(part) for part in value.split(","))
            return cls(write_fd, read_fd)
        except (ValueError, OSError):
            return None

    def request(self, message: dict) -> dict:
        self._out.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._out.flush()
        line = self._in.readline()
        if not line:
            raise OSError("企业版核心没有回应")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ValueError("企业版核心的回应不是一个对象")
        return reply


def _terminal_input(stream) -> Optional[int]:
    """The descriptor of *stream* when it is a terminal the script can ask in itself."""
    try:
        descriptor = stream.fileno()
        return descriptor if os.isatty(descriptor) else None
    except (AttributeError, OSError, ValueError):
        return None


def _read_from(path: Path, offset: int) -> str:
    """What a script appended to its log during this run (the tail of it when it is long)."""
    try:
        with open(path, "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            start = max(offset, size - 4 * SCRIPT_OUTPUT_LIMIT)
            stream.seek(start)
            return _ANSI.sub("", stream.read().decode("utf-8-sig", "replace"))
    except OSError:
        return ""
