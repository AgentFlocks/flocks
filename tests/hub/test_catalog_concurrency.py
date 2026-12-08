"""Catalog contention, invalidation and root isolation without live user data."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading

import pytest

from flocks.hub import catalog


@pytest.fixture(autouse=True)
def isolated():
    catalog.clear_catalog_caches()
    yield
    catalog.clear_catalog_caches()


def track_wait(monkeypatch):
    waiting = threading.Event()
    original = catalog.Future

    class ObservedFuture(original):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout=timeout)

    monkeypatch.setattr(catalog, 'Future', ObservedFuture)
    return waiting


def test_slow_cold_build_does_not_block_hot_or_unrelated_root(monkeypatch):
    state = threading.local()
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: ((state.root, 1, 1),))
    def build(signature):
        root = signature[0][0]
        if root == 'slow':
            entered.set()
            assert release.wait(3)
        return (root,)
    monkeypatch.setattr(catalog, '_build_catalog_entries', build)
    def read(root):
        state.root = root
        return catalog._catalog_entries_snapshot()
    assert read('hot') == ('hot',)
    with ThreadPoolExecutor(max_workers=3) as pool:
        slow = pool.submit(read, 'slow')
        try:
            assert entered.wait(1)
            assert pool.submit(read, 'hot').result(timeout=.5) == ('hot',)
            assert pool.submit(read, 'different-user-root').result(timeout=.5) == ('different-user-root',)
            assert not slow.done()
        finally:
            release.set()
        assert slow.result(timeout=1) == ('slow',)


def test_same_signature_concurrent_reads_build_once(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    waiting = track_wait(monkeypatch)
    calls = []
    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: ())
    def build(signature):
        calls.append(signature)
        entered.set()
        assert release.wait(3)
        return ('complete',)
    monkeypatch.setattr(catalog, '_build_catalog_entries', build)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [pool.submit(catalog._catalog_entries_snapshot) for _ in range(4)]
        try:
            assert entered.wait(1) and waiting.wait(1)
            assert len(calls) == 1
        finally:
            release.set()
        assert [r.result(timeout=1) for r in results] == [('complete',)] * 4
    assert len(calls) == 1 and not catalog._CATALOG_BUILDS


def test_refresh_wakes_waiters_and_never_publishes_old_build(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    waiting = track_wait(monkeypatch)
    old_generation = catalog._CATALOG_GENERATION
    generations = []
    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: ())
    def build(signature):
        generation = catalog._cache_generation()
        generations.append(generation)
        if generation == old_generation:
            entered.set()
            assert release.wait(3)
            # A refresh must not make an old build use the new cache epoch.
            assert catalog._cache_generation() == old_generation
            return ('old',)
        return ('new-install-state',)
    monkeypatch.setattr(catalog, '_build_catalog_entries', build)
    with ThreadPoolExecutor(max_workers=3) as pool:
        old = pool.submit(catalog._catalog_entries_snapshot)
        assert entered.wait(1)
        waiter = pool.submit(catalog._catalog_entries_snapshot)
        try:
            assert waiting.wait(1)
            catalog.clear_catalog_caches()
            assert pool.submit(catalog._catalog_entries_snapshot).result(timeout=.5) == ('new-install-state',)
            assert waiter.result(timeout=.5) == ('new-install-state',)
            assert not old.done()
        finally:
            release.set()
        assert old.result(timeout=1) == ('new-install-state',)
    assert generations == [old_generation, old_generation + 1]
    assert catalog._catalog_entries_snapshot() == ('new-install-state',)
    assert not catalog._CATALOG_BUILDS


def test_builder_failure_unblocks_joined_request_and_next_read_recovers(monkeypatch):
    release = threading.Event()
    waiting = track_wait(monkeypatch)
    fail = True
    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: ())
    def build(signature):
        if fail:
            assert release.wait(3)
            raise ValueError('fixture failure')
        return ('recovered',)
    monkeypatch.setattr(catalog, '_build_catalog_entries', build)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(catalog._catalog_entries_snapshot) for _ in range(2)]
        try:
            assert waiting.wait(1)
        finally:
            release.set()
        for result in results:
            with pytest.raises(ValueError, match='fixture failure'):
                result.result(timeout=1)
    fail = False
    assert not catalog._CATALOG_BUILDS
    assert catalog._catalog_entries_snapshot() == ('recovered',)


def test_snapshot_lru_is_bounded_and_signature_change_rebuilds(monkeypatch):
    marker, calls = 0, []
    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: ((str(marker), marker, marker),))
    def build(signature):
        calls.append(signature)
        return (signature,)
    monkeypatch.setattr(catalog, '_build_catalog_entries', build)
    for marker in range(12):
        assert catalog._catalog_entries_snapshot()[0][0][0] == str(marker)
    assert len(catalog._CATALOG_SNAPSHOTS) == 8
    catalog._catalog_entries_snapshot()
    assert len(calls) == 12
    marker = 0
    catalog._catalog_entries_snapshot()
    assert len(calls) == 13


def test_index_taxonomy_and_manifest_lookup_are_root_scoped(tmp_path, monkeypatch):
    roots = [tmp_path / 'a', tmp_path / 'b']
    for i, root in enumerate(roots):
        root.mkdir()
        (root / 'index.json').write_text(json.dumps({'schemaVersion': 'hub.index.v1', 'plugins': []}))
        (root / 'taxonomy.json').write_text(json.dumps({'schemaVersion': 'hub.taxonomy.v1', 'categories': []}))
    # Equal size/timestamps are not enough: the root path must be part of keys.
    # The bundled root alone: no extension lists anything here.
    from flocks.hub import paths

    monkeypatch.setattr(paths, "_EXTENSION_HUB_ROOTS", {})
    chosen = roots[0]
    monkeypatch.setattr(catalog, 'get_bundled_hub_root', lambda: chosen)
    first = catalog.load_index()
    taxonomy = catalog.load_taxonomy()
    chosen = roots[1]
    assert catalog.load_index() is not first
    assert catalog.load_taxonomy() is not taxonomy
    assert catalog._manifest_path_lookup() == {}
    chosen = roots[0]
    assert catalog.load_index() is first


def test_build_memo_is_local_and_safe_yaml_rejects_python_tags(tmp_path):
    path = tmp_path / 'fixture.yaml'
    path.write_text('name: first\nnested: &value {enabled: true}\ncopy: *value\n')
    token = catalog._BUILD_MEMO.set({})
    try:
        first = catalog._read_yaml(path)
        path.write_text('name: second\n')
        assert catalog._read_yaml(path) is first
    finally:
        catalog._BUILD_MEMO.reset(token)
    assert catalog._read_yaml(path)['name'] == 'second'
    assert first['nested'] == first['copy'] == {'enabled': True}
    import yaml
    with pytest.raises(yaml.constructor.ConstructorError):
        catalog._safe_yaml('!!python/object/apply:os.system ["false"]')


def test_background_builder_never_holds_global_lock(monkeypatch):
    def build(_):
        acquired = catalog._CATALOG_ENTRIES_LOCK.acquire(blocking=False)
        assert acquired, 'catalog construction must run outside the cache lock'
        catalog._CATALOG_ENTRIES_LOCK.release()
        return ()

    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: ())
    monkeypatch.setattr(catalog, '_build_catalog_entries', build)
    assert catalog._catalog_entries_snapshot() == ()


def _counted_readings(monkeypatch):
    readings = []
    real = catalog._read_scene_view
    monkeypatch.setattr(catalog, '_read_scene_view', lambda: readings.append(1) or real())
    return readings


def _scene_catalog(monkeypatch, tmp_path):
    """One scene suite installed here, shipping workspace demo_ui and needing skill demo-skill; the
    catalog snapshot follows their files as the real one does."""
    from types import SimpleNamespace

    from flocks.hub import local

    manifest_file = tmp_path / 'hub' / 'demo-suite.json'
    manifest_file.parent.mkdir()
    manifest_file.write_text(json.dumps({'components': [{'type': 'webui', 'id': 'demo_ui'}, {'type': 'skill', 'id': 'demo-skill'}]}), encoding='utf-8')
    copy = local.install_dir('component', 'demo-suite', 'global')
    copy.mkdir(parents=True)
    (copy / 'component.json').write_text(json.dumps({'components': [{'type': 'webui', 'id': 'demo_ui'}]}), encoding='utf-8')
    skill = local.install_dir('skill', 'demo-skill', 'global')
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('---\nname: demo-skill\n---\n', encoding='utf-8')

    def snapshot():
        complete = (skill / 'SKILL.md').is_file()
        return (
            SimpleNamespace(type='component', id='demo-suite', installPath=str(copy),
                            state='installed' if complete else 'partial', guidedInstall=None),
            SimpleNamespace(type='skill', id='demo-skill', installPath=str(skill) if complete else None,
                            state='installed' if complete else 'available', guidedInstall=None),
        )

    def manifest(_kind, _plugin_id):
        data = json.loads(manifest_file.read_text(encoding='utf-8'))
        return SimpleNamespace(components=[SimpleNamespace(**ref) for ref in data['components']])

    monkeypatch.setattr(catalog, '_catalog_entries_snapshot', snapshot)
    monkeypatch.setattr(catalog, 'load_manifest', manifest)
    monkeypatch.setattr(catalog, 'manifest_path', lambda _kind, _plugin_id: manifest_file)
    return SimpleNamespace(manifest=manifest_file, copy=copy, skill=skill, readings=_counted_readings(monkeypatch))


def test_scene_suites_are_read_again_only_when_what_they_were_read_from_moves(monkeypatch, tmp_path, isolated_hub_env):
    """The page routes read the scene suites on every request: they are read once and again only
    when a file they were read from moved, whoever moved it (the skill, workflow, agent and tool
    pages tell the catalog nothing), or when this process changed something.  At once.  Another
    plugin's files coming and going are not looked at; the install records are one file for every
    plugin, so writing them (as a page deleting any plugin does) reads the suites again."""
    from flocks.hub import local
    from flocks.hub.scenes import clock as scene_clock

    scene = _scene_catalog(monkeypatch, tmp_path)
    scans = []
    real_key = catalog._catalog_entries_cache_key
    monkeypatch.setattr(catalog, '_catalog_entries_cache_key', lambda: scans.append(1) or real_key())
    assert catalog.scene_suite_workspace_owners() == {'demo_ui': 'demo-suite'}
    assert catalog.scene_suite('demo-suite').state == 'installed'
    assert len(scene.readings) == 1
    scanned = len(scans)
    for _ in range(3):
        catalog.scene_suite_workspace_owners()
        catalog.scene_suite('demo-suite')
    assert len(scene.readings) == 1 and len(scans) == scanned  # no stat of every plugin
    # Other plugins come and go: not looked at.
    other = local.install_dir('skill', 'other-skill', 'global')
    other.mkdir()
    (other / 'SKILL.md').write_text('---\nname: other-skill\n---\n', encoding='utf-8')
    local.install_dir('workflow', 'other-flow', 'project').mkdir(parents=True)
    catalog.scene_suite('demo-suite')
    assert len(scene.readings) == 1
    # A part's manifest removed in place: the suite's state is read again.  Whose workspace is
    # whose does not follow the parts.
    (scene.skill / 'SKILL.md').unlink()
    assert catalog.scene_suite_workspace_owners() == {'demo_ui': 'demo-suite'}
    assert len(scene.readings) == 1
    assert catalog.scene_suite('demo-suite').state == 'partial'
    assert len(scene.readings) == 2
    # The installed copy's component.json and the suite's manifest rewritten in place.
    (scene.copy / 'component.json').write_text(json.dumps({'components': [{'type': 'webui', 'id': 'kept_ui'}]}), encoding='utf-8')
    assert catalog.scene_suite_workspace_owners() == {'kept_ui': 'demo-suite', 'demo_ui': 'demo-suite'}
    scene.manifest.write_text(json.dumps({'components': [{'type': 'webui', 'id': 'listed_ui'}]}), encoding='utf-8')
    assert catalog.scene_suite_workspace_owners() == {'kept_ui': 'demo-suite', 'listed_ui': 'demo-suite'}
    read = len(scene.readings)
    # The install records written (what every page that deletes a plugin does).
    local.remove_installed_record('skill', 'other-skill')
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == read + 1
    # What this process changes: an install, update, uninstall or refresh; hub content.
    catalog.clear_catalog_caches()
    catalog.scene_suite_workspace_owners()
    scene_clock.changed()
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == read + 3
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == read + 3


def test_scene_suites_are_read_per_project(monkeypatch, tmp_path, isolated_hub_env):
    from flocks.hub import local

    scene = _scene_catalog(monkeypatch, tmp_path)
    project = {'dir': tmp_path / 'first'}
    # The project directory is each request's own (Instance.provide).
    monkeypatch.setattr(local, '_project_plugins_root', lambda: project['dir'] / '.flocks' / 'plugins')
    catalog.scene_suite_workspace_owners()
    project['dir'] = tmp_path / 'second'
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == 2
    project['dir'] = tmp_path / 'first'
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == 2


def test_scene_suites_moving_while_read_are_read_again(monkeypatch, tmp_path, isolated_hub_env):
    """A file read directly moved while the suites were read: they are read again at once; still
    moving after a few readings, the last one serves this request and is not kept."""
    scene = _scene_catalog(monkeypatch, tmp_path)
    real_manifest = catalog.load_manifest
    moves = {'left': 1, 'done': 0}

    def moving(kind, plugin_id):
        if moves['left']:
            moves['left'] -= 1
            moves['done'] += 1
            (scene.copy / 'component.json').write_text(
                json.dumps({'components': [{'type': 'webui', 'id': 'moved_' + 'x' * moves['done']}]}), encoding='utf-8')
        return real_manifest(kind, plugin_id)

    monkeypatch.setattr(catalog, 'load_manifest', moving)
    assert catalog.scene_suite_workspace_owners() == {'moved_x': 'demo-suite', 'demo_ui': 'demo-suite'}
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == 1  # read twice in that one reading, then kept
    moves['left'] = 1000
    catalog.clear_catalog_caches()  # read again: it keeps moving now
    catalog.scene_suite_workspace_owners()
    catalog.scene_suite_workspace_owners()
    assert len(scene.readings) == 3
    assert moves['done'] == 1 + 2 * catalog._SCENE_VIEW_ATTEMPTS


def test_scene_suites_are_read_once_for_requests_asking_together(monkeypatch, tmp_path, isolated_hub_env):
    scene = _scene_catalog(monkeypatch, tmp_path)
    real_snapshot = catalog._catalog_entries_snapshot
    entered, release = threading.Event(), threading.Event()

    def slow():
        entered.set()
        assert release.wait(3)
        return real_snapshot()

    monkeypatch.setattr(catalog, '_catalog_entries_snapshot', slow)
    with ThreadPoolExecutor(6) as pool:
        futures = [pool.submit(catalog.scene_suite_workspace_owners) for _ in range(6)]
        assert entered.wait(3)
        release.set()
        answers = [future.result(timeout=5) for future in futures]
    assert answers == [{'demo_ui': 'demo-suite'}] * 6
    assert len(scene.readings) == 1


def test_a_tool_part_not_found_is_looked_for_in_the_whole_tool_tree(monkeypatch, tmp_path, isolated_hub_env):
    """Tools are found at any depth of their tree: while a suite's tool is not found, a change
    anywhere in the tree has the suite read again; once found, only its own folder is looked at."""
    from types import SimpleNamespace

    from flocks.hub import local

    tools = local.install_root('tool', 'global')
    (tools / 'api').mkdir(parents=True)
    found = tools / 'api' / 'vendor'

    def snapshot():
        present = (found / 'demo-tool.yaml').is_file()
        return (
            SimpleNamespace(type='component', id='demo-suite', installPath=None,
                            state='installed' if present else 'partial', guidedInstall=None),
            SimpleNamespace(type='tool', id='demo-tool', installPath=str(found) if present else None,
                            state='installed' if present else 'available', guidedInstall=None),
        )

    monkeypatch.setattr(catalog, '_catalog_entries_snapshot', snapshot)
    monkeypatch.setattr(catalog, 'load_manifest', lambda _kind, _plugin_id: SimpleNamespace(
        components=[SimpleNamespace(type='tool', id='demo-tool')]))
    readings = _counted_readings(monkeypatch)
    assert catalog.scene_suite('demo-suite').state == 'partial'
    found.mkdir()
    (found / 'demo-tool.yaml').write_text('name: demo-tool\n', encoding='utf-8')
    assert catalog.scene_suite('demo-suite').state == 'installed'
    assert len(readings) == 2
    other = tools / 'api' / 'other'
    other.mkdir()
    (other / 'other.yaml').write_text('name: other\n', encoding='utf-8')
    assert catalog.scene_suite('demo-suite').state == 'installed'
    assert len(readings) == 2
    (found / 'demo-tool.yaml').unlink()
    assert catalog.scene_suite('demo-suite').state == 'partial'
    assert len(readings) == 3
