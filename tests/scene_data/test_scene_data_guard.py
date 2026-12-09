"""The guard where the main database is not SQLite: plugin code may not open SQLite files of its own."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

from flocks import coordination
from flocks.scene_data import backend, guard
from flocks.scene_data.guard import SQLiteWriteBlocked
from flocks.scene_data.sqlite_store import SQLiteStore

PLUGIN = '''
import sqlite3

def open_db(path, **kw):
    return sqlite3.connect(path, **kw)

def through(fn, *args):
    return fn(*args)
'''


def _load(path: Path, source: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"plugin_{abs(hash(str(path)))}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def library_open(path):
    """Code that is neither plugin nor runtime: the guard looks past it to who called it."""
    return sqlite3.connect(path)


@pytest.fixture
def plugins(tmp_path):
    root = tmp_path / "plugins"
    yield root
    guard.deactivate()


def test_plugin_code_opening_a_sqlite_file_is_stopped(plugins, tmp_path):
    tool = _load(plugins / "tools" / "python" / "drill" / "drill.handler.py", PLUGIN)
    guard.activate([plugins], [], page_roots=[plugins / "contracts" / "webui"])
    with pytest.raises(SQLiteWriteBlocked) as caught:
        tool.open_db(str(tmp_path / "drill.db"))
    assert caught.value.plugin == "tool:drill"
    assert caught.value.database == "drill.db"
    assert "SceneData(\"<场景 ID>\")" in str(caught.value)
    assert isinstance(caught.value, PermissionError)
    assert not (tmp_path / "drill.db").exists()


def test_memory_and_read_only_opens_stay_allowed(plugins, tmp_path):
    tool = _load(plugins / "tools" / "python" / "drill" / "drill.handler.py", PLUGIN)
    sqlite3.connect(tmp_path / "evidence.db").close()  # the test's own file, made before the guard
    guard.activate([plugins], [])
    tool.open_db(":memory:").close()
    tool.open_db("file::memory:?cache=shared", uri=True).close()
    tool.open_db(f"file:{tmp_path / 'evidence.db'}?mode=ro", uri=True).close()
    tool.open_db(f"file:{tmp_path / 'evidence.db'}?immutable=1", uri=True).close()
    with pytest.raises(SQLiteWriteBlocked):
        tool.open_db(f"file:{tmp_path / 'evidence.db'}?mode=rw", uri=True)


def test_pages_are_recognised_by_their_workspace(plugins, tmp_path):
    page = _load(plugins / "contracts" / "webui" / "phishing_drill_ui" / "drill-home" / "api" / "handlers.py", PLUGIN)
    guard.activate([plugins], [], page_roots=[plugins / "contracts" / "webui"])
    with pytest.raises(SQLiteWriteBlocked) as caught:
        page.open_db(str(tmp_path / "x.db"))
    assert caught.value.plugin == "webui:phishing_drill_ui"


def test_a_library_between_plugin_and_sqlite_does_not_hide_the_plugin(plugins, tmp_path):
    tool = _load(plugins / "skills" / "ops" / "helper.py", PLUGIN)
    guard.activate([plugins], [])
    with pytest.raises(SQLiteWriteBlocked) as caught:
        tool.through(library_open, str(tmp_path / "x.db"))
    assert caught.value.plugin == "skill:ops"


def test_the_runtime_decides_for_itself_even_when_a_plugin_called_it(plugins, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "data"))
    tool = _load(plugins / "tools" / "python" / "drill" / "drill.handler.py", PLUGIN)
    guard.activate([plugins], [])
    store = tool.through(SQLiteStore, tmp_path / "data" / "scene_data.db")
    assert tool.through(store.call, "collections", {"scene": "drill"}) == {"collections": []}
    # Neither plugin nor runtime code anywhere on the stack: not the guard's business.
    library_open(str(tmp_path / "own.db")).close()


def test_legacy_plugins_pass_with_one_warning(plugins, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(guard.log, "warning", lambda event, data=None: warnings.append((event, data)))
    tool = _load(plugins / "tools" / "python" / "drill" / "drill.handler.py", PLUGIN)
    guard.activate([plugins], ["tool:drill"])
    tool.open_db(str(tmp_path / "a.db")).close()
    tool.open_db(str(tmp_path / "b.db")).close()
    assert [event for event, _ in warnings] == ["scene_data.sqlite_legacy"]
    assert warnings[0][1]["plugin"] == "tool:drill"
    # The package check reads the same list.
    assert guard.legacy_plugins() == frozenset({"tool:drill"})


def test_deactivated_guard_lets_everything_through(plugins, tmp_path):
    tool = _load(plugins / "tools" / "python" / "drill" / "drill.handler.py", PLUGIN)
    guard.activate([plugins], [])
    guard.deactivate()
    tool.open_db(str(tmp_path / "x.db")).close()
    assert not guard.active()
    assert guard.legacy_plugins() == frozenset()


@pytest.mark.parametrize(
    ("parts", "pages", "key"),
    [
        (("contracts", "webui", "drill_ui", "home", "api", "handlers.py"), False, "webui:drill_ui"),
        (("drill_ui", "home", "api", "handlers.py"), True, "webui:drill_ui"),
        (("user_defined_pages", "old-page", "api", "handlers.py"), False, "webui:old-page"),
        (("tools", "device", "phishing_drill_v1_0_0", "x.handler.py"), False, "tool:phishing_drill_v1_0_0"),
        (("tools", "python", "single.py"), False, "tool:single"),
        (("tools", "mine", "x.py"), False, "tool:mine"),
        (("skills", "phishing-drill-ops", "scripts", "drill_core.py"), False, "skill:phishing-drill-ops"),
        (("workflows", "triage", "nodes.py"), False, "workflow:triage"),
        (("agents", "rex", "x.py"), False, "agent:rex"),
        (("components", "c1", "x.py"), False, "component:c1"),
        (("hooks.py",), False, "plugin:hooks"),
    ],
)
def test_installed_plugin_keys(parts, pages, key):
    assert guard.installed_plugin_key(parts, pages=pages) == key


@pytest.mark.parametrize(
    ("parts", "key"),
    [
        (("plugins", "webuis", "drill_ui", "home", "api", "handlers.py"), "webui:drill_ui"),
        (("plugins", "tools", "device", "phishing_drill_v1_0_0", "x.handler.py"), "tool:phishing_drill_v1_0_0"),
        (("plugins", "tools", "python", "single.py"), "tool:single"),
        (("plugins", "skills", "ops", "scripts", "a.py"), "skill:ops"),
        (("plugins", "workflows", "triage", "x.py"), "workflow:triage"),
        (("scripts", "build.py"), None),
        (("plugins", "unknown", "x", "y.py"), None),
        (("plugins", "tools", "device"), None),
    ],
)
def test_package_plugin_keys_match_installed_ones(parts, key):
    assert guard.package_plugin_key(parts) == key


def test_scan_finds_plugins_keeping_sqlite_files(tmp_path):
    root = tmp_path / "plugins"
    (root / "tools" / "device" / "drill").mkdir(parents=True)
    (root / "tools" / "device" / "drill" / "h.py").write_text("import sqlite3\nsqlite3.connect('d.db')\n")
    (root / "skills" / "clean").mkdir(parents=True)
    (root / "skills" / "clean" / "s.py").write_text("print('no database')\n")
    pages = root / "contracts" / "webui"
    (pages / "drill_ui" / "home" / "api").mkdir(parents=True)
    (pages / "drill_ui" / "home" / "api" / "handlers.py").write_text("import sqlite3\nsqlite3.connect('p.db')\n")
    assert guard.scan_sqlite_plugins([root], [pages]) == ["tool:drill", "webui:drill_ui"]


async def test_install_records_the_legacy_plugins_once_and_starts(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    (root / "tools" / "device" / "drill").mkdir(parents=True)
    (root / "tools" / "device" / "drill" / "h.py").write_text("import sqlite3\nsqlite3.connect('d.db')\n")
    stored = {}

    class FakeStorage:
        @staticmethod
        async def get(key):
            return stored.get(key)

    async def setdefault(key, value):
        return stored.setdefault(key, value)

    import flocks.storage.storage as storage_module

    monkeypatch.setattr(backend, "on_sqlite", lambda: False)
    monkeypatch.setattr(storage_module, "Storage", FakeStorage)
    monkeypatch.setattr(coordination, "shared_setdefault", setdefault)
    monkeypatch.setattr(guard, "plugin_roots", lambda: ([root], []))
    try:
        assert await guard.install() is True
        assert stored == {guard.LEGACY_KEY: ["tool:drill"]}
        assert guard._state.legacy == frozenset({"tool:drill"})
        # Installed later: no longer recorded as legacy.
        (root / "tools" / "device" / "newer").mkdir(parents=True)
        (root / "tools" / "device" / "newer" / "h.py").write_text("import sqlite3\nsqlite3.connect('n.db')\n")
        assert await guard.install() is True
        assert guard._state.legacy == frozenset({"tool:drill"})
    finally:
        guard.deactivate()


async def test_install_does_nothing_on_sqlite(monkeypatch):
    monkeypatch.setattr(backend, "on_sqlite", lambda: True)
    assert await guard.install() is False
    assert not guard.active()
