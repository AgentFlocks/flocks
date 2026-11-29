"""What an approved batch does to the machine: exactly the operations it showed."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from flocks.doctor import environment, fixes
from flocks.doctor.model import COMMAND, STOP, Batch, FixError, Operation, ServiceState


def _deps_batch(argv: list[str], *, stop: bool) -> Batch:
    operations = [Operation(COMMAND, " ".join(argv), argv=tuple(argv))]
    if stop:
        operations.insert(0, Operation(STOP, "flocks 服务（daemon PID 4242）"))
    return Batch(id="deps", title="重装 Python 依赖", summary="", operations=operations,
                 run=fixes.run_dependency_sync, stops_service=stop)


def _fake_uv(tmp_path: Path, exit_code: int) -> tuple[list[str], Path]:
    record = tmp_path / "uv-args.txt"
    script = tmp_path / "uv"
    script.write_text(f'#!/bin/sh\necho "$@" > "{record}"\nexit {exit_code}\n', encoding="utf-8")
    script.chmod(0o755)
    return [str(script), "sync", "--inexact", "--no-python-downloads"], record


@pytest.mark.skipif(sys.platform == "win32", reason="the batch hands over to PowerShell on Windows")
def test_dependency_sync_runs_the_command_it_showed(make_ctx, tmp_path) -> None:
    argv, record = _fake_uv(tmp_path, 0)

    fixes.run_dependency_sync(make_ctx(), _deps_batch(argv, stop=False), lambda _text: None)

    assert record.read_text(encoding="utf-8").split() == argv[1:]


@pytest.mark.skipif(sys.platform == "win32", reason="the batch hands over to PowerShell on Windows")
def test_dependency_sync_failure_is_a_fix_error(make_ctx, tmp_path) -> None:
    argv, _record = _fake_uv(tmp_path, 3)

    with pytest.raises(FixError, match="退出码 3"):
        fixes.run_dependency_sync(make_ctx(), _deps_batch(argv, stop=False), lambda _text: None)


@pytest.mark.skipif(sys.platform == "win32", reason="the batch hands over to PowerShell on Windows")
def test_service_is_stopped_before_the_sync(make_ctx, tmp_path, monkeypatch) -> None:
    argv, record = _fake_uv(tmp_path, 0)
    order = []
    monkeypatch.setattr(environment, "probe_service", lambda context: ServiceState(True, "在运行", daemon_pid=4242))
    monkeypatch.setattr(environment, "request_daemon_stop", lambda context: order.append("stop") or True)
    monkeypatch.setattr(environment, "wait_until_stopped", lambda context, pid, timeout: order.append(("wait", pid)) or True)
    said = []

    fixes.run_dependency_sync(make_ctx(), _deps_batch(argv, stop=True), said.append)

    assert order == ["stop", ("wait", 4242)]
    assert record.exists()
    assert any("flocks start" in line for line in said)


@pytest.mark.skipif(sys.platform == "win32", reason="the batch hands over to PowerShell on Windows")
def test_a_service_that_does_not_stop_keeps_the_environment_untouched(make_ctx, tmp_path, monkeypatch) -> None:
    argv, record = _fake_uv(tmp_path, 0)
    monkeypatch.setattr(environment, "probe_service", lambda context: ServiceState(True, "在运行", daemon_pid=4242))
    monkeypatch.setattr(environment, "request_daemon_stop", lambda context: True)
    monkeypatch.setattr(environment, "wait_until_stopped", lambda context, pid, timeout: False)

    with pytest.raises(FixError, match="没有停下来"):
        fixes.run_dependency_sync(make_ctx(), _deps_batch(argv, stop=True), lambda _text: None)
    assert not record.exists()


class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or sys.platform == "win32", reason="unix control socket")
def test_daemon_stop_request_over_the_control_socket(make_ctx) -> None:
    # A short directory: unix socket paths are limited to about 100 bytes.
    run_dir = Path(tempfile.mkdtemp(prefix="fd-", dir="/tmp"))
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def _send(self, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def address_string(self) -> str:
            return "unix"

        def do_GET(self) -> None:
            requests.append(("GET", self.path))
            self._send({"daemon": {"pid": os.getpid(), "state": "running"}, "backend": {"state": "running"}})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            requests.append(("POST", self.path, self.rfile.read(length)))
            self._send({"status": "stopping"})

    server = _UnixHTTPServer(str(run_dir / environment.CONTROL_SOCKET_NAME), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        context = make_ctx(run_dir=run_dir)
        assert environment.probe_service(context).daemon_pid == os.getpid()
        assert environment.request_daemon_stop(context) is True
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(run_dir, ignore_errors=True)
    assert ("POST", "/stop", b"{}") in requests


def test_daemon_over_tcp_is_known_by_its_own_log_whatever_flocks_log_dir_says(make_ctx, layout, monkeypatch) -> None:
    """Windows: the daemon names <FLOCKS_ROOT>/logs/daemon.log, FLOCKS_LOG_DIR only moves the app's log."""
    expected = str(layout.root / "logs" / environment.DAEMON_LOG_NAME)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:
            body = json.dumps({"daemon": {"pid": 1, "log_path": expected}, "backend": {"state": "running"}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(environment, "_uses_tcp_control", lambda: True)
        monkeypatch.setenv("FLOCKS_CONTROL_PORT", str(server.server_address[1]))
        context = make_ctx(log_dir=layout.tmp_path / "elsewhere" / "logs")
        assert environment.read_daemon_status(context) is not None
    finally:
        server.shutdown()
        server.server_close()
