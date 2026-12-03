"""The fixed diagnostics ``flocks doctor --ai`` lets the model run.

The model names one and, for a few, a service unit, package names, a line
count or a port; the doctor builds the command from those itself, after
checking each against a pattern.  None of them changes anything: no command
among them keeps state, git runs without optional locks or an fsmonitor,
npm is not run at all (its version is read from its package.json), Python
runs isolated and writes no bytecode.  What they print is masked by the
session before it goes anywhere.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from flocks.doctor.model import Context, home_relative

TIMEOUT_SECONDS = 30
JOURNAL_LINES = 200
JOURNAL_LINES_LIMIT = 500

# A unit or launchd job named like one of flocks'; whether it is this installation's is
# checked as well (its definition names the installation, or the core said so).  No
# leading "-": a name is never taken for an option (systemctl -H<host> reaches another machine).
_SERVICE = re.compile(r"(?!-)[A-Za-z0-9@._\-]*flocks[A-Za-z0-9@._\-]*")
_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,99}")
# The programs flocks runs as; a shell or an editor with flocks in its arguments is not one of them.
_OWN_PROGRAMS = re.compile(r"(?i)(python[\d.]*|node|uv|uvicorn|postgres:?|postmaster|flocks|flockspro-go|bun)(\.exe)?")
_EXTRA_PATH = (Path.home() / ".local" / "bin", Path("/usr/local/bin"), Path("/opt/homebrew/bin"), Path("/usr/sbin"),
               Path("/sbin"))
# Settings of the doctor's own process that decide how Python, uv and the model are reached.
_SETTING_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy",
                  "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "PYTHONPATH", "PYTHONHOME",
                  "VIRTUAL_ENV", "UV_PYTHON", "UV_PROJECT_ENVIRONMENT", "UV_INDEX_URL", "UV_DEFAULT_INDEX",
                  "FLOCKS_ROOT", "FLOCKS_DEPLOY_MODE", "LANG", "LC_ALL")

DIAGNOSTICS = {
    "processes": "和 flocks 有关的进程（PID、父进程、账号、运行时长、内存、命令行）",
    "listening_ports": "本机在监听的 TCP 端口和占着端口的进程",
    "service_probe": ("问一下这份安装的 daemon 状态，并对服务端口发只读的 GET /api/health，只报状态码"
                      "（端口上可能是别的应用，不带回应内容）；port 可以指定别的端口"),
    "database_summary": "flocks.db 的表结构、每张表的行数和库的基本信息（不带表里的数据）",
    "disk_space": "程序、数据、日志、临时目录所在磁盘的剩余空间和 inode",
    "python_env": "运行时 Python 的版本、路径、sys.path、SSL 和证书路径、编码，以及 doctor 进程的代理、证书设置",
    "python_packages": "运行时 Python 里装了哪些包、什么版本，同名的包是否装了多份（packages 只看这几个）",
    "tool_versions": "uv、node、npm、git、flocks 在 PATH 里的位置和版本",
    "git_state": "程序目录是 git 源码时：分支、提交、改过的文件、最近 5 个提交",
    "service_logs": ("Linux：journalctl 里这份安装的一个服务单元最近的日志（unit 是单元名，user 表示用户级单元，"
                     "lines 行数）；单元要能确认是这份安装的"),
    "service_unit": ("这份安装的一个服务的状态和定义：Linux 是 systemctl status 和 cat，macOS 是 launchctl print"
                     "（unit 是单元名或标签）；要能确认是这份安装的"),
}


class Refused(Exception):
    """A diagnostic the doctor does not run as asked; the reason goes back to the model."""


def child_environment() -> dict:
    """This process's environment without what its ``.env`` added: a command it starts sees
    the machine as a person's shell does, and a step that starts flocks again lets it load
    the ``.env`` as the batch left it."""
    # Nor the doctor's own: the model's key, and what the enterprise core handed over.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("FLOCKS_DOCTOR_")}
    try:
        from flocks import startup_env

        for key in startup_env.added_keys():
            environment.pop(key, None)
    except Exception:
        pass
    return environment


def _search_path(environment: dict) -> str:
    return os.pathsep.join([environment.get("PATH", ""), *(str(path) for path in _EXTRA_PATH)])


def _which(name: str, environment: dict) -> str:
    return shutil.which(name, path=_search_path(environment)) or ""


def _run(argv: list[str], *, environment: dict | None = None, timeout: int = TIMEOUT_SECONDS) -> tuple[int, str]:
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=timeout, stdin=subprocess.DEVNULL,
                                   env=environment if environment is not None else child_environment())
    except subprocess.TimeoutExpired:
        return -1, f"{timeout} 秒没跑完，已经停掉"
    except OSError as exc:
        return -1, f"启动不了 {argv[0]}：{exc}"
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


def _shown(code: int, output: str) -> str:
    return output if code == 0 else f"退出码 {code}\n{output}"


def _powershell() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell"


def _service(arguments: dict) -> str:
    unit = str(arguments.get("unit") or "").strip()
    if not _SERVICE.fullmatch(unit):
        raise Refused("unit 要是这份安装的服务单元名或 launchd 标签（名字里有 flocks），比如 flockspro-go.service")
    return unit


def _names_this_installation(context: Context, text: str) -> bool:
    return any(str(path) in text for path in (context.install_root, context.flocks_root) if str(path) not in ("", "/"))


def _confirm_unit(context: Context, unit: str, user: bool, known: frozenset, environment: dict) -> None:
    """*unit* is this installation's: the core named it, or its definition names the installation."""
    if unit in known:
        return
    systemctl = _which("systemctl", environment)
    if systemctl:
        code, output = _run([systemctl, *(["--user"] if user else []), "show", "--no-pager", "-p", "ExecStart",
                             "-p", "WorkingDirectory", "-p", "EnvironmentFiles", "--", unit], environment=environment)
        if code == 0 and _names_this_installation(context, output):
            return
    raise Refused(f"没法确认 {unit} 是这份安装的服务（它的定义里没有 {context.install_root} 或 {context.flocks_root}），不看")


# ------------------------------------------------------------------ #
# The diagnostics
# ------------------------------------------------------------------ #


def processes(context: Context, arguments: dict) -> str:
    if sys.platform == "win32":
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'flocks' -and "
                  "($_.Name -match '^(python|node|uv|uvicorn|postgres|flocks|bun)' -or $_.ExecutablePath -match 'flocks') } | "
                  "Select-Object ProcessId,ParentProcessId,CreationDate,WorkingSetSize,CommandLine | Format-List")
        return _shown(*_run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", script]))
    code, output = _run(["ps", "-axo", "pid=,ppid=,user=,etime=,rss=,command="])
    if code != 0:
        return _shown(code, output)
    rows = []
    for line in output.splitlines():
        fields = line.split(None, 5)
        if len(fields) == 6 and fields[0].isdigit() and int(fields[0]) != os.getpid() and _flocks_process(fields[5]):
            rows.append(line.strip())
    if not rows:
        return "没有和 flocks 有关的进程在跑"
    return "PID PPID 账号 运行时长 内存(KB) 命令行\n" + "\n".join(rows)


def _flocks_process(command: str) -> bool:
    program = command.split(None, 1)[0] if command.strip() else ""
    return "flocks" in command.lower() and ("flocks" in program.lower()
                                            or _OWN_PROGRAMS.fullmatch(os.path.basename(program)) is not None)


def listening_ports(context: Context, arguments: dict) -> str:
    environment = child_environment()
    if sys.platform == "win32":
        code, output = _run(["netstat", "-ano", "-p", "TCP"])
        rows = [line for line in output.splitlines() if "LISTEN" in line.upper()]
        return "\n".join(rows) if code == 0 and rows else _shown(code, output)
    if sys.platform == "darwin":
        lsof = _which("lsof", environment)
        if not lsof:
            raise Refused("这台机器没有 lsof")
        return _shown(*_run([lsof, "-nP", "-iTCP", "-sTCP:LISTEN"], environment=environment))
    ss = _which("ss", environment)
    if ss:
        return _shown(*_run([ss, "-ltnp"], environment=environment))
    netstat = _which("netstat", environment)
    if not netstat:
        raise Refused("这台机器没有 ss，也没有 netstat")
    return _shown(*_run([netstat, "-ltnp"], environment=environment))


def _health(port: int) -> str:
    """The status a port answers GET /api/health with; never what it answers: whatever holds
    the port may not be flocks (another application on the configured port is one of the
    things being looked for)."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/api/health", headers={"Accept": "application/json"})
        response = connection.getresponse()
        server = response.getheader("Server") or ""
        return (f"GET http://127.0.0.1:{port}/api/health -> HTTP {response.status} {response.reason}"
                + (f"（Server: {server[:60]}）" if server else ""))
    except (OSError, http.client.HTTPException) as exc:
        return f"GET http://127.0.0.1:{port}/api/health 失败：{exc}"
    finally:
        connection.close()


def service_probe(context: Context, arguments: dict) -> str:
    from flocks.doctor import environment

    lines = []
    status = None
    try:
        status = environment.read_daemon_status(context)
    except OSError as exc:
        lines.append(f"daemon 的控制接口打不开：{exc}")
    else:
        lines.append("daemon 没有应答（没在运行，或者不是 flocks start 起的）" if status is None
                     else "daemon 的状态：" + json.dumps(status, ensure_ascii=False)[:4000])
    backend = status.get("backend") if isinstance(status, dict) and isinstance(status.get("backend"), dict) else {}
    own = [value for value in (backend.get("port"), context.service.backend_port if context.service is not None else None)
           if isinstance(value, int)]
    raw = arguments.get("port")
    asked = None
    if raw not in (None, ""):
        try:
            asked = int(raw)
        except (TypeError, ValueError):
            asked = 0
        if not 0 < asked < 65536:
            raise Refused("port 要是 1～65535 的整数")
    if not own and asked is None:
        lines.append("不知道服务在哪个端口：先看 listening_ports，再带 port 探一次")
    for port in dict.fromkeys([*own, *([asked] if asked is not None else [])]):
        lines.append(_health(port))
    if len(lines) > 1:
        lines.append("（只看状态码，不带回应内容：端口上不一定是 flocks）")
    return "\n".join(lines)


def _size(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1024 or unit == "TB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024
    return f"{count:.1f} TB"


def disk_space(context: Context, arguments: dict) -> str:
    from flocks.doctor.checks import temp_directories

    places = [("程序目录", context.install_root), ("运行时根", context.flocks_root), ("数据", context.data_dir),
              ("日志", context.log_dir), *[("临时目录", path) for path in temp_directories()]]
    rows = []
    for label, path in places:
        probe = path
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            usage = shutil.disk_usage(probe)
        except OSError as exc:
            rows.append(f"{label} {home_relative(path)}：读不出（{exc}）")
            continue
        line = (f"{label} {home_relative(path)}：剩 {_size(usage.free)}，共 {_size(usage.total)}"
                f"（已用 {usage.used * 100 // max(usage.total, 1)}%）")
        if hasattr(os, "statvfs"):
            try:
                vfs = os.statvfs(probe)
            except OSError:
                vfs = None
            if vfs is not None and vfs.f_files:
                line += f"，inode 剩 {vfs.f_favail}/{vfs.f_files}"
        rows.append(line)
    return "\n".join(rows)


_PYTHON_ENV = r"""
import json, locale, platform, ssl, sys, sysconfig
paths = ssl.get_default_verify_paths()
print(json.dumps({
    "version": sys.version, "executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix,
    "platform": platform.platform(), "purelib": sysconfig.get_paths().get("purelib"), "path": sys.path,
    "openssl": ssl.OPENSSL_VERSION,
    "default_verify_paths": {"cafile": paths.cafile, "capath": paths.capath,
                             "openssl_cafile": paths.openssl_cafile, "openssl_capath": paths.openssl_capath},
    "filesystem_encoding": sys.getfilesystemencoding(), "preferred_encoding": locale.getpreferredencoding(False),
    "utf8_mode": sys.flags.utf8_mode,
}, ensure_ascii=False, indent=1))
"""

_PYTHON_PACKAGES = r"""
import importlib.metadata as metadata, sys
wanted = {name.lower().replace("_", "-") for name in sys.argv[1:]}
rows, copies = [], {}
for dist in metadata.distributions():
    try:
        name = dist.metadata["Name"] or "?"
    except Exception:
        name = "?"
    key = name.lower().replace("_", "-")
    if wanted and key not in wanted:
        continue
    copies[key] = copies.get(key, 0) + 1
    rows.append((key, name, dist.version, str(dist.locate_file(""))))
for key, name, version, where in sorted(rows):
    line = f"{name}=={version}"
    if wanted or copies[key] > 1:
        line += f"  {where}"
    if copies[key] > 1:
        line += "  （同名的包装了不止一份）"
    print(line)
missing = sorted(wanted - set(copies))
if missing:
    print("没装：" + "、".join(missing))
"""


def _runtime_python(context: Context, code: str, arguments: list[str]) -> str:
    python = context.python
    if not python.is_file():
        raise Refused(f"运行时的 Python（{python}）不在")
    environment = {**child_environment(), "PYTHONDONTWRITEBYTECODE": "1"}
    return _shown(*_run([str(python), "-I", "-B", "-c", code, *arguments], environment=environment))


def python_env(context: Context, arguments: dict) -> str:
    from flocks.doctor.checks import _redact_url

    # Of an index or a proxy only the scheme and the host: a private index carries its token in the path.
    settings = [f"{name}={_redact_url(os.environ[name]) if '://' in os.environ[name] else os.environ[name]}"
                for name in _SETTING_NAMES if os.environ.get(name)]
    return (f"运行时的 Python（{context.python}）：\n" + _runtime_python(context, _PYTHON_ENV, [])
            + "\ndoctor 进程的设置：\n" + ("\n".join(settings) or "（代理、证书、Python 相关的都没设）"))


def python_packages(context: Context, arguments: dict) -> str:
    names = arguments.get("packages") or []
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or len(names) > 50:
        raise Refused("packages 要是包名的列表（最多 50 个）")
    names = [str(name).strip() for name in names if str(name).strip()]
    bad = [name for name in names if not _PACKAGE.fullmatch(name)]
    if bad:
        raise Refused(f"{bad[0]} 不像包名")
    return _runtime_python(context, _PYTHON_PACKAGES, names)


def _npm_version(npm: str) -> str:
    """npm's version from its package.json: run, npm writes a log file and checks for updates."""
    real = Path(os.path.realpath(npm))
    for manifest in (real.parent.parent / "package.json", Path(npm).parent / "node_modules" / "npm" / "package.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("name") == "npm":
            return str(data.get("version") or "?")
    return "版本读不出"


def _first_line(path: str) -> str:
    try:
        with open(path, "rb") as stream:
            head = stream.read(300)
    except OSError:
        return ""
    if not head.startswith(b"#!"):
        return ""
    return head.splitlines()[0].decode("utf-8", "replace")


def tool_versions(context: Context, arguments: dict) -> str:
    environment = child_environment()
    rows = []
    for name in ("uv", "node", "git"):
        found = _which(name, environment)
        if not found:
            rows.append(f"{name}：PATH 里没有")
            continue
        code, output = _run([found, "--version"], environment=environment, timeout=20)
        version = output.strip().splitlines()[0] if output.strip() else ""
        rows.append(f"{name}：{found}  {version if code == 0 else f'退出码 {code} {version}'}")
    npm = _which("npm", environment)
    rows.append(f"npm：{npm}  {_npm_version(npm)}" if npm else "npm：PATH 里没有")
    flocks = _which("flocks", environment)
    if flocks:
        real = os.path.realpath(flocks)
        line = f"flocks：{flocks}" + (f" -> {real}" if real != flocks else "")
        shebang = _first_line(real)
        rows.append(line + (f"  （{shebang}）" if shebang else ""))
    else:
        rows.append("flocks：PATH 里没有")
    rows.append(f"PATH={environment.get('PATH', '')}")
    return "\n".join(rows)


def git_state(context: Context, arguments: dict) -> str:
    root = context.install_root
    if not (root / ".git").exists():
        return f"{home_relative(root)} 不是 git 源码目录"
    environment = {**child_environment(), "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
                   "PAGER": "cat"}
    git = _which("git", environment)
    if not git:
        raise Refused("这台机器没有 git")
    base = [git, "-C", str(root), "-c", "core.fsmonitor=false", "--no-optional-locks"]
    parts = []
    for title, rest in (("分支", ["rev-parse", "--abbrev-ref", "HEAD"]), ("提交", ["rev-parse", "HEAD"]),
                        ("改过的文件（不含没跟踪的）", ["status", "--porcelain=v1", "-uno"]),
                        ("最近 5 个提交", ["log", "-n", "5", "--format=%h %ci %s"])):
        code, output = _run(base + rest, environment=environment)
        parts.append(f"{title}：\n{_shown(code, output).strip() or '（没有）'}")
    return "\n".join(parts)


def journal_argv(unit: str, user: bool, lines: int) -> list[str]:
    """journalctl on one service of this installation; *unit* checked, the rest built here."""
    unit = _service({"unit": unit})
    count = max(1, min(int(lines or JOURNAL_LINES), JOURNAL_LINES_LIMIT))
    return ["journalctl", *(["--user"] if user else []), "-u", unit, "-n", str(count), "--no-pager", "-o", "short-iso"]


def journal(unit: str, user: bool, lines: int) -> tuple[int, str]:
    """The journal of one service of this installation, as (exit code, output)."""
    argv = journal_argv(unit, user, lines)
    environment = child_environment()
    found = _which("journalctl", environment)
    if not sys.platform.startswith("linux") or not found:
        return -1, "这台机器没有 journalctl"
    return _run([found, *argv[1:]], environment=environment)


def service_logs(context: Context, arguments: dict, known: frozenset = frozenset()) -> str:
    try:
        lines = int(arguments.get("lines") or JOURNAL_LINES)
    except (TypeError, ValueError):
        lines = JOURNAL_LINES
    unit, user = _service(arguments), bool(arguments.get("user"))
    if sys.platform.startswith("linux"):
        _confirm_unit(context, unit, user, known, child_environment())
    code, output = journal(unit, user, lines)
    if code == -1 and output == "这台机器没有 journalctl":
        return f"这台机器没有 journalctl：flocks 的日志在 {context.log_dir}，用 read_file 读"
    return _shown(code, output)


def service_unit(context: Context, arguments: dict, known: frozenset = frozenset()) -> str:
    unit = _service(arguments)
    environment = child_environment()
    if sys.platform.startswith("linux"):
        systemctl = _which("systemctl", environment)
        if not systemctl:
            raise Refused("这台机器没有 systemctl")
        _confirm_unit(context, unit, bool(arguments.get("user")), known, environment)
        scope = ["--user"] if arguments.get("user") else []
        status = _shown(*_run([systemctl, *scope, "status", "--no-pager", "-n", "0", "--", unit], environment=environment))
        definition = _shown(*_run([systemctl, *scope, "cat", "--no-pager", "--", unit], environment=environment))
        return f"systemctl status {unit}：\n{status}\nsystemctl cat {unit}：\n{definition}"
    if sys.platform == "darwin":
        for domain in (f"gui/{os.getuid()}", "system"):
            code, output = _run(["/bin/launchctl", "print", f"{domain}/{unit}"], environment=environment)
            if code != 0:
                continue
            if unit not in known and not _names_this_installation(context, output):
                raise Refused(f"没法确认 {unit} 是这份安装的服务（它的定义里没有 {context.install_root} 或 "
                              f"{context.flocks_root}），不看")
            return f"launchctl print {domain}/{unit}：\n{output}"
        return f"launchctl 里没有 {unit}（用户域和系统域都找过）"
    raise Refused("Windows 上没有服务单元：看 processes 和 flocks 的日志")


DATABASE_SECONDS = 10


def database_summary(context: Context, arguments: dict) -> str:
    """The tables, their row counts and the file's own facts; never a row of what they hold."""
    import sqlite3
    import time

    path = context.data_dir / "flocks.db"
    if not path.is_file():
        return f"{path} 不在（用的可能是 PostgreSQL，或者数据目录不对）"
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True, timeout=2.0)
    deadline = time.monotonic() + DATABASE_SECONDS
    connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    lines = [f"{path}（{path.stat().st_size} 字节）"]
    try:
        wal_size = path.with_name(path.name + "-wal").stat().st_size
    except OSError:  # none, or gone since
        wal_size = 0
    if wal_size:
        lines.append(f"有没合并进主文件的 WAL（{wal_size} 字节）：下面的表结构和行数只来自主文件，可能比实际的旧")
    try:
        for pragma in ("user_version", "page_size", "page_count", "freelist_count", "journal_mode", "encoding"):
            lines.append(f"{pragma} = {connection.execute(f'PRAGMA {pragma}').fetchone()[0]}")
        objects = connection.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                                     "ORDER BY type, name").fetchall()
        for kind, name, sql in objects:
            if kind == "table":
                try:
                    count = connection.execute(f'SELECT count(*) FROM "{name.replace(chr(34), chr(34) * 2)}"').fetchone()[0]
                except sqlite3.Error as error:
                    count = f"数不出（{error}）"
                lines.append(f"表 {name}：{count} 行\n  {sql or ''}")
            else:
                lines.append(f"{kind} {name}：{sql or ''}")
    except sqlite3.Error as error:
        lines.append(f"读到这里出错（{'超过 ' + str(DATABASE_SECONDS) + ' 秒停掉了' if time.monotonic() > deadline else error}）")
    finally:
        connection.close()
    return "\n".join(lines)


_HANDLERS: dict[str, Callable[..., str]] = {
    "processes": processes, "listening_ports": listening_ports, "service_probe": service_probe,
    "database_summary": database_summary, "disk_space": disk_space, "python_env": python_env,
    "python_packages": python_packages, "tool_versions": tool_versions, "git_state": git_state,
    "service_logs": service_logs, "service_unit": service_unit,
}


def run(name: str, context: Context, arguments: dict, known_units: frozenset = frozenset()) -> str:
    """Diagnostic *name*; *known_units* are the units the enterprise core said are this installation's."""
    handler = _HANDLERS.get(name)
    if handler is None:
        raise Refused(f"没有叫 {name or '（空）'} 的诊断；能跑的有：{'、'.join(DIAGNOSTICS)}")
    if name in ("service_logs", "service_unit"):
        return handler(context, arguments, known_units)
    return handler(context, arguments)
