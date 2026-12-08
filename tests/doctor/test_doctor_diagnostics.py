"""What ``flocks doctor --ai`` reads for the model on its own: the fixed
diagnostics (commands it builds itself, none of which changes anything) and
the digest of the install, upgrade and runtime logs, every line marked with
the version that wrote it."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from datetime import datetime

import pytest

from flocks.doctor import diagnostics, evidence

# ------------------------------------------------------------------ the diagnostics


@pytest.mark.parametrize("unit", ["sshd.service", "-Hflocks", "flocks; rm -rf ~", "../flocks", "flocks.service --help", "",
                                  "postgresql-16.service"])
def test_a_service_that_is_not_this_installations_is_refused(make_ctx, unit) -> None:
    for name in ("service_logs", "service_unit"):
        with pytest.raises(diagnostics.Refused, match="unit 要是"):
            diagnostics.run(name, make_ctx(), {"unit": unit})


def test_the_journal_command_is_built_here() -> None:
    assert diagnostics.journal_argv("flockspro-go.service", True, 9999) == [
        "journalctl", "--user", "-u", "flockspro-go.service", "-n", "500", "--no-pager", "-o", "short-iso"]
    assert diagnostics.journal_argv("flocks-dev.service", False, 0) == [
        "journalctl", "-u", "flocks-dev.service", "-n", "200", "--no-pager", "-o", "short-iso"]


def test_a_unit_is_read_only_once_it_is_known_to_be_this_installations(make_ctx, layout, monkeypatch) -> None:
    calls = []
    definition = {"text": "ExecStart={ path=/usr/bin/other-flocks-thing }\nWorkingDirectory=/srv/other"}

    def run(argv, **_kwargs):
        calls.append(argv)
        return (0, definition["text"]) if "show" in argv else (0, "2026-11-29T10:00:00+0800 host flocks[1]: started")

    monkeypatch.setattr(diagnostics, "_run", run)
    monkeypatch.setattr(diagnostics, "_which", lambda name, _environment: f"/usr/bin/{name}")
    monkeypatch.setattr(diagnostics.sys, "platform", "linux")
    context = make_ctx()

    with pytest.raises(diagnostics.Refused, match="没法确认"):
        diagnostics.run("service_logs", context, {"unit": "other-flocks.service"})
    assert not any("journalctl" in argv[0] for argv in calls)  # nothing of it was read

    definition["text"] = f"ExecStart={{ path={layout.install}/.venv/bin/flocks ; argv[]=flocks serve }}"
    assert "started" in diagnostics.run("service_logs", context, {"unit": "flocks-dev.service"})

    calls.clear()
    diagnostics.run("service_logs", context, {"unit": "flockspro-go.service"}, frozenset({"flockspro-go.service"}))
    assert [argv for argv in calls if "show" in argv] == []  # the core named it


def test_a_port_not_known_to_be_this_installations_gets_no_body(make_ctx) -> None:
    class Other(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:
            body = b"other-app-private-page"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        shown = diagnostics.run("service_probe", make_ctx(), {"port": server.server_address[1]})
    finally:
        server.shutdown()

    assert "HTTP 200" in shown and "other-app-private-page" not in shown and "只看状态码" in shown


def test_python_env_hides_what_an_index_address_carries(make_ctx, monkeypatch) -> None:
    monkeypatch.setenv("UV_INDEX_URL", "https://dl.cloudsmith.io/path-token-123/org/repo/python/simple/")
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://user:pw-456@mirror.example/simple")  # secret-guard: allow (fake)

    shown = diagnostics.run("python_env", make_ctx(), {})

    assert "path-token-123" not in shown and "pw-456" not in shown and "dl.cloudsmith.io" in shown


def test_an_unknown_diagnostic_is_refused(make_ctx) -> None:
    with pytest.raises(diagnostics.Refused, match="能跑的有"):
        diagnostics.run("rm", make_ctx(), {})


def test_processes_are_only_the_ones_of_flocks(make_ctx, monkeypatch) -> None:
    listing = "\n".join([
        f"{os.getpid()} 1 me 00:01 100 python -m flocks doctor --ai",
        "200 1 me 01:00 2000 /opt/flocks/.venv/bin/python -m flocks.server.app",
        "300 1 me 02:00 3000 /Applications/Other.app/Contents/MacOS/Other --token abc",
        "400 1 me 03:00 100 /bin/zsh -c cd /opt/flocks && OPENAI_API_KEY=x ./run.sh",
        "500 1 me 04:00 900 postgres: flocks flocks [local] idle",
    ])
    monkeypatch.setattr(diagnostics, "_run", lambda argv, **_kwargs: (0, listing))
    monkeypatch.setattr(diagnostics.sys, "platform", "linux")

    shown = diagnostics.run("processes", make_ctx(), {})

    assert "flocks.server.app" in shown and "postgres: flocks" in shown
    assert "Other.app" not in shown and "flocks doctor" not in shown and "zsh" not in shown  # a shell is not flocks


def test_the_service_probe_only_asks_for_health(make_ctx, monkeypatch) -> None:
    seen = []

    class Health(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:
            seen.append((self.command, self.path))
            body = b'{"status":"healthy"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    from flocks.doctor.model import ServiceState

    context = make_ctx(service=ServiceState(running=True, summary="在运行", backend_port=server.server_address[1]))
    try:
        shown = diagnostics.run("service_probe", context, {})
    finally:
        server.shutdown()

    assert seen == [("GET", "/api/health")] and "HTTP 200" in shown
    assert "healthy" not in shown  # whatever answers, only its status: the port may not be flocks'
    assert "只看状态码" in shown
    with pytest.raises(diagnostics.Refused):
        diagnostics.run("service_probe", make_ctx(), {"port": 70000})


def test_python_packages_names_are_checked_and_looked_up(make_ctx) -> None:
    with pytest.raises(diagnostics.Refused, match="不像包名"):
        diagnostics.run("python_packages", make_ctx(), {"packages": ["x; import os"]})

    shown = diagnostics.run("python_packages", make_ctx(), {"packages": ["pytest", "no-such-package-here"]})

    assert "pytest==" in shown and "没装：no-such-package-here" in shown


def test_python_env_and_disk_space(make_ctx, monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")

    shown = diagnostics.run("python_env", make_ctx(), {})

    assert sys.executable in shown and "default_verify_paths" in shown and "HTTPS_PROXY=http://proxy.example:8080" in shown
    assert "剩" in diagnostics.run("disk_space", make_ctx(), {})


def test_git_state_changes_nothing(make_ctx, layout) -> None:
    root = layout.install
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "pyproject.toml"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "first"], check=True)
    (root / "pyproject.toml").write_text('[project]\nname = "flocks"\nversion = "changed"\n', encoding="utf-8")
    index = root / ".git" / "index"
    before = (index.read_bytes(), index.stat().st_mtime_ns)

    shown = diagnostics.run("git_state", make_ctx(), {})

    assert (index.read_bytes(), index.stat().st_mtime_ns) == before
    assert "M pyproject.toml" in shown and "first" in shown


def test_npm_is_never_run(make_ctx, layout, monkeypatch) -> None:
    package = layout.tmp_path / "lib" / "node_modules" / "npm"
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": "npm", "version": "10.9.9"}), encoding="utf-8")
    marker = layout.tmp_path / "npm-ran"
    cli = package / "bin" / "npm-cli.js"
    cli.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    cli.chmod(0o755)
    bin_dir = layout.tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "npm").symlink_to(cli)
    monkeypatch.setenv("PATH", str(bin_dir))

    shown = diagnostics.run("tool_versions", make_ctx(), {})

    assert "10.9.9" in shown and not marker.exists()


# ------------------------------------------------------------------ the digest of the logs


def _today(clock: str) -> str:
    return f"{datetime.now().date().isoformat()} {clock}"


def test_every_line_is_marked_with_the_version_that_wrote_it(make_ctx, layout) -> None:
    day = layout.root / "logs" / datetime.now().date().isoformat()
    day.mkdir(parents=True)
    (day / "flocks.log").write_text(
        f"INFO  {_today('10:00:00').replace(' ', 'T')} +1ms service=default version=2026.11.18 flocks.start\n"
        f"INFO  {_today('10:00:05').replace(' ', 'T')} +1ms service=server server.startup\n"
        f"INFO  {_today('12:00:00').replace(' ', 'T')} +1ms service=default version=2026.11.28 flocks.start\n"
        f"INFO  {_today('12:00:05').replace(' ', 'T')} +1ms service=server server.startup\n", encoding="utf-8")
    (day / "errors.log").write_text(
        f"{_today('09:00:00')} ERROR before any start\n"
        f"{_today('11:00:00')} ERROR old version broke\n"
        f"{_today('11:59:00')} WARNING updater restart_handoff begins\n"
        f"{_today('13:00:00')} ERROR new version broke\n  Traceback line without a time\n", encoding="utf-8")

    text = evidence.collect(make_ctx()).text()

    assert f"[v2026.11.18] {_today('11:00:00')} ERROR old version broke" in text
    assert f"[v2026.11.28] {_today('13:00:00')} ERROR new version broke" in text
    assert "[v2026.11.28]   Traceback line without a time" in text
    assert f"[版本不明] {_today('09:00:00')}" in text  # before the first start the logs keep
    assert f"[v2026.11.18] {_today('11:59:00')} WARNING updater restart_handoff" in text
    assert "起 v2026.11.18" in text and "起 v2026.11.28" in text


def test_a_status_after_an_upgrade_does_not_switch_the_version(make_ctx, layout) -> None:
    day = layout.root / "logs" / datetime.now().date().isoformat()
    day.mkdir(parents=True)
    (day / "flocks.log").write_text(
        f"INFO  {_today('10:00:00').replace(' ', 'T')} +1ms service=default version=2026.11.18 flocks.start\n"
        f"INFO  {_today('10:00:05').replace(' ', 'T')} +1ms service=server server.startup\n"
        # upgraded while the service was stopped, then only `flocks status`
        f"INFO  {_today('12:00:00').replace(' ', 'T')} +1ms service=default version=2026.11.28 flocks.start\n",
        encoding="utf-8")
    (day / "errors.log").write_text(f"{_today('12:30:00')} ERROR still the old one\n", encoding="utf-8")

    text = evidence.collect(make_ctx()).text()

    assert f"[v2026.11.18] {_today('12:30:00')} ERROR still the old one" in text
    assert "12:00:00 起 v2026.11.28" in text  # installed then, which is not what runs


def test_logs_out_of_reach_are_skipped_not_fatal(make_ctx, layout, monkeypatch) -> None:
    from pathlib import Path

    real = Path.is_dir

    def is_dir(path):
        if "locked" in str(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setenv("FLOCKS_LOG_DIR", str(layout.tmp_path / "locked" / "logs"))
    service = layout.root / "logs"
    service.mkdir(parents=True)
    (service / "backend.log").write_text("ERROR backend broke\n", encoding="utf-8")

    digest = evidence.collect(make_ctx())

    assert "backend broke" in digest.text() and any("locked" in source for source in digest.skipped)


def test_logs_are_read_where_each_kind_is_written(make_ctx, layout, monkeypatch) -> None:
    structured = layout.tmp_path / "structured"
    monkeypatch.setenv("FLOCKS_LOG_DIR", str(structured))
    day = structured / datetime.now().date().isoformat()
    day.mkdir(parents=True)
    (day / "errors.log").write_text(f"{_today('11:00:00')} ERROR structured one\n", encoding="utf-8")
    service = layout.root / "logs"
    service.mkdir(parents=True)
    (service / "daemon.log").write_text("daemon line\n", encoding="utf-8")

    text = evidence.collect(make_ctx(log_dir=layout.tmp_path / "xdg-state" / "flocks" / "logs")).text()

    assert "structured one" in text and "daemon line" in text


def test_a_value_is_masked_before_a_section_is_cut() -> None:
    digest = evidence.Digest()
    tail = "y" * (evidence.SECTION_LIMIT - len("cut-secret-789\n"))
    digest.add("长日志", "DB_PASSWORD=cut-secret-789\n" + tail)  # secret-guard: allow (fake)

    assert "cut-secret-789" not in digest.text()


def test_the_last_upgrade_record_is_in_the_digest(make_ctx, layout) -> None:
    run = layout.root / "run"
    run.mkdir(parents=True)
    (run / "upgrade-result.json").write_text(json.dumps({
        "phase": "failed", "current_version": "2026.11.18", "version": "v2026.11.28", "failed_stage": "sync",
        "last_error": "uv sync failed", "steps": [{"id": "sync", "status": "failed"}], "stderr": "error: resolution",
    }), encoding="utf-8")

    digest = evidence.collect(make_ctx())

    text = digest.text()
    assert "从 v2026.11.18 升到 v2026.11.28" in text and "失败在：sync" in text and "error: resolution" in text
    assert any("upgrade-result.json" in source for source in digest.sources)


def test_the_cores_journals_go_through_the_unit_check(make_ctx, layout, monkeypatch) -> None:
    asked = []

    def journal(unit, user, lines):
        asked.append((unit, user, lines))
        return 0, f"{_today('08:00:00')}+0800 host flockspro-go[1]: core started"

    monkeypatch.setattr(diagnostics, "journal", journal)
    installer = layout.tmp_path / "install-managed.log"
    installer.write_text("installed 2026.11.28\n", encoding="utf-8")
    facts = {
        "current": {"release": "r2", "version": "2026.11.28"}, "upgrade_in_progress": "另一个升级命令正在进行",
        "logs": [{"name": "核心的日志", "unit": "flockspro-go.service", "lines": 50},
                 {"name": "坏的", "unit": "sshd.service"},
                 {"name": "坏的命令", "command": ["sh", "-c", "touch /tmp/x"]},
                 {"name": "安装程序的日志", "path": str(installer), "lines": 10}],
    }

    text = evidence.collect(make_ctx(), facts).text()

    assert asked == [("flockspro-go.service", False, 50)]
    assert "core started" in text and "installed 2026.11.28" in text and "当前发布 r2" in text
    assert "现在：另一个升级命令正在进行" in text and "坏的" not in text


def test_the_digest_is_bounded(make_ctx, layout) -> None:
    logs = layout.root / "logs"
    logs.mkdir(parents=True)
    for name in ("daemon.log", "backend.log", "webui.log"):
        (logs / name).write_text("x" * 300 + "\n" * 1 + ("line " * 200 + "\n") * 2000, encoding="utf-8")

    text = evidence.collect(make_ctx()).text()

    assert len(text) <= evidence.DIGEST_LIMIT + 200


def test_the_cores_log_text_is_used_as_it_was_read(make_ctx, layout, monkeypatch) -> None:
    monkeypatch.setattr(diagnostics, "journal", lambda *args: pytest.fail("the core read it already"))
    facts = {"logs": [
        {"name": "安装程序的日志", "path": "/var/log/flockspro-install-managed.log",
         "text": "install step 3 failed\nDB_PASSWORD=core-read-secret-1\n"},  # secret-guard: allow (fake)
        {"name": "核心的日志", "unit": "flockspro-go.service", "text": f"{_today('08:00:00')}+0800 h c[1]: started"},
    ]}

    text = evidence.collect(make_ctx(), facts).text()

    assert "install step 3 failed" in text and "started" in text and "core-read-secret-1" not in text


def test_the_upgrade_output_is_masked_before_its_end_is_taken(make_ctx, layout) -> None:
    run = layout.root / "run"
    run.mkdir(parents=True)
    stdout = "DB_PASSWORD=upgrade-secret-2\n" + "y" * 1980  # the end taken starts inside the name; secret-guard: allow (fake)
    (run / "upgrade-result.json").write_text(json.dumps({"phase": "failed", "stdout": stdout}), encoding="utf-8")

    assert "upgrade-secret-2" not in evidence.collect(make_ctx()).text()


def test_the_database_summary_says_when_a_wal_was_not_merged(make_ctx, layout) -> None:
    import sqlite3

    data = layout.root / "data"
    data.mkdir(parents=True)
    connection = sqlite3.connect(data / "flocks.db")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE t (x)")
    connection.execute("INSERT INTO t VALUES (1)")
    connection.commit()  # left open: the WAL is not checkpointed

    try:
        shown = diagnostics.run("database_summary", make_ctx(), {})
    finally:
        connection.close()

    assert "没合并进主文件的 WAL" in shown


def test_a_log_the_installer_declared_private_is_left_out(make_ctx, layout, monkeypatch) -> None:
    monkeypatch.setattr(diagnostics, "journal", lambda *args: pytest.fail("not asked for"))
    private = layout.tmp_path / "pg"
    private.mkdir()
    (private / "postgres.log").write_text("LOG: ready, pg-private-line\n", encoding="utf-8")
    facts = {"private_paths": [str(private)], "logs": [
        {"name": "自带 PostgreSQL 的日志", "path": str(private / "postgres.log"), "text": "LOG: pg-private-line"},
        {"name": "自带 PostgreSQL 的日志（只给路径）", "path": str(private / "postgres.log")},
    ]}

    assert "pg-private-line" not in evidence.collect(make_ctx(), facts).text()
