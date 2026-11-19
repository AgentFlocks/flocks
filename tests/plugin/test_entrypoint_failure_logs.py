"""A plugin's failure log says what failed underneath, not only that the plugin did.

The Pro ingress plugin turns whatever stops it into
``CriticalPluginEntrypointFailure("critical plugin entrypoint failure")``; with
only that message in the log, the WinError 5 on ``flocks.json`` behind it on
2026.11.18.3 took a support session to find.
"""

from __future__ import annotations

import errno
import io
import os

import pytest
from pydantic import BaseModel, ValidationError

from flocks.plugin.loader import CriticalPluginEntrypointFailure, PluginLoader, failure_log_fields


class _Recorder:
    """Stands in for the loader's logger and keeps every line."""

    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        if level not in {"debug", "info", "warn", "warning", "error"}:
            raise AttributeError(level)
        return lambda message=None, extra=None: self.lines.append((level, message, dict(extra or {})))

    def fields(self, event):
        [found] = [extra for _, message, extra in self.lines if message == event]
        return found


def _replace_config():
    """``os.replace`` onto a read-only flocks.json, as Windows reports it."""
    raise PermissionError(13, "Access is denied", r"C:\flocks\config\.flocks_k3j.tmp", None, r"C:\flocks\config\flocks.json")


def _ingress():
    try:
        _replace_config()
    except Exception as exc:
        raise CriticalPluginEntrypointFailure("critical plugin entrypoint failure") from exc


def _entry_points(group_of_ingress, target):
    class _EntryPoint:
        name = "flockspro_ingress"

        @staticmethod
        def load():
            return target()

    class _EntryPoints:
        @staticmethod
        def select(*, group):
            return [_EntryPoint()] if group == group_of_ingress else []

    return lambda: _EntryPoints()


@pytest.fixture
def recorder(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr("flocks.plugin.loader.log", recorder)
    monkeypatch.setattr(PluginLoader, "_last_load_errors", [])
    return recorder


def test_a_failing_critical_entrypoint_logs_the_error_underneath(monkeypatch, recorder):
    monkeypatch.setattr(
        "flocks.plugin.loader.importlib.metadata.entry_points",
        _entry_points("flocks.plugins.critical", lambda: _ingress),
    )

    result = PluginLoader._load_entry_points()

    assert result.critical_entrypoint_failures == ["flockspro_ingress"]
    fields = recorder.fields("plugin.entrypoint.critical_invoke_failed")
    assert fields["name"] == "flockspro_ingress"
    assert fields["error"] == "critical plugin entrypoint failure"
    assert fields["error_type"] == "CriticalPluginEntrypointFailure"
    assert fields["cause"] == (
        f"PermissionError: [Errno 13] {os.strerror(errno.EACCES)}: "
        r"'C:\\flocks\\config\\.flocks_k3j.tmp' -> 'C:\\flocks\\config\\flocks.json'"
    )
    assert fields["raised_at"].endswith(" in _replace_config")


def test_an_entrypoint_that_fails_to_load_logs_the_error_underneath(monkeypatch, recorder):
    def broken_import():
        try:
            raise ModuleNotFoundError("No module named 'flockspro.policy'", name="flockspro.policy")
        except ImportError as exc:
            raise CriticalPluginEntrypointFailure("critical plugin entrypoint failure") from exc

    monkeypatch.setattr(
        "flocks.plugin.loader.importlib.metadata.entry_points",
        _entry_points("flocks.plugins", broken_import),
    )

    PluginLoader._load_entry_points()

    fields = recorder.fields("plugin.entrypoint.critical_load_failed")
    assert fields["cause"] == "ModuleNotFoundError: module 'flockspro.policy'"


def test_failure_fields_follow_an_implicit_chain():
    try:
        try:
            raise FileNotFoundError(2, "No such file or directory", "flocks.json")
        except OSError:
            raise RuntimeError("tool registry unavailable")
    except RuntimeError as exc:
        fields = failure_log_fields(exc)

    assert fields["error"] == "tool registry unavailable"
    assert fields["cause"] == f"FileNotFoundError: [Errno 2] {os.strerror(errno.ENOENT)}: 'flocks.json'"
    assert fields["raised_at"].endswith(" in test_failure_fields_follow_an_implicit_chain")


def test_failure_fields_respect_a_suppressed_context():
    try:
        try:
            raise OSError("disk full")
        except OSError:
            raise RuntimeError("tool registry unavailable") from None
    except RuntimeError as exc:
        fields = failure_log_fields(exc)

    assert "cause" not in fields


def test_failure_fields_end_on_a_cyclic_chain():
    first, second = RuntimeError("first"), ValueError("second")
    first.__cause__, second.__cause__ = second, first

    fields = failure_log_fields(first)

    assert fields["cause"] == "ValueError"
    assert "raised_at" not in fields



def test_failure_fields_survive_an_unprintable_error():
    class Unprintable(Exception):
        def __str__(self):
            raise RuntimeError("no text")

    outer = Unprintable()
    outer.__cause__ = Unprintable()

    fields = failure_log_fields(outer)

    assert fields["error"] == "<unprintable>"
    assert fields["cause"] == "Unprintable"


class _Settings(BaseModel):
    port: int


# No shape the log's credential scrubbing knows: only leaving it out keeps it out.
_LEAKED = "Q7v-tenant-passphrase-" + "x9" * 4


def _validation_error() -> ValidationError:
    try:
        _Settings(port=_LEAKED)
    except ValidationError as exc:
        return exc
    raise AssertionError("the input was valid")


def _wrapped_validation_error():
    """A validation error under the plugin's own failure: it repeats its input."""
    try:
        raise _validation_error()
    except ValidationError as exc:
        raise CriticalPluginEntrypointFailure("critical plugin entrypoint failure") from exc


def _validation_error_retold_as_os_error():
    """A plugin that turns the validation message into an OSError's text."""
    try:
        raise OSError(errno.EINVAL, str(_validation_error()), "flocks.json")
    except OSError as exc:
        raise CriticalPluginEntrypointFailure("critical plugin entrypoint failure") from exc


@pytest.mark.parametrize(
    ("fail", "cause"),
    [
        (_wrapped_validation_error, "cause=ValidationError"),
        (_validation_error_retold_as_os_error, f"cause=OSError: [Errno 22] {os.strerror(errno.EINVAL)}: 'flocks.json'"),
    ],
)
def test_the_logged_cause_leaves_out_the_values_that_failed(monkeypatch, fail, cause):
    from flocks.utils.log import Log

    try:
        fail()
    except CriticalPluginEntrypointFailure as exc:
        failure = exc
    written = io.StringIO()
    monkeypatch.setattr(Log, "_writer", written)
    monkeypatch.setattr(Log, "_error_writer", None)
    monkeypatch.setattr(Log, "_log_dir_path", None)

    Log.create(service="plugin").error("plugin.entrypoint.critical_invoke_failed", failure_log_fields(failure))

    line = written.getvalue()
    assert cause in line
    assert "raised_at=" in line
    assert _LEAKED not in line


def test_the_failure_location_is_taken_without_reading_source(monkeypatch):
    """Reading a plugin's source back (linecache) can fail; that must not replace the plugin's error."""
    import linecache

    def unreadable(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    try:
        _ingress()
    except CriticalPluginEntrypointFailure as exc:
        failure = exc
    monkeypatch.setattr(linecache, "getline", unreadable)
    monkeypatch.setattr(linecache, "getlines", unreadable)

    fields = failure_log_fields(failure)

    assert fields["raised_at"].endswith(" in _replace_config")


def test_an_os_error_logs_numbers_as_codes_and_paths_as_paths_only():
    """Hand-built OSErrors: a code that is not a number, a path that is not a path."""
    with_text_code = OSError(errno.EINVAL, "anything", "flocks.json")
    with_text_code.winerror = _LEAKED
    text_only = OSError(_LEAKED)
    text_only.winerror = _LEAKED
    object_path = OSError(errno.EINVAL, "anything")
    object_path.filename = _Settings.model_construct(port=_LEAKED)

    described = []
    for underneath in (with_text_code, text_only, object_path):
        outer = CriticalPluginEntrypointFailure("critical plugin entrypoint failure")
        outer.__cause__ = underneath
        described.append(failure_log_fields(outer)["cause"])

    assert described == [
        f"OSError: [Errno 22] {os.strerror(errno.EINVAL)}: 'flocks.json'",
        "OSError",
        f"OSError: [Errno 22] {os.strerror(errno.EINVAL)}",
    ]
