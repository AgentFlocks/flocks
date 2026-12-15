"""The checks.  Each one reads and reports; none of them changes anything."""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Iterator, Optional

from flocks.doctor import fixes
from flocks.doctor.environment import is_supervised_process, read_json, seconds_since, service_port
from flocks.doctor.model import (
    CHMOD,
    COMMAND,
    DELETE,
    FAIL,
    MOVE,
    OK,
    SKIP,
    STOP,
    WARN,
    WRITE,
    Batch,
    Context,
    Finding,
    Operation,
    format_size,
    home_relative,
)

PROBE_MARKER = "FLOCKS_DOCTOR_PROBE "
PROBE_TIMEOUT_SECONDS = 180
SYNC_CHECK_TIMEOUT_SECONDS = 120
QUICK_CHECK_SECONDS = 20
WALK_SECONDS = 4.0
WALK_ENTRIES = 200_000
# Temporary directories an upgrade works in live this long at most: older ones were left behind.
LEFTOVER_MIN_AGE_SECONDS = 2 * 60 * 60
LEFTOVER_TEMP_PREFIXES = ("flocks-update-", "flocks-backup-", "flocks-restore-", "flocks-webui-")
# scripts/check_webui_runtime.py, which the installer runs: not an upgrade's.
NOT_LEFTOVER_PREFIXES = ("flocks-webui-check-",)
REPLACED_MARK = ".flocks_old_"
NODE_MODULES_ASIDE = "node_modules.before-npm-ci"
MIN_NODE_MAJOR = 22
DISK_FAIL_BYTES = 1 << 30
DISK_WARN_BYTES = 5 << 30
CONFIG_FILE_NAMES = ("flocks.json", "flocks.jsonc", "config.json")

# Runs in the installation's own interpreter: what the CLI and the server need
# to import, the version the environment has registered, and whether the
# configuration parses (with the runtime's own parser, comments and all).
_PROBE = r"""
import json, sys
out = {"python": sys.version.split()[0], "import_error": None, "dist": None, "config": {}}
try:
    import flocks.cli.main, flocks.server.app
except BaseException as exc:
    out["import_error"] = f"{type(exc).__name__}: {exc}"
try:
    import importlib.metadata as metadata
    out["dist"] = metadata.version("flocks")
except Exception:
    pass
if out["import_error"] is None:
    from pathlib import Path
    from flocks.config.config import Config
    for name in sys.argv[1:]:
        path = Path(name)
        try:
            Config.parse_jsonc(path.read_text(encoding="utf-8"), path)
            out["config"][name] = None
        except Exception as exc:
            out["config"][name] = f"{type(exc).__name__}: {exc}"
print("FLOCKS_DOCTOR_PROBE " + json.dumps(out))
"""


def run_checks(context: Context) -> list[Finding]:
    probe = _run_probe(context)
    checks: list[Callable[[], Finding]] = [
        lambda: check_runtime(context, probe),
        lambda: check_program(context),
        lambda: check_command(context),
        lambda: check_interface(context),
        lambda: check_last_upgrade(context),
        lambda: check_leftovers(context),
        lambda: check_service(context),
        lambda: check_port(context),
        lambda: check_data_directories(context),
        lambda: check_configuration(context, probe),
        lambda: check_database(context),
        lambda: check_disk(context),
    ]
    findings = []
    for check in checks:
        try:
            findings.append(check())
        except Exception as exc:  # one check that breaks must not hide the others
            findings.append(Finding("error", "检查", SKIP, f"有一项检查自己出错了：{type(exc).__name__}: {exc}"))
    return findings


# ------------------------------------------------------------------ #
# Helpers
# ------------------------------------------------------------------ #


def _block_reason(context: Context, batch: Batch) -> str:
    """Why a batch cannot run now, in the order a person would have to deal with it."""
    if context.upgrade_in_progress:
        return context.upgrade_in_progress
    state = context.service
    if batch.needs_service_stopped and (state is None or state.running is None):
        reason = state.summary if state is not None else "没有判断"
        return f"没法确认服务停着（{reason}），这一批会改动程序文件：先确认服务没在运行，再运行 flocks doctor"
    if batch.needs_service_stopped and state.running and not batch.stops_service:
        return (
            f"服务在运行（{state.summary}），这一批会改动程序文件：先执行 flocks stop"
            "（flocks 命令起不来时结束这个进程），再运行 flocks doctor"
        )
    return ""


def _finish(context: Context, batch: Batch) -> Batch:
    if not batch.blocked:
        batch.blocked = _block_reason(context, batch)
    return batch


def _run_probe(context: Context) -> dict:
    """The probe's answer; ``{"failed": reason}`` when the interpreter could not even run it.

    It runs in the interpreter the ``flocks`` command itself runs in, which in
    an installation is the one of its ``.venv``.
    """
    python = context.python
    names = [str(context.config_dir / name) for name in CONFIG_FILE_NAMES if _is_file(context.config_dir / name)]
    try:
        completed = subprocess.run(
            [str(python), "-B", "-c", _PROBE, *names],
            cwd=str(context.install_root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {"failed": f"{PROBE_TIMEOUT_SECONDS} 秒内没有导入完"}
    except OSError as exc:
        return {"failed": f"解释器启动不了：{exc}"}
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith(PROBE_MARKER):
            try:
                return json.loads(line[len(PROBE_MARKER):])
            except ValueError:
                break
    tail = (completed.stderr or completed.stdout).strip().splitlines()[-1:] or ["没有输出"]
    return {"failed": f"解释器退出码 {completed.returncode}：{tail[0][:300]}"}


def _is_file(path: Path) -> bool:
    """Whether *path* is a file; ``False`` also when it cannot be looked at (a directory out of reach)."""
    try:
        return path.is_file()
    except OSError:
        return False


def _unreachable(path: Path) -> str:
    """Why *path* cannot be looked at, ``""`` when it can (or simply is not there).

    ``Path.exists()`` and its kin raise for a path inside a directory this
    account cannot enter: a runtime root that ``sudo flocks`` made root's.
    """
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError as exc:
        return exc.strerror or str(exc)
    return ""


def temp_directories() -> list[Path]:
    """The directory an upgrade's temporary directories go to, as :func:`tempfile.gettempdir`
    chooses it (the first of its candidates there is) but without its write probe: checks only
    read.  One directory: a ``flocks-backup-*`` someone keeps in another is not the updater's.
    When that directory exists but cannot be written, the updater went on to the next candidate
    and its leftovers there are not looked at."""
    if tempfile.tempdir:
        candidates = [tempfile.tempdir]
    else:
        candidates = [os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")]
        if sys.platform != "win32":
            candidates += ["/tmp", "/var/tmp", "/usr/tmp"]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            return [Path(os.path.abspath(candidate))]
    return []


def _redact_url(argument: str) -> str:
    """*argument* as a plan may show it: of a URL only its scheme and host.

    A private index carries its credentials as a user name and password, or
    as a token in its path (Cloudsmith and the like); neither may be shown or
    journaled.
    """
    try:
        parts = urllib.parse.urlsplit(argument)
    except ValueError:
        return argument
    if not parts.scheme or not parts.netloc:
        return argument
    host = parts.netloc.rpartition("@")[2]
    hidden = bool(parts.username or parts.password or parts.path.strip("/") or parts.query)
    return f"{parts.scheme}://{host}/…" if hidden else argument


def _pyproject_version(root: Path) -> str:
    try:
        import tomllib

        with open(root / "pyproject.toml", "rb") as stream:
            return str(tomllib.load(stream).get("project", {}).get("version") or "").lstrip("v")
    except Exception:
        return ""


def _find_uv() -> Optional[str]:
    found = shutil.which("uv")
    if found:
        return found
    # A service or a bare shell may lack the directories the installer put uv in.
    for directory in (Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin", Path("/usr/local/bin")):
        candidate = directory / ("uv.exe" if sys.platform == "win32" else "uv")
        if candidate.is_file():
            return str(candidate)
    return None


def _node_major() -> Optional[int]:
    node = shutil.which("node")
    if not node:
        return None
    try:
        completed = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    text = completed.stdout.strip().lstrip("v")
    major = text.split(".", 1)[0]
    return int(major) if major.isdigit() else None


def _walk(root: Path, *, prune: frozenset[str] = frozenset()) -> Iterator[os.DirEntry]:
    """Entries under *root*, directories before their contents, within a time and count budget."""
    deadline = time.monotonic() + WALK_SECONDS
    seen = 0
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    seen += 1
                    if seen > WALK_ENTRIES or time.monotonic() > deadline:
                        return
                    yield entry
                    try:
                        if entry.is_dir(follow_symlinks=False) and entry.name not in prune:
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue


def tree_size(path: Path) -> int:
    """Bytes under *path* as far as a few seconds of reading get (a lower bound past that)."""
    try:
        info = path.lstat()
    except OSError:
        return 0
    if not stat.S_ISDIR(info.st_mode):
        return info.st_size
    total = 0
    for entry in _walk(path):
        try:
            if not entry.is_dir(follow_symlinks=False):
                total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


# ------------------------------------------------------------------ #
# Program and environment
# ------------------------------------------------------------------ #


def check_runtime(context: Context, probe: dict) -> Finding:
    title = "运行环境"
    if not context.source_install:
        # A packaged runtime (image, release package) is not maintained from inside itself.
        if probe.get("failed") or probe.get("import_error"):
            return Finding("runtime", title, FAIL, f"程序导入失败：{probe.get('failed') or probe.get('import_error')}",
                           hint=_packaged_hint(context))
        return Finding("runtime", title, OK, f"Python {probe.get('python') or platform.python_version()}，程序可以导入")

    details = []
    problems = []
    if probe.get("failed"):
        problems.append(str(probe["failed"]))
    elif probe.get("import_error"):
        problems.append(f"导入失败：{probe['import_error']}")
    own_environment = context.venv_python.exists()
    if not own_environment and not problems:
        # Run from another environment (a development checkout): it works, but
        # the updater and the dependency repair maintain the tree's own .venv.
        return Finding(
            "runtime", title, WARN,
            f"程序能运行，但用的不是安装目录里的 .venv（现在是 {home_relative(context.python)}）",
            hint="开发方式运行可以不管；正式安装应当由 scripts/install.sh 建好 .venv",
        )
    if not own_environment:
        details.append(f"安装目录里没有虚拟环境：{home_relative(context.venv_python)} 不存在")
    source_version = _pyproject_version(context.install_root)
    registered = str(probe.get("dist") or "").lstrip("v")
    version_differs = bool(source_version and registered and source_version != registered)
    if version_differs:
        details.append(f"程序是 v{source_version}，环境里登记的是 v{registered}：升级时依赖同步可能没有完成")
    out_of_sync = _dependencies_out_of_sync(context) if not problems else None
    if out_of_sync:
        details.append(out_of_sync[0])
        details.extend(out_of_sync[1])

    if not problems and not version_differs and not out_of_sync:
        version = f"v{source_version}，" if source_version else ""
        return Finding("runtime", title, OK, f"{version}Python {probe.get('python')}，依赖齐全", details)

    status = FAIL if problems else WARN
    summary = problems[0] if problems else (out_of_sync[0] if out_of_sync else details[-1])
    finding = Finding("runtime", title, status, summary, details)
    finding.batch, finding.hint = _dependencies_batch(context)
    return finding


def _packaged_hint(context: Context) -> str:
    if context.deploy_mode == "docker":
        return "容器部署不在容器里修程序：拉取新镜像后重启容器"
    return "这份程序不是源码安装，重新安装对应的发布包"


def _dependencies_out_of_sync(context: Context) -> Optional[tuple[str, list[str]]]:
    """What ``uv sync --check`` says of the environment against ``uv.lock``: a summary and
    the packages it would change; ``None`` when in sync or not told.

    ``--frozen --offline`` keep it from resolving, downloading or writing a lock.
    ``--no-dev`` leaves the test and lint tools out: an offline package may be
    built without them, and flocks runs the same either way.
    """
    uv = _find_uv()
    if uv is None or not (context.install_root / "uv.lock").is_file():
        return None
    try:
        completed = subprocess.run(
            # --no-cache: uv reads nor writes its cache (a temporary one goes when it is done).
            [uv, "sync", "--check", "--no-cache", "--inexact", "--no-dev", "--frozen", "--offline", "--no-python-downloads"],
            cwd=str(context.install_root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SYNC_CHECK_TIMEOUT_SECONDS,
            env={**os.environ, "UV_NO_PROGRESS": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode == 0:
        return None
    text = (completed.stderr or completed.stdout).strip()
    # Only the answer --check gives counts; an old uv without the flag, or one
    # that cannot read the project, says nothing about the environment.
    if "outdated" not in text and "not synchronized" not in text and "Would " not in text:
        return None
    # " + name==1.2" to install, " - name==1.1" to remove, " ~ name" to reinstall.
    packages = [line.strip() for line in text.splitlines() if line.startswith((" + ", " - ", " ~ "))]
    shown = "、".join(item[2:] for item in packages[:5]) + (f" 等 {len(packages)} 个" if len(packages) > 5 else "")
    summary = "依赖和 uv.lock 不一致（有包没装上或版本不对）"
    return summary, [f"要装或改的包：{shown}"] if packages else []


def _dependencies_batch(context: Context) -> tuple[Optional[Batch], str]:
    """The batch that reinstalls dependencies, or the reason there is none and what to do instead."""
    if context.deploy_mode == "offline":
        return None, "离线包安装不联网装依赖：用新版 flocks-offline.run 覆盖安装"
    if context.deploy_mode == "docker":
        return None, _packaged_hint(context)
    uv = _find_uv()
    script = "scripts\\install.ps1" if sys.platform == "win32" else "scripts/install.sh"
    if uv is None:
        return None, f"没有找到 uv：先运行 {script} 装好基础工具，再运行 flocks doctor"
    venv = context.install_root / ".venv"
    for path in (context.install_root, venv):
        if path.exists() and not os.access(path, os.W_OK | os.X_OK):
            return None, f"当前账号写不了 {home_relative(path)}：换成安装时的账号运行，或先改回属主"
    command = fixes.dependency_sync_command(uv)
    # What is shown and journaled never carries an index's credentials; uv gets them as given.
    operations = [Operation(COMMAND, " ".join(_redact_url(argument) for argument in command),
                            f"在 {home_relative(context.install_root)} 里运行", argv=tuple(command))]
    summary = "按 uv.lock 把缺的、版本不对的包装回 .venv；只动 .venv，不动配置和数据，可以重复执行"
    state = context.service
    # The daemon can be asked to stop without the runtime (flocks stop itself
    # cannot start when the dependencies are what is broken).
    stops_service = bool(state is not None and state.running and state.daemon_pid)
    if stops_service:
        operations.insert(0, Operation(STOP, f"flocks 服务（daemon PID {state.daemon_pid}）",
                                       "装依赖前先停掉，和 flocks stop 一样"))
        summary = "先停掉正在运行的服务，再" + summary + "；修好后服务不会自己启动，执行 flocks start"
    batch = Batch(
        id="deps",
        title="重装 Python 依赖",
        summary=summary,
        operations=operations,
        run=fixes.run_dependency_sync,
        reversible=False,
        needs_service_stopped=True,
        stops_service=stops_service,
        needs_network=True,
        estimate="约 1–5 分钟",
    )
    return _finish(context, batch), ""


def check_program(context: Context) -> Finding:
    title = "程序目录"
    root = context.install_root
    words = {"source": "源码安装", "offline": "离线包安装", "docker": "容器部署", "managed": "受管安装"}
    mode = words.get(context.deploy_mode, context.deploy_mode)
    if not context.source_install:
        return Finding("program", title, OK, f"{mode}，程序在 {home_relative(root)}")
    missing = [name for name in ("uv.lock", "flocks/cli/main.py", "flocks/server/app.py") if not (root / name).is_file()]
    if missing:
        return Finding(
            "program", title, FAIL, f"程序文件不全，缺 {'、'.join(missing)}",
            [f"{mode}，{home_relative(root)}"],
            hint="重新升级一次（flocks update --force）；升级前的程序备份在 "
                 f"{home_relative(context.flocks_root / 'version')}",
        )
    if not os.access(root, os.W_OK | os.X_OK):
        return Finding(
            "program", title, WARN, f"当前账号写不了 {home_relative(root)}，flocks update 会拒绝升级",
            hint="用安装时的账号运行，或把目录属主改回来",
        )
    return Finding("program", title, OK, f"{mode}，{home_relative(root)}")


def check_command(context: Context) -> Finding:
    """The ``flocks`` people type: the link the installer put in ``~/.local/bin``."""
    title = "flocks 命令"
    if not context.source_install or context.deploy_mode in ("docker", "managed"):
        return Finding("command", title, SKIP, "这种安装方式的命令不由这里维护")
    link_dir = Path.home() / ".local" / "bin"
    if sys.platform == "win32":
        link = link_dir / "flocks.cmd"
        python = context.venv_python
        content = f'@echo off\r\n"{python}" -m flocks.cli.main %*'
        if not python.exists():
            return Finding("command", title, SKIP, "虚拟环境里还没有解释器（见「运行环境」）")
        try:
            current = link.read_text(encoding="utf-8", errors="replace")
        except OSError:
            current = None
        if current is not None and str(python).lower() in current.lower():
            return Finding("command", title, OK, f"{home_relative(link)} 指向这份安装")
        if current is not None:
            return Finding("command", title, OK, f"{home_relative(link)} 指向另一份安装，没有改动")
        batch = Batch(
            id="command",
            title="补上 flocks 命令",
            summary=f"在 {home_relative(link_dir)} 里写一个启动脚本，指向这份安装；删掉这个文件就恢复原样",
            operations=[Operation(WRITE, str(link), "两行的启动脚本", destination=content)],
            run=fixes.run_command_link,
            reversible=True,
        )
        return Finding("command", title, WARN, f"{home_relative(link)} 不存在", batch=_finish(context, batch))

    link = link_dir / "flocks"
    target = context.install_root / ".venv" / "bin" / "flocks"
    if not target.exists():
        return Finding("command", title, SKIP, "虚拟环境里还没有 flocks 入口（见「运行环境」）")
    notes = []
    on_path = shutil.which("flocks")
    if str(link_dir) not in os.environ.get("PATH", "").split(os.pathsep):
        notes.append(f"{home_relative(link_dir)} 不在 PATH 里：新开的终端里可能找不到 flocks")
    if link.is_symlink():
        resolved = Path(os.path.realpath(link))
        if resolved == Path(os.path.realpath(target)):
            status = WARN if notes else OK
            return Finding("command", title, status, f"{home_relative(link)} 指向这份安装", notes,
                           hint="把这个目录加进 PATH（安装脚本会写进 shell 配置，重开终端）" if notes else "")
        if resolved.exists():
            return Finding("command", title, OK, f"{home_relative(link)} 指向另一份安装（{home_relative(resolved)}），没有改动", notes)
        operations = [
            Operation(DELETE, str(link), f"失效的链接，原来指向 {home_relative(os.readlink(link))}"),
            Operation(WRITE, str(link), "符号链接", destination=str(target)),
        ]
        problem = f"{home_relative(link)} 指向的文件已经不在了"
    elif link.exists():
        return Finding("command", title, OK, f"{home_relative(link)} 是一个脚本（不是这份安装建的），没有改动", notes)
    else:
        operations = [Operation(WRITE, str(link), "符号链接", destination=str(target))]
        problem = f"{home_relative(link)} 不存在" + (f"（现在的 flocks 是 {home_relative(on_path)}）" if on_path else "")
    batch = Batch(
        id="command",
        title="补上 flocks 命令",
        summary=f"在 {home_relative(link_dir)} 里建一个指向这份安装的符号链接；删掉链接就恢复原样",
        operations=operations,
        run=fixes.run_command_link,
        reversible=True,
    )
    return Finding("command", title, WARN, problem, notes, batch=_finish(context, batch))


def check_interface(context: Context) -> Finding:
    title = "界面文件"
    override = os.getenv("FLOCKS_WEBUI_DIST_DIR")
    if override:
        index = Path(override).expanduser() / "index.html"
        if index.is_file():
            return Finding("interface", title, OK, f"用的是 FLOCKS_WEBUI_DIST_DIR 指定的 {home_relative(index.parent)}")
        return Finding("interface", title, FAIL, f"FLOCKS_WEBUI_DIST_DIR 指向的 {home_relative(index.parent)} 里没有 index.html",
                       hint="改正这个环境变量，或去掉它用安装目录里的界面")
    webui = context.install_root / "webui"
    if not context.source_install or not (webui / "package.json").is_file():
        return Finding("interface", title, SKIP, "界面随程序包带着，不在这里构建")
    notes = []
    aside = webui / NODE_MODULES_ASIDE
    if not (webui / "node_modules").is_dir():
        if aside.is_dir():
            notes.append("界面依赖目录被上次构建挪开了没放回来（见「升级残留」）")
        else:
            notes.append("界面依赖（webui/node_modules）还没装，构建界面时会装")
    if (webui / "dist" / "index.html").is_file():
        return Finding("interface", title, WARN if notes else OK, "界面已经构建好" + ("，但依赖目录不在" if notes else ""), notes)
    major = _node_major()
    if major is not None and major >= MIN_NODE_MAJOR and shutil.which("npm"):
        return Finding("interface", title, WARN, "界面还没有构建：下次 flocks start 会自动构建，要几分钟", notes)
    script = "scripts\\install.ps1" if sys.platform == "win32" else "scripts/install.sh"
    have = f"现在是 Node.js {major}" if major is not None else "没有找到 node"
    return Finding(
        "interface", title, FAIL, f"界面还没有构建，这台机器也构建不了（要 Node.js {MIN_NODE_MAJOR}+ 和 npm，{have}）",
        notes, hint=f"运行 {script} 装好 Node.js，再执行 flocks start",
    )


# ------------------------------------------------------------------ #
# Upgrades
# ------------------------------------------------------------------ #


def check_last_upgrade(context: Context) -> Finding:
    title = "上次升级"
    record = read_json(context.run_dir / "upgrade-result.json")
    receipt = _failed_receipt(context)
    if record is None:
        if receipt:
            return Finding("upgrade", title, WARN, receipt[0], receipt[1:])
        return Finding("upgrade", title, OK, "没有升级记录")
    target = str(record.get("version") or "?").lstrip("v")
    phase = record.get("phase")
    age = seconds_since(record.get("updated_at"))
    when = f"（{_ago(age)}）" if age is not None else ""
    if phase == "done":
        if receipt:
            return Finding("upgrade", title, WARN, receipt[0], receipt[1:])
        return Finding("upgrade", title, OK, f"升级到 v{target} 成功{when}")
    if phase == "running":
        if context.upgrade_in_progress:
            return Finding("upgrade", title, WARN, f"升级到 v{target} 正在进行{when}", hint="等它结束")
        step = record.get("step") or "?"
        return Finding(
            "upgrade", title, FAIL, f"升级到 v{target} 中断了：停在步骤 {step}{when}，之后没有进度",
            ["程序目录和依赖可能停在半路，以「运行环境」「程序目录」两项的结果为准"],
            hint="按上面两项修好后，重新执行一次 flocks update --force（同一版本也会重装，把没做完的步骤补上）",
        )
    details = []
    stage = record.get("failed_stage")
    error = str(record.get("last_error") or "").strip()
    if error:
        details.append(f"原因：{error[:400]}")
    backup = record.get("backup_path")
    restored = record.get("restored_from_backup")
    recovery = record.get("recovery")
    if restored or recovery == "restored":
        return Finding(
            "upgrade", title, WARN,
            f"升级到 v{target} 没有成功{when}，已经自动恢复到升级前的版本" + (f"（失败在 {stage}）" if stage else ""),
            details, hint="把原因处理掉之后可以重新升级：flocks update",
        )
    if backup:
        details.append(f"升级前的程序备份：{home_relative(backup)}")
    if record.get("restore_error"):
        details.append(f"自动恢复没有成功：{str(record['restore_error'])[:300]}")
    return Finding(
        "upgrade", title, FAIL,
        f"升级到 v{target} 没有成功{when}，也没能自动恢复" + (f"（失败在 {stage}）" if stage else ""),
        details, hint="先看「运行环境」「程序目录」两项能不能修；修不好就重新升级：flocks update --force",
    )


def _failed_receipt(context: Context) -> list[str]:
    """What an installer left about an attempt that failed (the enterprise installer writes one)."""
    record = read_json(context.run_dir / "installation-result.json", limit=16_384)
    if not record or record.get("phase") != "failed":
        return []
    texts = record.get("messages") if isinstance(record.get("messages"), dict) else {}
    text = texts.get("zh-CN") if isinstance(texts.get("zh-CN"), dict) else {}
    title = str(text.get("title") or "上次安装没有完成")
    lines = [title]
    for key in ("message", "retry_hint"):
        if text.get(key):
            lines.append(str(text[key])[:400])
    if record.get("detail"):
        lines.append(f"原因：{str(record['detail'])[:400]}")
    return lines


def _ago(seconds: float) -> str:
    seconds = max(seconds, 0)
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 172_800:
        return f"{int(seconds // 3600)} 小时前"
    return f"{int(seconds // 86_400)} 天前"


def leftover_kind(context: Context, path: Path) -> str:
    """What kind of upgrade leftover *path* is, ``""`` when it is none.

    The check lists by this and the repair asks again right before it acts, so
    nothing is removed that stopped being a leftover in between.
    """
    name = path.name
    try:
        info = path.lstat()
    except OSError:
        return ""
    parent = path.parent
    if parent in temp_directories() and name.startswith(LEFTOVER_TEMP_PREFIXES) and not name.startswith(NOT_LEFTOVER_PREFIXES):
        mine = not hasattr(os, "getuid") or info.st_uid == os.getuid()
        old = time.time() - info.st_mtime >= LEFTOVER_MIN_AGE_SECONDS
        return "temp" if stat.S_ISDIR(info.st_mode) and mine and old else ""
    if parent == context.flocks_root / "version" and name.startswith("flocks-") and name.endswith(".tar.gz.partial"):
        old = time.time() - info.st_mtime >= LEFTOVER_MIN_AGE_SECONDS
        return "partial" if stat.S_ISREG(info.st_mode) and old else ""
    if path == context.install_root / "webui" / NODE_MODULES_ASIDE and stat.S_ISDIR(info.st_mode):
        return "aside"
    if REPLACED_MARK in name and _inside(path, context.install_root):
        return "replaced"
    return ""


def _inside(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory)
    except ValueError:
        return False
    return path != directory


def check_leftovers(context: Context) -> Finding:
    title = "升级残留"
    found: list[Path] = []
    scanned = [(directory, lambda name: name.startswith(LEFTOVER_TEMP_PREFIXES)) for directory in temp_directories()]
    scanned.append((context.flocks_root / "version", lambda name: name.endswith(".tar.gz.partial")))
    for directory, wanted in scanned:
        try:
            found.extend(Path(entry.path) for entry in os.scandir(directory) if wanted(entry.name))
        except OSError:
            pass
    if context.source_install:
        found.append(context.install_root / "webui" / NODE_MODULES_ASIDE)
        pruned = frozenset({"node_modules", ".git", "__pycache__", NODE_MODULES_ASIDE})
        found.extend(Path(entry.path) for entry in _walk(context.install_root, prune=pruned) if REPLACED_MARK in entry.name)
    leftovers = [(path, kind) for path in found if (kind := leftover_kind(context, path))]
    # A renamed directory is removed whole: what is inside it needs no line of its own.
    replaced_dirs = [path for path, kind in leftovers if kind == "replaced" and path.is_dir() and not path.is_symlink()]
    leftovers = [
        (path, kind) for path, kind in leftovers
        if not any(_inside(path, directory) for directory in replaced_dirs)
    ]
    if not leftovers:
        return Finding("leftovers", title, OK, "没有")

    words = {
        "temp": "升级用过的临时目录",
        "partial": "没写完的程序备份",
        "aside": "构建界面时挪开的旧依赖目录",
        "replaced": "升级时被占用、改了名的旧文件",
    }
    operations = []
    notes = []
    total = 0
    for path, kind in sorted(leftovers):
        if kind == "aside" and not os.path.lexists(path.parent / "node_modules"):
            # The build that set it aside never finished: the directory is the
            # only copy of the interface's dependencies, so it goes back.
            operations.append(Operation(MOVE, str(path), "界面依赖目录没放回来，挪回原处",
                                        destination=str(path.parent / "node_modules")))
            continue
        if kind == "aside":
            # A new node_modules beside it may be half installed (npm ci was cut
            # off): the one set aside can be the only complete copy, and the
            # updater drops it only once a build worked.
            notes.append(
                f"{home_relative(path)} 是上次构建前挪开的界面依赖，旁边的 node_modules 可能没装完，这里不动它"
            )
            continue
        size = tree_size(path)
        total += size
        operations.append(Operation(DELETE, str(path), f"{words[kind]}，{format_size(size)}"))
    if not operations:
        return Finding("leftovers", title, WARN, notes[0], notes[1:],
                       hint="界面能正常构建（flocks start 不报错）后手动删掉它；构建不了就删掉 node_modules，再把它改名回 node_modules")
    deletions = sum(1 for operation in operations if operation.kind == DELETE)
    moves = len(operations) - deletions
    parts = []
    if deletions:
        parts.append(f"删除 {deletions} 处（共 {format_size(total)}，删了找不回来）")
    if moves:
        parts.append(f"挪回 {moves} 处")
    batch = Batch(
        id="leftovers",
        title="清理升级残留",
        summary="，".join(parts) + "；都是升级过程自己留下的，不含配置和数据",
        operations=operations,
        run=fixes.run_leftovers,
        reversible=False,
    )
    summary = f"{len(operations)} 处" + (f"，占 {format_size(total)}" if deletions else "")
    return Finding("leftovers", title, WARN, summary, notes, batch=_finish(context, batch))


# ------------------------------------------------------------------ #
# Service
# ------------------------------------------------------------------ #


def check_service(context: Context) -> Finding:
    title = "服务"
    state = context.service
    if state is None or state.running is None:
        return Finding("service", title, SKIP, "没能判断服务在不在运行")
    if not state.running:
        return Finding("service", title, OK, "没有运行（flocks start 启动）")
    healthy = state.backend_state in ("running", "healthy", "") and state.backend_health in ("healthy", "")
    if state.daemon_pid is None:
        return Finding("service", title, WARN, state.summary, hint="flocks stop 会清掉残留进程，再 flocks start")
    if healthy:
        return Finding("service", title, OK, state.summary)
    details = [f"最近的错误：{state.last_error[:400]}"] if state.last_error else []
    return Finding("service", title, WARN, state.summary, details, hint="flocks logs 看日志；flocks restart 重启")


def _listening(port: int) -> bool:
    for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(1.0)
                if probe.connect_ex((address, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def _port_owners(port: int) -> list[tuple[str, str]]:
    """Who listens on *port*: pid and command line, as far as this account may see."""
    if sys.platform == "win32" or not shutil.which("lsof"):
        return []
    try:
        listed = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True, timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    pids = sorted({line.strip() for line in listed.stdout.splitlines() if line.strip().isdigit()}, key=int)[:5]
    if not pids:
        return []
    commands: dict[str, str] = {}
    try:  # one ps for all of them
        described = subprocess.run(
            ["ps", "-o", "pid=,command=", "-p", ",".join(pids)], capture_output=True, text=True, timeout=10,
            stdin=subprocess.DEVNULL,
        )
        for line in described.stdout.splitlines():
            pid, _, command = line.strip().partition(" ")
            commands[pid] = command.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return [(pid, commands.get(pid, "")) for pid in pids]


def check_port(context: Context) -> Finding:
    title = "服务端口"
    state = context.service
    if state is not None and state.running:
        return Finding("port", title, SKIP, "服务在运行，端口是它自己的")
    port = service_port(state)
    source = "上次启动用的" if state is not None and state.backend_port else "要用的"
    if not _listening(port):
        return Finding("port", title, OK, f"{source} {port} 空着")
    owners = _port_owners(port)
    described = "；".join(f"PID {pid}" + (f"（{command[:120]}）" if command else "") for pid, command in owners)
    if any(is_supervised_process(command) for _, command in owners):
        return Finding(
            "port", title, WARN, f"{source} {port} 是这台机器上受管安装（企业版）的服务在用：{described}",
            hint="两份一起用的话给这一份换个端口（flocks start --port）；"
                 "只用企业版的话不用启动这一份，用企业版的 flocks 命令，找不到就重新运行一次企业版安装包",
        )
    return Finding(
        "port", title, WARN, f"{source} {port} 被别的程序占着" + (f"：{described}" if described else ""),
        hint="flocks start 只会清理 flocks 自己残留的进程；别的程序要先停掉，或启动时换端口（flocks start --port）",
    )


# ------------------------------------------------------------------ #
# Data
# ------------------------------------------------------------------ #


def check_data_directories(context: Context) -> Finding:
    title = "数据目录"
    root = context.flocks_root
    if not os.path.lexists(root) and not _unreachable(root):
        return Finding("data", title, OK, f"{home_relative(root)} 还没有创建（第一次启动时会建）")
    uid = os.getuid() if hasattr(os, "getuid") else None
    directories = list(dict.fromkeys([root, context.config_dir, context.data_dir, context.log_dir, context.run_dir]))
    # What the runtime itself rewrites: these have to be writable, wherever else read-only files are fine.
    written = directories + [
        context.config_dir / name for name in (*CONFIG_FILE_NAMES, ".secret.json", "mcp_list.json")
    ] + [context.data_dir / name for name in ("flocks.db", "flocks.db-wal", "flocks.db-shm")]

    foreign: list[str] = []
    foreign_count = 0
    if uid is not None and uid != 0:
        walked = (Path(entry.path) for entry in _walk(root, prune=frozenset({"node_modules", "postgres", ".git"})))
        for path in [*directories, *walked]:
            try:
                info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISLNK(info.st_mode) and info.st_uid != uid:
                foreign_count += 1
                if len(foreign) < 5:
                    foreign.append(home_relative(path))
    locked: list[Path] = []
    for path in written:
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or (uid is not None and info.st_uid != uid):
            continue
        needed = stat.S_IWUSR | stat.S_IRUSR | (stat.S_IXUSR if stat.S_ISDIR(info.st_mode) else 0)
        if info.st_mode & needed != needed:
            locked.append(path)
    blocking = [path for path in directories
                if (os.path.exists(path) or _unreachable(path)) and not os.access(path, os.W_OK | os.X_OK)]

    details = []
    hint = ""
    batch = None
    if foreign_count:
        details.append(f"{foreign_count} 个文件或目录不属于当前账号，例如 {'、'.join(foreign)}")
        hint = f"多半是用 sudo 运行过 flocks：sudo chown -R {_account_name()} {root}"
    if locked:
        operations = [Operation(CHMOD, str(path), "加上属主的读写权限") for path in locked]
        batch = _finish(context, Batch(
            id="permissions",
            title="恢复数据目录的写权限",
            summary=f"给 {len(operations)} 个属于当前账号、却被设成只读的文件或目录加回读写权限；不改内容",
            operations=operations,
            run=fixes.run_permissions,
            reversible=True,
        ))
        details.append(f"{len(locked)} 个程序要写的文件或目录被设成了只读，例如 {home_relative(locked[0])}")
    if blocking and not details:
        details.append(f"当前账号写不了（或进不去）{home_relative(blocking[0])}")
        hint = hint or "用安装时的账号运行，或把目录属主、权限改回来"
    if not details:
        return Finding("data", title, OK, f"{home_relative(root)} 可读写")
    status = FAIL if blocking or foreign_count or locked else WARN
    summary = f"{home_relative(blocking[0])} 写不了，服务启动会失败" if blocking else details[0]
    return Finding("data", title, status, summary, details, hint=hint, batch=batch)


def _account_name() -> str:
    try:
        import getpass

        return getpass.getuser()
    except Exception:
        return "$(id -un)"


def check_configuration(context: Context, probe: dict) -> Finding:
    title = "配置文件"
    try:
        os.stat(context.config_dir)
        if not os.access(context.config_dir, os.R_OK | os.X_OK):
            raise PermissionError(13, "没有读取和进入的权限")
    except FileNotFoundError:
        pass
    except OSError as exc:
        return Finding("config", title, FAIL, f"当前账号进不去 {home_relative(context.config_dir)}：{exc.strerror or exc}",
                       hint="见「数据目录」：用安装时的账号运行，或把目录属主改回来")
    names = [name for name in CONFIG_FILE_NAMES if _is_file(context.config_dir / name)]
    problems = []
    secret = context.config_dir / ".secret.json"
    if _is_file(secret):
        try:
            json.loads(secret.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # Never the content: only that it does not parse.
            problems.append(f".secret.json 读不出来（{type(exc).__name__}），里面存的密钥用不了")
    if not names and not problems:
        return Finding("config", title, OK, "还没有配置文件（第一次启动时会建）")
    parsed = probe.get("config") if isinstance(probe.get("config"), dict) else None
    if parsed is None or probe.get("failed") or probe.get("import_error"):
        if problems:
            return Finding("config", title, FAIL, problems[0], problems[1:])
        return Finding("config", title, SKIP, "运行环境不完整，没法用程序自己的解析器检查语法")
    for name in names:
        error = parsed.get(str(context.config_dir / name))
        if error:
            problems.append(f"{name} 解析不了：{error[:300]}")
    if problems:
        return Finding("config", title, FAIL, problems[0], problems[1:],
                       hint=f"改正 {home_relative(context.config_dir)} 里对应的文件再启动")
    return Finding("config", title, OK, f"{'、'.join(names)} 语法正确")


def check_database(context: Context) -> Finding:
    title = "数据库"
    try:
        from flocks import db_backend

        choice = db_backend.backend_choice()
        if not choice.is_sqlite:
            return Finding("database", title, SKIP, f"用的是 {choice.backend}，不在这里检查")
    except Exception:
        pass
    path = context.data_dir / "flocks.db"
    why = _unreachable(path)
    if why:
        return Finding("database", title, FAIL, f"当前账号读不了 {home_relative(path)}：{why}",
                       hint="见「数据目录」：用安装时的账号运行，或把目录属主改回来")
    try:
        quarantined = sorted(context.data_dir.glob("flocks.db.corrupt.*")) if os.path.isdir(context.data_dir) else []
    except OSError:
        quarantined = []
    notes = []
    if quarantined:
        notes.append(
            f"有 {len(quarantined)} 份以前损坏时隔离出来的库（最新 {home_relative(quarantined[-1])}），"
            "要找回里面的数据用 scripts/recover_raw_flocks_db.py"
        )
    if not os.path.exists(path):
        return Finding("database", title, WARN if notes else OK, "还没有数据库（第一次启动时会建）", notes)
    try:
        with open(path, "rb") as stream:
            header = stream.read(16)
    except OSError as exc:
        return Finding("database", title, FAIL, f"{home_relative(path)} 读不了：{exc.strerror or exc}", notes)
    size = format_size(path.stat().st_size)
    if header and header != b"SQLite format 3\x00":
        return Finding(
            "database", title, FAIL, f"{home_relative(path)} 不是 SQLite 文件（{size}）", notes,
            hint="服务启动时会把它隔离出来、另建新库；要先留底就自己复制一份再启动",
        )
    if context.service is None or context.service.running is not False:
        return Finding("database", title, OK, f"{size}；服务在运行（或没法确认停着），没有做完整性检查", notes)
    wal = path.with_name(path.name + "-wal")
    if os.path.exists(wal) and os.path.getsize(wal) > 0:
        notes.append("有没合并进主文件的 WAL（服务上次没有正常退出），完整性检查只看了主文件；服务启动时会合并")
    try:
        import sqlite3  # noqa: F401
    except ImportError:
        return Finding("database", title, SKIP, f"{size}；这个 Python 没有 sqlite3 模块，没法做完整性检查", notes)
    verdict = _quick_check(path)
    if verdict is None:
        return Finding("database", title, OK, f"{size}，能打开；{QUICK_CHECK_SECONDS} 秒内没查完完整性，没有继续", notes)
    if verdict == "ok":
        return Finding("database", title, WARN if notes else OK, f"{size}，完整性检查通过", notes)
    return Finding(
        "database", title, FAIL, f"完整性检查没通过：{verdict[:200]}", notes,
        hint="服务启动时会自动隔离坏库并尽量恢复；要先留底就自己复制 "
             f"{home_relative(path)} 和同名的 -wal、-shm 文件再启动",
    )


def _quick_check(path: Path) -> Optional[str]:
    """``PRAGMA quick_check`` through a read-only connection; ``None`` when it ran out of time."""
    deadline = time.monotonic() + QUICK_CHECK_SECONDS
    import sqlite3  # here, not at the top: a Python built without it still gets the other checks

    try:
        # immutable: no -wal or -shm made beside the file (mode=ro alone makes
        # them for a WAL database); the service is stopped, nothing writes it.
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True, timeout=2.0)
    except sqlite3.Error as exc:
        return str(exc)
    try:
        connection.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        row = connection.execute("PRAGMA quick_check(1)").fetchone()
    except sqlite3.OperationalError as exc:
        return None if "interrupted" in str(exc).lower() else str(exc)
    except sqlite3.Error as exc:
        return str(exc)
    finally:
        connection.close()
    return str(row[0]).lower() if row else "没有结果"


def check_disk(context: Context) -> Finding:
    title = "磁盘空间"
    worst: Optional[tuple[int, Path]] = None
    seen = set()
    for path in (context.install_root, context.flocks_root):
        probe = path
        while not os.path.exists(probe) and probe != probe.parent:
            probe = probe.parent
        try:
            usage = shutil.disk_usage(probe)
            device = os.stat(probe).st_dev
        except OSError:
            continue
        if device in seen:
            continue
        seen.add(device)
        if worst is None or usage.free < worst[0]:
            worst = (usage.free, path)
    if worst is None:
        return Finding("disk", title, SKIP, "没能读到磁盘空间")
    free, path = worst
    where = f"{home_relative(path)} 所在的盘还剩 {format_size(free)}"
    if free >= DISK_WARN_BYTES:
        return Finding("disk", title, OK, where)
    details = []
    backups = context.flocks_root / "version"
    if os.path.isdir(backups):
        size = tree_size(backups)
        if size:
            details.append(f"升级前的程序备份占 {format_size(size)}（{home_relative(backups)}）")
    if free < DISK_FAIL_BYTES:
        return Finding("disk", title, FAIL, where + "，启动和升级都可能失败", details, hint="先腾出空间")
    return Finding("disk", title, WARN, where + "，升级要备份旧程序、装新依赖，可能不够", details)
