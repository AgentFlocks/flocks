"""
Where the main database is not SQLite, scene code keeps its data in the scene data service.

``install()`` (run at startup, after storage is up) adds an audit hook on
``sqlite3.connect``: plugin code -- a tool handler, a page's API handlers,
anything under the plugin directories -- that opens a SQLite file there is
stopped with ``SQLiteWriteBlocked``, which says what to use instead.  Opening
``:memory:`` or a file read-only (``file:...?mode=ro`` with ``uri=True``) stays
allowed, and so does the runtime's own use of SQLite.

Plugins that already kept SQLite files when the installation first ran on
another database are let through, with one warning each: the list is taken
once, on that first start, and kept (``LEGACY_KEY``).  Plugins installed after
it are held to the rule.

The hook sees an open on the thread that makes it, made from a file under
the plugin directories.  Not seen here: what runs outside this process (a
skill's script started from a shell, a workflow's isolated node), a
workflow's python node run in-process (its code is not in a file), and an
open handed to another thread (``asyncio.to_thread(sqlite3.connect, ...)``,
``aiosqlite``, SQLAlchemy's async engines).  ``flocks.scene_data.lint`` finds
that code before it is installed: the upload check of a scene package and the
check a scene's author runs.  Neither is a security boundary: code bent on
writing a file can still write one.
"""

from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from flocks.utils.log import Log

log = Log.create(service="scene-data")

#: Where the plugins let through are kept (a sorted list of plugin keys).
LEGACY_KEY = "scene_data:sqlite_legacy"
#: Tool plugins sit one level deeper, in these groups: ``tools/<group>/<id>``.
TOOL_GROUPS = frozenset({"api", "python", "mcp", "generated", "device"})
#: Plugin directories in a scene package (``plugins/<dir>/<id>``) and the kind each holds.
PACKAGE_KIND_DIRS = {
    "skills": "skill", "agents": "agent", "workflows": "workflow",
    "webuis": "webui", "components": "component", "tools": "tool",
}
_INSTALLED_KIND_DIRS = {"skills": "skill", "agents": "agent", "workflows": "workflow", "components": "component"}
_MAX_FRAMES = 64
_PLUGINS = "plugins"  # a root laid out as <plugins>/<kind dir>/...
_PAGES = "pages"  # a root holding pages and page workspaces directly


class SQLiteWriteBlocked(PermissionError):
    """Plugin code opened a SQLite file to keep data in, where the main database is not SQLite."""

    def __init__(self, plugin: str, database: str) -> None:
        self.plugin = plugin
        self.database = database
        super().__init__(
            f"主数据库不是 SQLite，场景代码不能再用 SQLite 文件保存数据（{plugin} 打开了 {database}）。"
            "改用场景数据服务：from flocks.scene_data import SceneData; db = SceneData(\"<场景 ID>\")，"
            "页面后端用 ctx.services.scene_data，工作流节点用 scene_data；"
            "只读取已有的 SQLite 文件用 sqlite3.connect(\"file:<路径>?mode=ro\", uri=True)"
        )


# ------------------------------------------------------------------ plugin keys


def _stem(name: str) -> str:
    return Path(name).stem if Path(name).suffix in {".py", ".yaml", ".yml"} else name


def installed_plugin_key(parts: tuple[str, ...], *, pages: bool = False) -> Optional[str]:
    """The plugin a path belongs to, from its parts under an install root (``kind:id``).

    *pages*: the parts are under a root of pages (``contracts/webui``) rather than the plugin root.
    """
    if not parts:
        return None
    if pages:
        return f"webui:{_stem(parts[0])}"
    head = parts[0]
    if head == "contracts" and len(parts) >= 3 and parts[1] == "webui":
        return f"webui:{_stem(parts[2])}"
    if head == "user_defined_pages" and len(parts) >= 2:
        return f"webui:{_stem(parts[1])}"
    if head in _INSTALLED_KIND_DIRS and len(parts) >= 2:
        return f"{_INSTALLED_KIND_DIRS[head]}:{parts[1]}"
    if head == "tools" and len(parts) >= 2:
        if parts[1] in TOOL_GROUPS and len(parts) >= 3:
            return f"tool:{_stem(parts[2])}"
        return f"tool:{_stem(parts[1])}"
    return f"plugin:{_stem(head)}"


def package_plugin_key(parts: tuple[str, ...]) -> Optional[str]:
    """The plugin a file of a scene package belongs to, from its parts under the package root.

    Gives the key the same plugin has once installed, so a package can be told
    apart by the plugins it brings.  None outside ``plugins/<dir>/<id>``.
    """
    if len(parts) < 3 or parts[0] != "plugins" or parts[1] not in PACKAGE_KIND_DIRS:
        return None
    kind = PACKAGE_KIND_DIRS[parts[1]]
    if kind == "tool":
        if parts[2] in TOOL_GROUPS:
            return f"tool:{_stem(parts[3])}" if len(parts) >= 4 else None
        return f"tool:{_stem(parts[2])}"
    if kind == "webui":
        return f"webui:{parts[2]}"
    return f"{kind}:{parts[2]}"


# ------------------------------------------------------------------ what a connect opens


def database_text(database: Any) -> Optional[str]:
    """The ``database`` argument of ``sqlite3.connect`` as text; None when it is not a path."""
    try:
        value = os.fspath(database)
    except TypeError:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def harmless_database(database: Any) -> bool:
    """In memory, or a ``file:`` URI opened read-only: nothing is kept in a file of the caller's own."""
    text = database_text(database)
    if text is None:
        return False
    if text in ("", ":memory:"):
        return True
    if not text.startswith("file:"):
        return False
    path, _, query = text[5:].partition("?")
    if path in ("", ":memory:"):
        return True
    params = {}
    for pair in query.split("&"):
        name, _, value = pair.partition("=")
        params[name] = value
    return params.get("mode") in ("ro", "memory") or params.get("immutable") == "1"


# ------------------------------------------------------------------ the hook


@dataclass
class _Guard:
    roots: tuple[tuple[str, str], ...]  # (root path with a trailing separator, _PLUGINS | _PAGES)
    runtime_dirs: tuple[str, ...]  # code that decides for itself
    legacy: frozenset[str]
    owners: dict[str, Optional[tuple[str, Optional[str]]]] = field(default_factory=dict)
    warned: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def owner(self, filename: str) -> Optional[tuple[str, Optional[str]]]:
        """("plugin", key) for plugin code, ("runtime", None) for the runtime's own, None for anything else."""
        found = self.owners.get(filename, False)
        if found is not False:
            return found  # type: ignore[return-value]
        result: Optional[tuple[str, Optional[str]]] = None
        if filename and not filename.startswith("<"):
            real = os.path.realpath(filename)
            for root, kind in self.roots:
                if real.startswith(root):
                    parts = tuple(Path(real[len(root):]).parts)
                    result = ("plugin", installed_plugin_key(parts, pages=kind == _PAGES))
                    break
            else:
                if any(real.startswith(directory) for directory in self.runtime_dirs):
                    result = ("runtime", None)
        self.owners[filename] = result
        return result

    def plugin_calling(self, frame: Any) -> Optional[str]:
        """The plugin whose code made this call, looking past libraries; None when the runtime made it."""
        depth = 0
        while frame is not None and depth < _MAX_FRAMES:
            found = self.owner(frame.f_code.co_filename)
            if found is not None:
                kind, key = found
                return key if kind == "plugin" else None
            frame = frame.f_back
            depth += 1
        return None

    def check(self, database: Any, frame: Any) -> None:
        if harmless_database(database):
            return
        plugin = self.plugin_calling(frame)
        if plugin is None:
            return
        name = os.path.basename(database_text(database) or "") or "SQLite 文件"
        if plugin in self.legacy:
            with self.lock:
                first = plugin not in self.warned
                self.warned.add(plugin)
            if first:
                log.warning("scene_data.sqlite_legacy", {
                    "plugin": plugin, "database": name,
                    "hint": "it keeps data in a SQLite file; move it to the scene data service (flocks.scene_data)",
                })
            return
        log.warning("scene_data.sqlite_blocked", {"plugin": plugin, "database": name})
        raise SQLiteWriteBlocked(plugin, name)


_state: Optional[_Guard] = None
_hook_added = False
_hook_lock = threading.Lock()


def _audit(event: str, args: tuple) -> None:
    if event != "sqlite3.connect":
        return
    guard = _state
    if guard is not None:
        guard.check(args[0] if args else None, sys._getframe(1))


def _root_text(path: Path) -> str:
    return os.path.join(os.path.realpath(path), "")


def activate(
    plugin_roots: Iterable[Path],
    legacy: Iterable[str],
    *,
    page_roots: Iterable[Path] = (),
    runtime_dirs: Optional[Iterable[Path]] = None,
) -> None:
    """Stop plugin code under *plugin_roots* (and *page_roots*) from opening SQLite files, except *legacy* plugins."""
    global _state, _hook_added
    if runtime_dirs is None:
        runtime_dirs = _runtime_dirs()
    roots = [(_root_text(root), _PAGES) for root in page_roots]
    roots += [(_root_text(root), _PLUGINS) for root in plugin_roots]
    # The deepest root decides: pages kept inside the plugin root are pages.
    roots.sort(key=lambda item: len(item[0]), reverse=True)
    guard = _Guard(
        roots=tuple(dict.fromkeys(roots)),
        runtime_dirs=tuple(_root_text(directory) for directory in runtime_dirs),
        legacy=frozenset(legacy),
    )
    with _hook_lock:
        _state = guard
        if not _hook_added:
            sys.addaudithook(_audit)  # audit hooks stay for the life of the process
            _hook_added = True


def deactivate() -> None:
    """Let SQLite opens through again (the hook stays, doing nothing)."""
    global _state
    with _hook_lock:
        _state = None


def active() -> bool:
    return _state is not None


def legacy_plugins() -> frozenset[str]:
    """Keys of the plugins let through by the running guard; empty where it is not running."""
    guard = _state
    return guard.legacy if guard is not None else frozenset()


def _runtime_dirs() -> list[Path]:
    """The runtime's own code: flocks, and the packages of the database backend that replaces parts of it."""
    import flocks
    from flocks import db_backend

    dirs = [Path(flocks.__file__).parent]
    state = db_backend.installed()
    for top in sorted({target.split(".")[0] for target in (state.replacements.values() if state else ())}):
        module = sys.modules.get(top)
        if top != "flocks" and module is not None and getattr(module, "__file__", None):
            dirs.append(Path(module.__file__).parent)
    return dirs


def plugin_roots() -> tuple[list[Path], list[Path]]:
    """(plugin roots, page roots) whose code is scene code: the user's, and the project's."""
    from flocks.config.config import get_user_plugins_root
    from flocks.contracts.webui.store import get_legacy_webui_pages_root, get_webui_pages_root
    from flocks.project.instance import Instance

    plugins = [get_user_plugins_root()]
    project = Instance.get_directory()
    plugins.append(Path(project or Path.cwd()) / ".flocks" / "plugins")
    pages = [get_webui_pages_root(), get_legacy_webui_pages_root()]
    return plugins, pages


def scan_sqlite_plugins(plugin_roots: Iterable[Path], page_roots: Iterable[Path] = ()) -> list[str]:
    """Keys of the installed plugins whose code keeps data in SQLite files, sorted."""
    from flocks.scene_data import lint

    keys: set[str] = set()
    plugin_roots = [Path(root).resolve() for root in plugin_roots]
    page_roots = [
        Path(root).resolve() for root in page_roots
        if not any(Path(root).resolve().is_relative_to(parent) for parent in plugin_roots)
    ]
    for root, pages in [*((root, False) for root in plugin_roots), *((root, True) for root in page_roots)]:
        if not root.is_dir():
            continue
        for path in lint.iter_files(root):
            if lint.keeps_sqlite_files(lint.check_file(path, path.name)):
                key = installed_plugin_key(path.relative_to(root).parts, pages=pages)
                if key:
                    keys.add(key)
    return sorted(keys)


async def install() -> bool:
    """Start the guard where the main database is not SQLite; whether it started."""
    import asyncio

    from flocks import coordination
    from flocks.scene_data.backend import on_sqlite
    from flocks.storage.storage import Storage

    if on_sqlite():
        return False
    plugins, pages = plugin_roots()
    stored = await Storage.get(LEGACY_KEY)
    if not isinstance(stored, list):
        found = await asyncio.to_thread(scan_sqlite_plugins, plugins, pages)
        stored = await coordination.shared_setdefault(LEGACY_KEY, found)
        if found:
            log.info("scene_data.sqlite_legacy.recorded", {"plugins": found})
    legacy = [key for key in stored if isinstance(key, str)] if isinstance(stored, list) else []
    activate(plugins, legacy, page_roots=pages)
    return True


__all__ = [
    "LEGACY_KEY",
    "PACKAGE_KIND_DIRS",
    "SQLiteWriteBlocked",
    "TOOL_GROUPS",
    "activate",
    "active",
    "deactivate",
    "harmless_database",
    "install",
    "installed_plugin_key",
    "legacy_plugins",
    "package_plugin_key",
    "plugin_roots",
    "scan_sqlite_plugins",
]
