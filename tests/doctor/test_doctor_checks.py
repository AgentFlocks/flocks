"""The checks of ``flocks doctor``: what each one finds and which batch it proposes.

Every check runs against a layout of its own (``conftest.layout``); none of
them may change what it looks at.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from flocks.doctor import checks, environment, fixes
from flocks.doctor.model import CHMOD, COMMAND, DELETE, FAIL, MOVE, OK, SKIP, STOP, WARN, WRITE, ServiceState

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="symlinks and modes as on Linux and macOS")

OLD = time.time() - 3 * 60 * 60


def _age(path: Path, when: float = OLD) -> Path:
    os.utime(path, (when, when))
    return path


def _snapshot(directory: Path) -> dict[str, tuple[int, int, float]]:
    """What is under *directory*, to show a check left it as it was."""
    seen = {}
    for path in sorted(directory.rglob("*")):
        info = path.lstat()
        seen[str(path)] = (info.st_mode, info.st_size, info.st_mtime)
    return seen


# ------------------------------------------------------------------ runtime


def test_runtime_import_failure_proposes_dependency_sync(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    context = make_ctx()

    finding = checks.check_runtime(context, {"python": "3.12.1", "import_error": "ModuleNotFoundError: No module named 'pydantic_settings'"})

    assert finding.status == FAIL
    assert "pydantic_settings" in finding.summary
    batch = finding.batch
    assert batch is not None and batch.id == "deps"
    assert [operation.kind for operation in batch.operations] == [COMMAND]
    assert batch.operations[0].argv[:4] == ("/opt/uv/bin/uv", "sync", "--inexact", "--no-python-downloads")
    assert batch.needs_service_stopped and batch.needs_network
    assert batch.blocked == ""


def test_runtime_dependency_batch_stops_a_running_service_first(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    context = make_ctx(service=ServiceState(running=True, summary="在运行", daemon_pid=11))

    batch = checks.check_runtime(context, {"import_error": "ImportError: x"}).batch

    # flocks stop cannot start while the dependencies are broken: the batch stops the daemon itself.
    assert [operation.kind for operation in batch.operations] == [STOP, COMMAND]
    assert "PID 11" in batch.operations[0].target
    assert batch.stops_service and batch.blocked == ""


def test_runtime_dependency_batch_waits_when_no_daemon_answers(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    state = ServiceState(running=True, summary="daemon 没有应答，但上次启动记录的进程还在（PID 77）")
    context = make_ctx(service=state)

    batch = checks.check_runtime(context, {"import_error": "ImportError: x"}).batch

    assert [operation.kind for operation in batch.operations] == [COMMAND]
    assert "PID 77" in batch.blocked and "flocks stop" in batch.blocked


def test_runtime_reports_packages_uv_would_change(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    seen = []

    class _Completed:
        returncode = 1
        stdout = ""
        stderr = (
            "Would use project environment at: .venv\nWould install 1 package\n"
            " + pydantic-settings==2.13.1\nThe environment is outdated; run `uv sync` to update the environment\n"
        )

    def _run(command, **kwargs):
        seen.append(command)
        return _Completed()

    monkeypatch.setattr(checks.subprocess, "run", _run)
    finding = checks.check_runtime(make_ctx(), {"python": "3.12.1", "import_error": None, "dist": "2026.11.18"})

    assert finding.status == WARN
    assert "uv.lock" in finding.summary
    assert any("pydantic-settings==2.13.1" in line for line in finding.details)
    # Read-only: no resolution, no download, no lock written, the dev group left out.
    for flag in ("--check", "--frozen", "--offline", "--no-dev"):
        assert flag in seen[0]
    assert finding.batch is not None and finding.batch.id == "deps"


def test_runtime_in_sync_is_ok(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_dependencies_out_of_sync", lambda context: None)

    finding = checks.check_runtime(make_ctx(), {"python": "3.12.1", "import_error": None, "dist": "v2026.11.18"})

    assert finding.status == OK
    assert finding.batch is None


def test_runtime_version_mismatch_is_a_warning(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_dependencies_out_of_sync", lambda context: None)
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")

    finding = checks.check_runtime(make_ctx(), {"python": "3.12.1", "import_error": None, "dist": "2026.11.9"})

    assert finding.status == WARN
    assert "v2026.11.18" in finding.details[0] and "v2026.11.9" in finding.details[0]


@pytest.mark.parametrize(
    ("mode", "words"),
    [("offline", "flocks-offline.run"), ("docker", "镜像")],
)
def test_runtime_offers_no_sync_where_the_package_owns_dependencies(layout, make_ctx, monkeypatch, mode, words) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")

    finding = checks.check_runtime(make_ctx(deploy_mode=mode), {"import_error": "ImportError: x"})

    assert finding.status == FAIL
    assert finding.batch is None
    assert words in finding.hint


def test_runtime_without_uv_points_at_the_installer(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: None)

    finding = checks.check_runtime(make_ctx(), {"failed": "解释器启动不了"})

    assert finding.status == FAIL
    assert finding.batch is None
    assert "install" in finding.hint


# ------------------------------------------------------------------ program and command


def test_program_missing_files_fail(layout, make_ctx) -> None:
    (layout.install / "flocks" / "server" / "app.py").unlink()

    finding = checks.check_program(make_ctx())

    assert finding.status == FAIL
    assert "flocks/server/app.py" in finding.summary


@posix_only
def test_command_link_missing_is_written(layout, make_ctx) -> None:
    target = layout.install / ".venv" / "bin" / "flocks"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    context = make_ctx()

    finding = checks.check_command(context)

    assert finding.status == WARN
    assert [(operation.kind, operation.destination) for operation in finding.batch.operations] == [(WRITE, str(target))]
    fixes.run_command_link(context, finding.batch, lambda _text: None)
    link = layout.home / ".local" / "bin" / "flocks"
    assert link.is_symlink() and Path(os.readlink(link)) == target


@posix_only
def test_command_broken_link_is_replaced(layout, make_ctx) -> None:
    target = layout.install / ".venv" / "bin" / "flocks"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    link = layout.home / ".local" / "bin" / "flocks"
    link.parent.mkdir(parents=True)
    link.symlink_to(layout.tmp_path / "moved-away" / "flocks")
    context = make_ctx()

    finding = checks.check_command(context)

    assert [operation.kind for operation in finding.batch.operations] == [DELETE, WRITE]
    fixes.run_command_link(context, finding.batch, lambda _text: None)
    assert Path(os.readlink(link)) == target


@posix_only
def test_command_link_of_another_install_is_left_alone(layout, make_ctx) -> None:
    target = layout.install / ".venv" / "bin" / "flocks"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    other = layout.tmp_path / "other" / "flocks"
    other.parent.mkdir()
    other.write_text("#!/bin/sh\n", encoding="utf-8")
    link = layout.home / ".local" / "bin" / "flocks"
    link.parent.mkdir(parents=True)
    link.symlink_to(other)

    finding = checks.check_command(make_ctx())

    assert finding.status == OK
    assert finding.batch is None


@posix_only
def test_command_fix_refuses_what_appeared_since_the_plan(layout, make_ctx) -> None:
    target = layout.install / ".venv" / "bin" / "flocks"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    context = make_ctx()
    finding = checks.check_command(context)
    link = layout.home / ".local" / "bin" / "flocks"
    link.parent.mkdir(parents=True)
    link.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")

    with pytest.raises(fixes.FixError):
        fixes.run_command_link(context, finding.batch, lambda _text: None)
    assert "echo mine" in link.read_text(encoding="utf-8")


# ------------------------------------------------------------------ upgrades


def _upgrade_record(layout, **payload) -> None:
    run = layout.root / "run"
    run.mkdir(parents=True, exist_ok=True)
    (run / "upgrade-result.json").write_text(json.dumps(payload), encoding="utf-8")


def _iso(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def test_last_upgrade_done_is_ok(layout, make_ctx) -> None:
    _upgrade_record(layout, phase="done", version="v2026.11.18", updated_at=_iso(5))

    finding = checks.check_last_upgrade(make_ctx())

    assert finding.status == OK
    assert "v2026.11.18" in finding.summary


def test_last_upgrade_cut_off_is_a_failure(layout, make_ctx, monkeypatch) -> None:
    monkeypatch.setattr(environment, "handoff_processes", lambda: [])
    _upgrade_record(layout, phase="running", version="v2026.11.18", step="dependencies", updated_at=_iso(90))
    context = make_ctx()
    context.upgrade_in_progress = environment.upgrade_in_progress(context)

    finding = checks.check_last_upgrade(context)

    assert context.upgrade_in_progress == ""
    assert finding.status == FAIL
    assert "dependencies" in finding.summary


def test_upgrade_under_way_blocks_every_batch(layout, make_ctx, monkeypatch) -> None:
    monkeypatch.setattr(environment, "handoff_processes", lambda: None)  # cannot tell: the record decides
    _upgrade_record(layout, phase="running", version="v2026.11.18", step="dependencies", updated_at=_iso(2))
    context = make_ctx()
    context.upgrade_in_progress = environment.upgrade_in_progress(context)
    leftover = layout.temp / "flocks-update-abc"
    leftover.mkdir()
    _age(leftover)

    assert "升级正在进行" in context.upgrade_in_progress
    assert checks.check_last_upgrade(context).status == WARN
    batch = checks.check_leftovers(context).batch
    assert batch is not None and "升级正在进行" in batch.blocked


def test_failed_upgrade_that_was_not_restored_names_the_backup(layout, make_ctx) -> None:
    _upgrade_record(
        layout, phase="failed", version="v2026.11.18", updated_at=_iso(30), failed_stage="sync_dependencies",
        last_error="uv sync failed", backup_path=str(layout.root / "version" / "flocks-2026.11.9.tar.gz"),
        restore_error="tar: short read",
    )

    finding = checks.check_last_upgrade(make_ctx())

    assert finding.status == FAIL
    text = "\n".join(finding.details)
    assert "uv sync failed" in text and "flocks-2026.11.9.tar.gz" in text and "short read" in text


def test_failed_upgrade_that_was_restored_is_a_warning(layout, make_ctx) -> None:
    _upgrade_record(layout, phase="failed", version="v2026.11.18", updated_at=_iso(30), recovery="restored", last_error="x")

    finding = checks.check_last_upgrade(make_ctx())

    assert finding.status == WARN
    assert "自动恢复" in finding.summary


# ------------------------------------------------------------------ leftovers


@posix_only
def test_leftovers_lists_only_old_upgrade_leftovers(layout, make_ctx) -> None:
    old_update = layout.temp / "flocks-update-old"
    old_update.mkdir()
    (old_update / "flocks.tar.gz").write_bytes(b"x" * 2048)
    _age(old_update)
    young_update = layout.temp / "flocks-update-young"
    young_update.mkdir()
    unrelated = layout.temp / "something-else"
    unrelated.mkdir()
    _age(unrelated)
    version = layout.root / "version"
    version.mkdir(parents=True)
    partial = _age_file(version / "flocks-2026.11.9.tar.gz.partial")
    kept_backup = _age_file(version / "flocks-2026.11.9.tar.gz")
    replaced_dir = layout.install / "flocks" / "server.flocks_old_123"
    (replaced_dir / "inner.flocks_old_9").mkdir(parents=True)
    replaced_file = _age_file(layout.install / "flocks" / "cli" / "main.py.flocks_old_77")
    before = _snapshot(layout.tmp_path)

    finding = checks.check_leftovers(make_ctx())

    assert _snapshot(layout.tmp_path) == before  # a check changes nothing
    assert finding.status == WARN
    targets = {operation.target: operation.kind for operation in finding.batch.operations}
    assert targets == {
        str(old_update): DELETE,
        str(partial): DELETE,
        str(replaced_dir): DELETE,  # what is inside goes with it, no line of its own
        str(replaced_file): DELETE,
    }
    assert str(kept_backup) not in targets and str(young_update) not in targets
    assert "删了找不回来" in finding.batch.summary
    assert not finding.batch.reversible


def _age_file(path: Path) -> Path:
    path.write_bytes(b"x")
    return _age(path)


@posix_only
def test_node_modules_set_aside_goes_back_when_it_is_the_only_copy(layout, make_ctx) -> None:
    webui = layout.install / "webui"
    aside = webui / "node_modules.before-npm-ci"
    (aside / "vite").mkdir(parents=True)
    context = make_ctx()

    finding = checks.check_leftovers(context)

    assert [(operation.kind, operation.destination) for operation in finding.batch.operations] == [
        (MOVE, str(webui / "node_modules"))
    ]
    fixes.run_leftovers(context, finding.batch, lambda _text: None)
    assert (webui / "node_modules" / "vite").is_dir() and not aside.exists()


@posix_only
def test_leftover_repair_rechecks_each_target(layout, make_ctx) -> None:
    gone = layout.temp / "flocks-update-gone"
    gone.mkdir()
    _age(gone)
    touched = layout.temp / "flocks-backup-touched"
    touched.mkdir()
    _age(touched)
    removed = layout.temp / "flocks-restore-removed"
    (removed / "deep").mkdir(parents=True)
    _age(removed)
    context = make_ctx()
    batch = checks.check_leftovers(context).batch
    assert len(batch.operations) == 3
    gone.rmdir()
    os.utime(touched, None)  # in use again since the plan was shown
    said = []

    fixes.run_leftovers(context, batch, said.append)

    assert touched.is_dir()
    assert not removed.exists()
    assert sum("跳过" in line for line in said) == 2


def test_no_leftovers_is_ok(layout, make_ctx) -> None:
    assert checks.check_leftovers(make_ctx()).status == OK


# ------------------------------------------------------------------ data


@posix_only
def test_read_only_files_the_runtime_writes_get_a_permission_batch(layout, make_ctx) -> None:
    config = layout.root / "config"
    config.mkdir(parents=True)
    flocks_json = config / "flocks.json"
    flocks_json.write_text("{}", encoding="utf-8")
    flocks_json.chmod(0o444)
    readonly_note = config / "notes.txt"  # not a file the runtime rewrites
    readonly_note.write_text("x", encoding="utf-8")
    readonly_note.chmod(0o444)
    context = make_ctx()

    finding = checks.check_data_directories(context)

    assert finding.status == FAIL
    assert [(operation.kind, operation.target) for operation in finding.batch.operations] == [(CHMOD, str(flocks_json))]
    assert finding.batch.reversible
    fixes.run_permissions(context, finding.batch, lambda _text: None)
    assert stat.S_IMODE(flocks_json.stat().st_mode) & 0o600 == 0o600
    assert stat.S_IMODE(readonly_note.stat().st_mode) == 0o444
    assert flocks_json.read_text(encoding="utf-8") == "{}"


def test_writable_data_directory_is_ok(layout, make_ctx) -> None:
    (layout.root / "config").mkdir(parents=True)
    assert checks.check_data_directories(make_ctx()).status == OK


def test_configuration_error_from_the_runtime_parser_fails(layout, make_ctx) -> None:
    config = layout.root / "config"
    config.mkdir(parents=True)
    path = config / "flocks.json"
    path.write_text("{ broken", encoding="utf-8")
    probe = {"import_error": None, "config": {str(path): "ValueError: Expecting property name"}}

    finding = checks.check_configuration(make_ctx(), probe)

    assert finding.status == FAIL
    assert "flocks.json" in finding.summary


def test_unreadable_secret_file_never_shows_its_content(layout, make_ctx) -> None:
    config = layout.root / "config"
    config.mkdir(parents=True)
    (config / ".secret.json").write_text('{"api_key": "sk-test-not-json', encoding="utf-8")

    finding = checks.check_configuration(make_ctx(), {"import_error": None, "config": {}})

    assert finding.status == FAIL
    assert "sk-test" not in finding.summary + "".join(finding.details)


def test_configuration_needs_the_runtime_to_parse(layout, make_ctx) -> None:
    config = layout.root / "config"
    config.mkdir(parents=True)
    (config / "flocks.json").write_text("{}", encoding="utf-8")

    finding = checks.check_configuration(make_ctx(), {"import_error": "ImportError: x"})

    assert finding.status == SKIP


def test_database_that_is_not_sqlite_fails(layout, make_ctx) -> None:
    data = layout.root / "data"
    data.mkdir(parents=True)
    (data / "flocks.db").write_bytes(b"this is not a database at all")

    finding = checks.check_database(make_ctx())

    assert finding.status == FAIL
    assert "不是 SQLite" in finding.summary


def test_healthy_database_passes_quick_check_read_only(layout, make_ctx) -> None:
    data = layout.root / "data"
    data.mkdir(parents=True)
    path = data / "flocks.db"
    with sqlite3.connect(path) as connection:
        connection.execute("create table t (x)")
        connection.execute("insert into t values (1)")
    before = _snapshot(data)

    finding = checks.check_database(make_ctx())

    assert finding.status == OK
    assert "完整性检查通过" in finding.summary
    assert _snapshot(data) == before


def test_database_integrity_is_not_checked_while_the_service_runs(layout, make_ctx) -> None:
    data = layout.root / "data"
    data.mkdir(parents=True)
    with sqlite3.connect(data / "flocks.db") as connection:
        connection.execute("create table t (x)")

    finding = checks.check_database(make_ctx(service=ServiceState(running=True, summary="在运行", daemon_pid=1)))

    assert finding.status == OK
    assert "没有做完整性检查" in finding.summary


# ------------------------------------------------------------------ service


def test_service_not_running_without_any_record(layout, make_ctx) -> None:
    context = make_ctx(service=None)

    state = environment.probe_service(context)

    assert state.running is False


def test_service_record_of_a_live_process_counts_as_running(layout, make_ctx) -> None:
    run = layout.root / "run"
    run.mkdir(parents=True)
    (run / "backend.pid").write_text(str(os.getpid()), encoding="utf-8")

    state = environment.probe_service(make_ctx(service=None))

    assert state.running is True
    assert str(os.getpid()) in state.summary


def test_upgrade_record_left_by_a_cut_off_upgrade_does_not_block(layout, make_ctx, monkeypatch) -> None:
    monkeypatch.setattr(environment, "handoff_processes", lambda: [])
    _upgrade_record(layout, phase="running", version="v2026.11.18", updated_at=_iso(45))

    assert environment.upgrade_in_progress(make_ctx()) == ""


def test_run_checks_survives_a_check_that_breaks(layout, make_ctx, monkeypatch) -> None:
    monkeypatch.setattr(checks, "_run_probe", lambda context: {"python": "3.12", "import_error": None, "config": {}})
    monkeypatch.setattr(checks, "check_port", lambda context: 1 / 0)
    monkeypatch.setattr(checks, "_dependencies_out_of_sync", lambda context: None)

    findings = checks.run_checks(make_ctx())

    assert len(findings) == 12
    assert any(finding.status == SKIP and "ZeroDivisionError" in finding.summary for finding in findings)


# ------------------------------------------------------------------ review round 1 (Codex 20261128-004503-9cc2)


def test_index_credentials_never_reach_the_plan(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    monkeypatch.setenv("FLOCKS_UV_DEFAULT_INDEX", "https://mirror-user:s3cret-token@mirror.example/simple")  # secret-guard: allow (fake)

    batch = checks.check_runtime(make_ctx(), {"import_error": "ImportError: x"}).batch

    shown = " ".join(operation.target + operation.detail for operation in batch.operations)
    assert "s3cret-token" not in shown and "mirror-user" not in shown and "https://mirror.example/" in shown
    # uv still gets the index as it was given.
    assert "https://mirror-user:s3cret-token@mirror.example/simple" in batch.operations[-1].argv  # secret-guard: allow (fake)


@posix_only
def test_node_modules_set_aside_beside_a_new_one_is_only_reported(layout, make_ctx) -> None:
    webui = layout.install / "webui"
    (webui / "node_modules.before-npm-ci" / "vite").mkdir(parents=True)
    (webui / "node_modules" / "half").mkdir(parents=True)  # npm ci started, the upgrade stopped

    finding = checks.check_leftovers(make_ctx())

    targets = [operation.target for operation in (finding.batch.operations if finding.batch else [])]
    assert str(webui / "node_modules.before-npm-ci") not in targets
    assert finding.status == WARN
    assert any("node_modules.before-npm-ci" in line for line in [finding.summary, *finding.details, finding.hint])


@posix_only
def test_webui_self_check_directories_are_not_upgrade_leftovers(layout, make_ctx) -> None:
    check_dir = layout.temp / "flocks-webui-check-abc"
    check_dir.mkdir()
    _age(check_dir)

    assert checks.check_leftovers(make_ctx()).status == OK


def test_database_check_leaves_no_side_files(layout, make_ctx) -> None:
    data = layout.root / "data"
    data.mkdir(parents=True)
    connection = sqlite3.connect(data / "flocks.db")
    connection.execute("pragma journal_mode=wal")
    connection.execute("create table t (x)")
    connection.commit()
    connection.close()
    assert sorted(path.name for path in data.iterdir()) == ["flocks.db"]

    finding = checks.check_database(make_ctx())

    assert finding.status == OK
    assert sorted(path.name for path in data.iterdir()) == ["flocks.db"]


def test_dependency_check_keeps_out_of_the_uv_cache(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    seen = []

    class _Completed:
        returncode = 0
        stdout = ""
        stderr = "Would make no changes\n"

    monkeypatch.setattr(checks.subprocess, "run", lambda command, **kwargs: seen.append(command) or _Completed())
    checks.check_runtime(make_ctx(), {"python": "3.12", "import_error": None, "dist": "2026.11.18"})

    assert "--no-cache" in seen[0]


def test_leftovers_need_no_writable_temp_directory(layout, make_ctx, monkeypatch) -> None:
    monkeypatch.setattr(checks.tempfile, "tempdir", None)
    monkeypatch.setenv("TMPDIR", str(layout.temp))

    def _no_probe(*args, **kwargs):
        raise AssertionError("tempfile.gettempdir() writes a probe file")

    monkeypatch.setattr(checks.tempfile, "gettempdir", _no_probe)
    leftover = layout.temp / "flocks-update-old"
    leftover.mkdir()
    _age(leftover)

    finding = checks.check_leftovers(make_ctx())

    assert str(leftover) in [operation.target for operation in finding.batch.operations]


@posix_only
def test_a_runtime_root_out_of_reach_is_reported_not_crashed_on(layout, make_ctx, monkeypatch) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reaches every directory")
    layout.root.mkdir(parents=True)
    (layout.root / "run").mkdir()
    layout.root.chmod(0)
    try:
        context = make_ctx(service=None)
        context.service = environment.probe_service(context)
        context.upgrade_in_progress = environment.upgrade_in_progress(context)
        monkeypatch.setattr(checks, "_run_probe", lambda ctx: {"python": "3.12", "import_error": "ImportError: x", "config": {}})
        monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
        (layout.install / ".venv" / "bin").mkdir(parents=True)
        (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")

        findings = checks.run_checks(context)
    finally:
        layout.root.chmod(0o755)

    assert context.service.running is None
    assert len(findings) == 12
    data = next(finding for finding in findings if finding.check == "data")
    assert data.status == FAIL and str(layout.root) in data.summary + "".join(data.details)
    deps = next(finding for finding in findings if finding.check == "runtime").batch
    assert deps is not None and deps.blocked


def test_an_upgrade_whose_helper_is_gone_counts_as_cut_off(layout, make_ctx, monkeypatch) -> None:
    _upgrade_record(layout, phase="running", version="v2026.11.18", step="dependencies", updated_at=_iso(2))

    monkeypatch.setattr(environment, "handoff_processes", lambda: [])  # the list was read: no helper runs
    assert environment.upgrade_in_progress(make_ctx()) == ""

    monkeypatch.setattr(environment, "handoff_processes", lambda: None)  # the list could not be read
    assert "升级正在进行" in environment.upgrade_in_progress(make_ctx())


# ------------------------------------------------------------------ review round 2


def test_an_index_token_in_the_url_path_never_reaches_the_plan(layout, make_ctx, monkeypatch) -> None:
    (layout.install / ".venv" / "bin").mkdir(parents=True)
    (layout.install / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(checks, "_find_uv", lambda: "/opt/uv/bin/uv")
    index = "https://dl.cloudsmith.io/AbCdToken123/acme/private/python/simple/"
    monkeypatch.setenv("FLOCKS_UV_DEFAULT_INDEX", index)

    batch = checks.check_runtime(make_ctx(), {"import_error": "ImportError: x"}).batch

    shown = " ".join(operation.target + operation.detail for operation in batch.operations)
    assert "AbCdToken123" not in shown and "dl.cloudsmith.io" in shown
    assert index in batch.operations[-1].argv


@posix_only
def test_only_the_temp_directory_the_updater_uses_is_cleaned(layout, make_ctx, monkeypatch, tmp_path) -> None:
    used, other = tmp_path / "used-tmp", tmp_path / "other-tmp"
    used.mkdir()
    other.mkdir()
    monkeypatch.setattr(checks.tempfile, "tempdir", None)
    monkeypatch.setenv("TMPDIR", str(used))
    monkeypatch.setenv("TEMP", str(other))
    ours = used / "flocks-update-old"
    ours.mkdir()
    _age(ours)
    kept_by_someone = other / "flocks-backup-ops"  # an operator's own copy elsewhere
    kept_by_someone.mkdir()
    _age(kept_by_someone)

    targets = [operation.target for operation in checks.check_leftovers(make_ctx()).batch.operations]

    assert str(ours) in targets and str(kept_by_someone) not in targets


@posix_only
def test_a_runtime_root_under_a_directory_out_of_reach_is_not_called_writable(layout, make_ctx, tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reaches every directory")
    parent = tmp_path / "closed"
    parent.mkdir()
    root = parent / "flocks"
    parent.chmod(0)
    try:
        finding = checks.check_data_directories(make_ctx(flocks_root=root, config_dir=root / "config",
                                                         data_dir=root / "data", log_dir=root / "logs", run_dir=root / "run"))
    finally:
        parent.chmod(0o755)

    assert finding.status == FAIL
    assert str(root) in finding.summary


@posix_only
def test_a_configuration_directory_that_cannot_be_entered_is_not_called_empty(layout, make_ctx, tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reaches every directory")
    config = tmp_path / "config-closed"
    config.mkdir()
    (config / "flocks.json").write_text("{}", encoding="utf-8")
    config.chmod(0o311)  # can be looked at, not listed or read
    try:
        finding = checks.check_configuration(make_ctx(config_dir=config), {"import_error": None, "config": {}})
    finally:
        config.chmod(0o755)

    assert finding.status == FAIL
    assert str(config) in finding.summary
