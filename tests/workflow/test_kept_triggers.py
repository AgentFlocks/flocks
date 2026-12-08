"""The triggers set up on a workflow stay when somebody else replaces its definition (INC-D2F0A4B8)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from flocks.config.config import Config
from flocks.server.routes import workflow as workflow_routes
from flocks.storage.storage import Storage
from flocks.tool import nofollow
from flocks.workflow import fs_store, kept_triggers
from flocks.workflow.store import WorkflowStore
from flocks.workflow.triggers.models import TriggerDefinition
from flocks.workflow.triggers.runtime import TriggerRuntime

WORKFLOW_ID = "shipped_triage"
DEFINITION = {
    "name": WORKFLOW_ID,
    "start": "n1",
    "nodes": [{"id": "n1", "type": "python", "code": "outputs['ok'] = True"}],
    "edges": [],
}
WEBHOOK = {
    "id": "hook",
    "type": "webhook",
    "enabled": True,
    "source": {"method": "POST"},
    "auth": {"type": "api_key", "apiKey": "demo-hook-value"},  # secret-guard: allow
}
SCHEDULE_OFF = {"id": "sched", "type": "schedule", "enabled": False, "source": {"mode": "cron", "cron": "0 4 * * *"}}


def _reset_state() -> None:
    Config._global_config = None
    Config._cached_config = None
    Storage._db_path = None
    Storage._initialized = False
    Storage._init_pid = None
    WorkflowStore._initialized = False
    WorkflowStore._conn = None
    WorkflowStore._completion_conn = None
    WorkflowStore._init_pid = None
    WorkflowStore._db_path = None
    WorkflowStore._completion_lock = None
    WorkflowStore._writer_open_lock = None


class Installation:
    """An installation's tree (with the workflow it ships), the directory it runs from, and the user's data."""

    def __init__(self, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.tree = base / "installation"
        self.shipped = self.tree / ".flocks" / "plugins" / "workflows"
        self.home = base / "home"
        self.root = self.home / ".flocks"
        self.user_level = self.root / "plugins" / "workflows"
        self.put_definition(self.shipped)
        self.root.mkdir(parents=True)
        monkeypatch.setenv("FLOCKS_ROOT", str(self.root))
        monkeypatch.setattr(fs_store, "_SYSTEM_WORKFLOW_ROOT", self.shipped)
        self.run_from(self.tree)

    def put_definition(self, root: Path, definition: dict = DEFINITION, workflow_id: str = WORKFLOW_ID) -> Path:
        """A package as somebody ships it, in *root*: what an update does to an edited one."""
        wf_dir = root / workflow_id
        if wf_dir.exists():
            shutil.rmtree(wf_dir)
        wf_dir.mkdir(parents=True)
        (wf_dir / "workflow.json").write_text(json.dumps(definition), encoding="utf-8")
        (wf_dir / "meta.json").write_text('{"group": "triage"}', encoding="utf-8")
        return wf_dir

    def run_from(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.monkeypatch.chdir(directory)
        self.monkeypatch.setattr(fs_store, "_workspace_root", None)

    def as_managed_release(self) -> Path:
        """Run as a managed release does: from the home, what it ships copied to the user level and recorded."""
        self.put_definition(self.shipped)  # the release's own tree
        package = self.put_definition(self.user_level)
        record = {"version": 1, "packages": {f"workflows/{WORKFLOW_ID}": "a digest"}}
        (self.root / "plugins" / ".flockspro-shipped.json").write_text(json.dumps(record), encoding="utf-8")
        self.run_from(self.home)
        return package

    @property
    def kept_file(self) -> Path:
        return Config.get_data_path() / "workflow_triggers" / f"{WORKFLOW_ID}.json"


def read() -> dict:
    return fs_store.read_workflow_from_fs(WORKFLOW_ID)["workflowJson"]


def triggers():
    """The triggers of the definition the workflow runs on; None when it declares none."""
    return kept_triggers.declared(read())


def ids_and_state() -> dict:
    return {t["id"]: t["enabled"] for t in triggers()}


def content(wf_dir: Path) -> dict:
    return {path.name: path.read_bytes() for path in sorted(wf_dir.iterdir())}


@pytest.fixture
async def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "flocks_data"))
    _reset_state()
    await Storage.init()
    from flocks.ingest.kafka.manager import default_manager as kafka
    from flocks.ingest.syslog.manager import default_manager as syslog
    from flocks.workflow.poller_manager import default_manager as poller

    for manager in (kafka, syslog, poller):
        for name in ("start_all", "stop_all"):
            monkeypatch.setattr(manager, name, AsyncMock())
    yield Installation(tmp_path, monkeypatch)
    await WorkflowStore.close()
    _reset_state()


async def save(*saved: dict) -> None:
    """Save the workflow's triggers as the trigger routes do."""
    data = fs_store.read_workflow_from_fs(WORKFLOW_ID)
    await workflow_routes._persist_workflow_triggers(
        WORKFLOW_ID, data, [TriggerDefinition.model_validate(t) for t in saved],
    )


async def start_and_stop() -> None:
    runtime = TriggerRuntime()
    await runtime.start_all()
    await runtime.stop_all()


async def test_triggers_are_saved_in_the_file_and_kept_apart(installation: Installation) -> None:
    await save(WEBHOOK, SCHEDULE_OFF)

    assert ids_and_state() == {"hook": True, "sched": False}
    in_file = json.loads((installation.shipped / WORKFLOW_ID / "workflow.json").read_text(encoding="utf-8"))["triggers"]
    assert in_file == triggers() == kept_triggers.load(WORKFLOW_ID).triggers
    if sys.platform != "win32":  # a webhook's key is in it
        assert os.stat(installation.kept_file).st_mode & 0o077 == 0


async def test_saving_triggers_leaves_a_releases_copy_as_it_is(installation: Installation) -> None:
    package = installation.as_managed_release()
    before = content(package)

    await save(WEBHOOK, SCHEDULE_OFF)

    assert ids_and_state() == {"hook": True, "sched": False}
    assert content(package) == before


async def test_an_update_that_replaces_the_definition_keeps_its_triggers(installation: Installation) -> None:
    await save(WEBHOOK, SCHEDULE_OFF)
    before = triggers()

    installation.put_definition(installation.shipped, {**DEFINITION, "description": "a newer release"})

    # At once, not only after a start has put anything back: the first webhook is answered.
    assert triggers() == before
    assert read()["description"] == "a newer release"
    await start_and_stop()
    assert triggers() == before
    legacy = await WorkflowStore.get_config(WORKFLOW_ID, kind="workflow_poller_config")
    assert (legacy["enabled"], legacy["cronExpression"]) == (False, "0 4 * * *")


async def test_an_upgrade_to_a_managed_release_keeps_them_and_its_package_as_it_is(installation: Installation) -> None:
    await save(WEBHOOK, SCHEDULE_OFF)
    before = triggers()

    package = installation.as_managed_release()
    as_shipped = content(package)
    await start_and_stop()

    assert triggers() == before
    await save({**WEBHOOK, "enabled": False})
    assert ids_and_state() == {"hook": False}
    # A release replaces only a package nobody has changed: this one still takes its updates.
    assert content(package) == as_shipped


async def test_a_package_somebody_changed_keeps_its_triggers_apart_too(installation: Installation) -> None:
    package = installation.as_managed_release()
    await save(WEBHOOK)

    installation.put_definition(installation.user_level, {**DEFINITION, "description": "mine"})

    assert ids_and_state() == {"hook": True}
    await save({**WEBHOOK, "enabled": False})
    assert ids_and_state() == {"hook": False}
    assert "triggers" not in json.loads((package / "workflow.json").read_text())


async def test_the_data_root_may_sit_behind_a_link(installation: Installation, tmp_path: Path) -> None:
    await save(WEBHOOK)
    installation.as_managed_release()
    link = tmp_path / "linked-home"
    link.symlink_to(installation.home)
    installation.monkeypatch.setenv("FLOCKS_ROOT", str(link / ".flocks"))

    assert ids_and_state() == {"hook": True}


async def test_triggers_of_an_earlier_version_are_taken_from_the_file_at_a_start(installation: Installation) -> None:
    definition = installation.shipped / WORKFLOW_ID / "workflow.json"
    definition.write_text(json.dumps({**DEFINITION, "triggers": [WEBHOOK]}), encoding="utf-8")
    runtime = TriggerRuntime()
    await runtime.start_all()

    assert ids_and_state() == {"hook": True}
    installation.put_definition(installation.shipped)
    assert ids_and_state() == {"hook": True}
    await runtime.stop_all()


async def test_triggers_written_into_the_file_count_and_are_taken_at_a_stop(installation: Installation) -> None:
    await save(WEBHOOK)
    runtime = TriggerRuntime()
    await runtime.start_all()
    definition = installation.shipped / WORKFLOW_ID / "workflow.json"
    definition.write_text(json.dumps({**DEFINITION, "triggers": [{**WEBHOOK, "enabled": False}]}), encoding="utf-8")
    assert ids_and_state() == {"hook": False}

    await runtime.stop_all()
    installation.put_definition(installation.shipped)

    assert ids_and_state() == {"hook": False}


async def test_saving_takes_triggers_out_of_a_copys_file(installation: Installation) -> None:
    definition = installation.as_managed_release() / "workflow.json"
    definition.write_text(
        json.dumps({**DEFINITION, "metadata": {"triggers": [SCHEDULE_OFF], "runtime": {"x": 1}}}), encoding="utf-8",
    )
    assert ids_and_state() == {"sched": False}

    await save({**SCHEDULE_OFF, "enabled": True}, WEBHOOK)

    written = json.loads(definition.read_text(encoding="utf-8"))
    assert "triggers" not in written and "triggers" not in written["metadata"]
    assert written["nodes"] == DEFINITION["nodes"] and written["metadata"]["runtime"] == {"x": 1}
    assert ids_and_state() == {"sched": True, "hook": True}
    installation.as_managed_release()
    assert ids_and_state() == {"sched": True, "hook": True}


async def test_a_workflow_of_the_users_in_the_tree_takes_its_triggers_along(installation: Installation) -> None:
    """One made at the project level is in the installation's tree too: moved elsewhere by hand it has its triggers."""
    package = installation.put_definition(installation.shipped, workflow_id="mine")
    data = fs_store.read_workflow_from_fs("mine")
    await workflow_routes._persist_workflow_triggers("mine", data, [TriggerDefinition.model_validate(WEBHOOK)])

    shutil.copytree(package, installation.user_level / "mine-elsewhere")

    assert [t["id"] for t in fs_store.read_workflow_from_fs("mine-elsewhere")["workflowJson"]["triggers"]] == ["hook"]


async def test_removed_triggers_do_not_come_back(installation: Installation) -> None:
    await save(WEBHOOK)
    await save()

    installation.put_definition(installation.shipped)
    await start_and_stop()

    assert triggers() == []


@pytest.mark.parametrize(
    "definition, expected",
    [
        ({"triggers": [{**WEBHOOK, "enabled": False}]}, [("hook", False)]),
        ({"triggers": []}, []),
        ({}, [("hook", True)]),  # an API caller often sends only nodes and edges: that says nothing about them
    ],
)
@pytest.mark.parametrize("managed", [False, True])
async def test_saving_the_whole_definition_saves_its_triggers(
    installation: Installation, definition, expected, managed: bool,
) -> None:
    if managed:
        installation.as_managed_release()
    await save(WEBHOOK)

    await workflow_routes.update_workflow(
        WORKFLOW_ID, workflow_routes.WorkflowUpdateRequest(workflowJson={**DEFINITION, "description": "mine", **definition}),
    )

    assert read()["description"] == "mine"
    for replaced in (False, True):
        if replaced:
            installation.put_definition(installation.user_level if managed else installation.shipped)
        found = triggers()
        assert (None if found is None else [(t["id"], t["enabled"]) for t in found]) == expected


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("kept_before", [False, True])
async def test_saving_a_definition_without_triggers_keeps_those_its_file_declares(
    installation: Installation, managed: bool, kept_before: bool,
) -> None:
    """Switched off in the file, by hand or by an earlier version: not what was kept before, and not nothing."""
    root = installation.user_level if managed else installation.shipped
    if managed:
        installation.as_managed_release()
    if kept_before:
        await save(WEBHOOK)
    (root / WORKFLOW_ID / "workflow.json").write_text(
        json.dumps({**DEFINITION, "triggers": [{**WEBHOOK, "enabled": False}]}), encoding="utf-8",
    )

    await workflow_routes.update_workflow(
        WORKFLOW_ID, workflow_routes.WorkflowUpdateRequest(workflowJson={**DEFINITION, "description": "mine"}),
    )

    assert read()["description"] == "mine"
    assert ids_and_state() == {"hook": False}
    installation.put_definition(root)
    assert ids_and_state() == {"hook": False}


async def test_a_definition_that_is_refused_changes_no_triggers(installation: Installation) -> None:
    await save(WEBHOOK)

    with pytest.raises(ValueError):
        workflow_routes._write_workflow_to_fs(WORKFLOW_ID, {**DEFINITION, "triggers": [], "name": 1}, {"group": "triage"})

    installation.put_definition(installation.shipped)
    assert ids_and_state() == {"hook": True}


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("first", [False, True])
async def test_a_definition_that_cannot_be_written_changes_no_triggers(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, managed: bool, first: bool,
) -> None:
    if managed:
        installation.as_managed_release()
    if not first:
        await save(WEBHOOK)

    def read_only(*_args, **_kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(workflow_routes, "write_definition", read_only)
    with pytest.raises(PermissionError):
        workflow_routes._write_workflow_to_fs(WORKFLOW_ID, {**DEFINITION, "triggers": [SCHEDULE_OFF]}, {"group": "triage"})

    installation.put_definition(installation.user_level if managed else installation.shipped)
    assert triggers() is None if first else ids_and_state() == {"hook": True}


async def test_a_save_while_the_start_goes_through_the_others_stays(
    installation: Installation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server is up while the runtime starts: what a page saves then is not undone by what the start read before."""
    installation.put_definition(installation.shipped, {**DEFINITION, "triggers": []}, workflow_id="a_first_one")
    await save({**SCHEDULE_OFF, "enabled": True})
    runtime = TriggerRuntime()
    sync = runtime._sync_legacy_configs_from_workflow

    async def saved_meanwhile(workflow_id, workflow_json):
        if workflow_id == "a_first_one":
            await save(SCHEDULE_OFF)
            await sync(WORKFLOW_ID, read())
        return await sync(workflow_id, workflow_json)

    monkeypatch.setattr(runtime, "_sync_legacy_configs_from_workflow", saved_meanwhile)
    await runtime.start_all()
    await runtime.stop_all()

    assert (await WorkflowStore.get_config(WORKFLOW_ID, kind="workflow_poller_config"))["enabled"] is False


async def test_a_workflow_deleted_while_the_start_goes_through_the_others_is_not_set_up_again(
    installation: Installation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    installation.put_definition(installation.shipped, {**DEFINITION, "triggers": []}, workflow_id="a_first_one")
    await save({**SCHEDULE_OFF, "enabled": True})
    runtime = TriggerRuntime()
    sync = runtime._sync_legacy_configs_from_workflow

    async def deleted_meanwhile(workflow_id, workflow_json):
        if workflow_id == "a_first_one":
            await workflow_routes.delete_workflow(WORKFLOW_ID)
        return await sync(workflow_id, workflow_json)

    monkeypatch.setattr(runtime, "_sync_legacy_configs_from_workflow", deleted_meanwhile)
    await runtime.start_all()
    await runtime.stop_all()

    assert await WorkflowStore.get_config(WORKFLOW_ID, kind="workflow_poller_config") is None


async def test_a_start_and_a_save_sync_a_workflow_one_after_the_other(
    installation: Installation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await save({**SCHEDULE_OFF, "enabled": True})
    runtime = TriggerRuntime()
    put = WorkflowStore.put_config
    started = asyncio.Event()

    async def slow_at_the_start(workflow_id, value, *, kind):
        if value.get("enabled") and kind == "workflow_poller_config":
            started.set()  # the start has read the trigger on, and is about to say so
            await asyncio.sleep(0.05)
        return await put(workflow_id, value, kind=kind)

    monkeypatch.setattr(WorkflowStore, "put_config", slow_at_the_start)
    from flocks.ingest.kafka.manager import default_manager as kafka
    from flocks.ingest.syslog.manager import default_manager as syslog
    from flocks.workflow.poller_manager import default_manager as poller

    for manager in (kafka, syslog, poller):
        for name in ("restart_workflow", "stop_workflow"):
            monkeypatch.setattr(manager, name, AsyncMock(return_value={"state": "stopped", "error": None}))

    async def turn_off() -> None:
        await started.wait()
        await save(SCHEDULE_OFF)
        await runtime.restart_workflow(WORKFLOW_ID, read())

    await asyncio.gather(runtime.start_all(), turn_off())
    await runtime.stop_all()

    assert (await WorkflowStore.get_config(WORKFLOW_ID, kind="workflow_poller_config"))["enabled"] is False


@pytest.mark.parametrize(
    "trigger, turn_off",
    [
        ({**SCHEDULE_OFF, "enabled": True},
         lambda: workflow_routes.save_workflow_poller_config(WORKFLOW_ID, workflow_routes.WorkflowPollerConfigRequest())),
        ({"id": "in", "type": "syslog", "enabled": True, "source": {"port": 15140}},
         lambda: workflow_routes.save_syslog_config(WORKFLOW_ID, workflow_routes.SyslogConfigRequest(port=15140))),
        ({"id": "in", "type": "kafka", "enabled": True, "source": {"bootstrapServers": "b:9092", "topic": "t"}},
         lambda: workflow_routes.save_kafka_config(
             WORKFLOW_ID, workflow_routes.KafkaConfigRequest(inputBroker="b:9092", inputTopic="t"))),
    ],
    ids=["poller", "syslog", "kafka"],
)
async def test_a_start_does_not_undo_what_a_config_page_saves_meanwhile(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, trigger: dict, turn_off,
) -> None:
    kind = {"schedule": "poller"}.get(trigger["type"], trigger["type"])
    await save(trigger)
    runtime = TriggerRuntime()
    monkeypatch.setattr(workflow_routes, "default_trigger_runtime", runtime)
    put = WorkflowStore.put_config
    started = asyncio.Event()

    async def slow_at_the_start(workflow_id, value, *, kind):
        if value.get("enabled"):
            started.set()  # the start has read the trigger on, and is about to say so
            await asyncio.sleep(0.05)
        return await put(workflow_id, value, kind=kind)

    monkeypatch.setattr(WorkflowStore, "put_config", slow_at_the_start)
    from flocks.ingest.kafka.manager import default_manager as kafka
    from flocks.ingest.syslog.manager import default_manager as syslog
    from flocks.workflow.poller_manager import default_manager as poller

    for manager in (kafka, syslog, poller):
        monkeypatch.setattr(manager, "restart_workflow", AsyncMock(return_value={"state": "stopped", "error": None}))

    async def saved() -> None:
        await started.wait()
        await turn_off()

    await asyncio.gather(runtime.start_all(), saved())
    await runtime.stop_all()

    assert ids_and_state() == {trigger["id"]: False}
    assert (await WorkflowStore.get_config(WORKFLOW_ID, kind=f"workflow_{kind}_config"))["enabled"] is False


async def test_an_override_of_the_user_has_triggers_of_its_own(installation: Installation) -> None:
    await save(WEBHOOK)
    override = installation.put_definition(installation.user_level, {**DEFINITION, "description": "mine"})

    assert triggers() is None
    await save({**WEBHOOK, "id": "mine", "auth": {"type": "api_key", "apiKey": "demo-mine"}})  # secret-guard: allow
    await start_and_stop()

    assert ids_and_state() == {"mine": True}
    assert json.loads((override / "workflow.json").read_text())["triggers"][0]["id"] == "mine"
    # Gone again, the shipped workflow has what was set up on it, nothing of the override's.
    shutil.rmtree(override)
    await start_and_stop()
    assert ids_and_state() == {"hook": True}


async def test_a_workflow_of_the_users_own_keeps_its_triggers_in_its_file(installation: Installation) -> None:
    package = installation.put_definition(installation.user_level, workflow_id="mine")
    data = fs_store.read_workflow_from_fs("mine")

    await workflow_routes._persist_workflow_triggers("mine", data, [TriggerDefinition.model_validate(WEBHOOK)])
    await start_and_stop()

    assert [t["id"] for t in json.loads((package / "workflow.json").read_text())["triggers"]] == ["hook"]
    assert kept_triggers.load("mine") is None


@pytest.mark.parametrize("release", [False, True])
async def test_a_managed_workflow_is_refused(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, release: bool,
) -> None:
    from flocks.content import managed

    if release:
        installation.as_managed_release()
    data = fs_store.read_workflow_from_fs(WORKFLOW_ID)
    monkeypatch.setattr(managed, "managed_ids", lambda kind: {WORKFLOW_ID} if kind == "workflow" else set())

    with pytest.raises((HTTPException, PermissionError)):
        await workflow_routes._persist_workflow_triggers(WORKFLOW_ID, data, [TriggerDefinition.model_validate(WEBHOOK)])

    assert kept_triggers.load(WORKFLOW_ID) is None


@pytest.mark.parametrize("managed", [False, True])
async def test_a_save_that_cannot_be_kept_fails(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, managed: bool,
) -> None:
    if managed:
        installation.as_managed_release()
    await save(WEBHOOK)

    def full(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="disk full"):
        await save({**WEBHOOK, "enabled": False})

    assert ids_and_state() == {"hook": True}
    assert [path.name for path in installation.kept_file.parent.iterdir()] == [installation.kept_file.name]


@pytest.mark.parametrize("damage", ["{", "[]", '{"triggers": [{"type": "no-such-type"}]}', '{"triggers": null}'])
async def test_kept_triggers_nobody_can_read_do_not_stop_the_start(installation: Installation, damage: str) -> None:
    await save(WEBHOOK)
    installation.put_definition(installation.shipped)
    installation.kept_file.write_text(damage, encoding="utf-8")

    await start_and_stop()

    assert triggers() is None
    # The next save has them again.
    await save(SCHEDULE_OFF)
    installation.put_definition(installation.shipped)
    assert ids_and_state() == {"sched": False}


@pytest.mark.parametrize("storage_fails", [False, True])
async def test_deleting_the_workflow_takes_them_along(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, storage_fails: bool,
) -> None:
    await save(WEBHOOK)
    if storage_fails:
        monkeypatch.setattr(WorkflowStore, "delete_stats", AsyncMock(side_effect=OSError("locked")))

    await workflow_routes.delete_workflow(WORKFLOW_ID)
    installation.put_definition(installation.shipped)

    assert triggers() is None


@pytest.mark.parametrize("managed", [False, True])
async def test_a_workflow_whose_triggers_cannot_be_removed_is_not_deleted(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, managed: bool,
) -> None:
    """Deleted with them left behind, they would be back with the next release that ships the workflow."""
    if managed:
        installation.as_managed_release()
    await save(WEBHOOK)

    def busy(*_args, **_kwargs):
        raise PermissionError("in use")

    with monkeypatch.context() as patched:
        patched.setattr(nofollow, "remove", busy)
        with pytest.raises(HTTPException, match="500"):
            await workflow_routes.delete_workflow(WORKFLOW_ID)
        assert ids_and_state() == {"hook": True}
        patched.undo()

        patched.setattr(workflow_routes.shutil, "rmtree", busy)  # nor are they gone when the workflow stays
        with pytest.raises(HTTPException, match="500"):
            await workflow_routes.delete_workflow(WORKFLOW_ID)
    installation.put_definition(installation.user_level if managed else installation.shipped)
    assert ids_and_state() == {"hook": True}


async def test_deleting_a_workflow_of_the_users_own_needs_no_kept_triggers(installation: Installation, tmp_path: Path) -> None:
    installation.put_definition(installation.user_level, workflow_id="mine")
    (tmp_path / "elsewhere").mkdir()
    installation.kept_file.parent.symlink_to(tmp_path / "elsewhere")

    await workflow_routes.delete_workflow("mine")

    assert fs_store.read_workflow_from_fs("mine") is None


@pytest.mark.parametrize("part", ["directory", "file"])
async def test_a_link_to_another_installations_triggers_is_not_followed(
    installation: Installation, tmp_path: Path, part: str,
) -> None:
    await save(WEBHOOK)
    linked = installation.kept_file if part == "file" else installation.kept_file.parent
    elsewhere = tmp_path / "another-installation"
    linked.rename(elsewhere)
    linked.symlink_to(elsewhere)
    before = elsewhere.read_bytes() if part == "file" else content(elsewhere)
    await start_and_stop()  # the file declares them, and they cannot be taken

    with pytest.raises(HTTPException, match="500"):
        await workflow_routes.delete_workflow(WORKFLOW_ID)
    assert ids_and_state() == {"hook": True}

    installation.put_definition(installation.shipped)
    assert triggers() is None
    with pytest.raises(OSError):
        await save(SCHEDULE_OFF)
    assert triggers() is None
    assert (elsewhere.read_bytes() if part == "file" else content(elsewhere)) == before


async def test_what_cannot_be_read_is_not_quoted_in_the_log(
    installation: Installation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await save(WEBHOOK)
    kept = {"triggers": [{**WEBHOOK, "auth": {"type": "api_key", "apiKey": ["demo-in-the-wrong-place"]}}]}  # secret-guard: allow
    installation.kept_file.write_text(json.dumps(kept), encoding="utf-8")
    said: list = []
    monkeypatch.setattr(kept_triggers.log, "error", lambda *args: said.append(str(args)))

    assert kept_triggers.load(WORKFLOW_ID) is None

    assert len(said) == 1 and "apiKey: string_type" in said[0] and "demo-in-the-wrong-place" not in said[0]


def test_the_workflows_in_the_tree_declare_no_triggers() -> None:
    """What the installation ships says nothing about triggers: one that did would stand for the user's (kept.of)."""
    definitions = sorted(fs_store._SYSTEM_WORKFLOW_ROOT.glob("*/workflow.json"))
    assert definitions
    for definition in definitions:
        assert kept_triggers.declared(json.loads(definition.read_text(encoding="utf-8"))) is None, definition


async def test_an_id_that_is_no_name_keeps_nothing(installation: Installation) -> None:
    await save(WEBHOOK)
    shutil.copy(installation.kept_file, installation.kept_file.parent.parent / "outside.json")
    (installation.kept_file.parent / "sub").mkdir()
    shutil.copy(installation.kept_file, installation.kept_file.parent / "sub" / "flow.json")

    assert kept_triggers.load("../outside") is None
    assert kept_triggers.load("sub/flow") is None
    assert kept_triggers.load(WORKFLOW_ID) is not None


PACKAGED = {
    "name": "flow",
    "triggers": [
        {"id": "s", "type": "schedule", "enabled": False, "source": {"cron": "0 1 * * *"}, "inputs": {"new": True}},
        {"id": "t", "type": "webhook", "enabled": False},
    ],
}
S_OFF, T_OFF = PACKAGED["triggers"]


@pytest.mark.parametrize(
    "installed, expected",
    [
        # On, and elsewhere: what is set up here; what it passes on: the package's.
        ([{"id": "s", "type": "schedule", "name": "mine", "enabled": True, "source": {"cron": "0 2 * * *"},
           "inputs": {"old": True}, "filter": {"all": []}}],
         [{"id": "s", "type": "schedule", "name": "mine", "enabled": True, "source": {"cron": "0 2 * * *"},
           "inputs": {"new": True}, "filter": {"all": []}}, T_OFF]),
        # Left out is on.
        ([{"id": "t", "type": "webhook"}], [S_OFF, {**T_OFF, "enabled": True}]),
        # Another type under the id is not the package's trigger any more.
        ([{"id": "t", "type": "kafka", "enabled": True, "source": {"topic": "x"}}],
         [S_OFF, {"id": "t", "type": "kafka", "enabled": True, "source": {"topic": "x"}}]),
        # Added here, with and without an id.
        ([{"type": "webhook", "enabled": True}, {"id": "mine", "type": "syslog", "enabled": False}],
         [S_OFF, T_OFF, {"type": "webhook", "enabled": True}, {"id": "mine", "type": "syslog", "enabled": False}]),
        # One of a type there is one of, in place of the package's: that one.
        ([{"id": "mine", "type": "schedule", "enabled": True, "source": {"cron": "0 5 * * *"}}],
         [T_OFF, {"id": "mine", "type": "schedule", "enabled": True, "source": {"cron": "0 5 * * *"}}]),
        # Webhooks, as many as there are.
        ([{"id": "mine", "type": "webhook", "enabled": True}, {"id": "other", "type": "webhook", "enabled": False}],
         [S_OFF, T_OFF, {"id": "mine", "type": "webhook", "enabled": True}, {"id": "other", "type": "webhook", "enabled": False}]),
        # Where there are two of one, the one that runs.
        ([{"id": "old", "type": "schedule", "enabled": True}, {"id": "s", "type": "schedule", "enabled": True, "source": {"cron": "0 6 * * *"}}],
         [{**S_OFF, "enabled": True, "source": {"cron": "0 6 * * *"}}, T_OFF]),
        ([{"id": "t", "type": "webhook", "enabled": False}, {"id": "t", "type": "webhook", "enabled": True}], [S_OFF, {**T_OFF, "enabled": True}]),
        # An entry the runtime skips.
        ([None, {"id": "s", "type": "schedule", "enabled": True}], [{**S_OFF, "enabled": True}, T_OFF]),
        ([], [S_OFF, T_OFF]),
        ([None], [S_OFF, T_OFF]),
        ([{"type": "webhook", "id": "t", "enabled": False}], [S_OFF, T_OFF]),
    ],
)
@pytest.mark.parametrize("where", ["top", "metadata"])
def test_carry_over(installed, expected, where) -> None:
    definition = {"triggers": installed} if where == "top" else {"metadata": {"triggers": installed}}

    carried = kept_triggers.carry_over(definition, PACKAGED)

    assert carried == {"name": "flow", "triggers": expected}


@pytest.mark.parametrize(
    "installed",
    [
        {"name": "flow"}, {"triggers": None}, {"triggers": {}}, [], None, {"triggers": []},
        # Triggers nobody can use: none of them runs, and the package's are not to go with them.
        {"triggers": ["x"]}, {"triggers": [{"id": "t", "type": "webhook", "enabled": True}, {"type": "no-such-type"}]},
        {"triggers": [{"type": ["webhook"]}]}, {"triggers": [{"id": "in", "type": "syslog", "source": {"port": 99999}}]},
    ],
)
def test_nothing_to_carry_over(installed) -> None:
    assert kept_triggers.carry_over(installed, PACKAGED) == PACKAGED


@pytest.mark.parametrize("packaged", [["x"], [{"type": ["webhook"]}], [None]])
def test_a_package_whose_triggers_are_none_stays_as_it_is(packaged) -> None:
    incoming = {"name": "flow", "triggers": packaged}
    carried = kept_triggers.carry_over({"triggers": [WEBHOOK]}, incoming)
    assert carried == ({"name": "flow", "triggers": [WEBHOOK]} if packaged == [None] else incoming)


def test_carried_over_into_a_package_without_triggers() -> None:
    assert kept_triggers.carry_over({"triggers": [WEBHOOK]}, {"name": "flow"}) == {"name": "flow", "triggers": [WEBHOOK]}
    assert kept_triggers.carry_over({"name": "flow"}, {"name": "flow"}) == {"name": "flow"}
