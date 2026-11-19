"""On Windows itself: flocks.json with the read-only attribute is rewritten.

There ``os.replace`` refuses a read-only target (WinError 5), which the POSIX
tests in test_read_only_config.py can only imitate.
"""

from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from flocks.config.config import Config

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Windows read-only attribute")


def test_config_writer_rewrites_a_read_only_flocks_json(tmp_path, monkeypatch):
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(directory))
    Config._global_config = None
    Config._cached_config = None
    flocks_json = directory / "flocks.json"
    flocks_json.write_text('{"api_services": {}}', encoding="utf-8")
    os.chmod(flocks_json, stat.S_IREAD)
    try:
        from flocks.config.config_writer import ConfigWriter

        ConfigWriter.set_api_service("acme_feed", {"enabled": True})

        assert json.loads(flocks_json.read_text(encoding="utf-8"))["api_services"] == {"acme_feed": {"enabled": True}}
        assert os.stat(flocks_json).st_mode & stat.S_IWRITE
    finally:
        os.chmod(flocks_json, stat.S_IREAD | stat.S_IWRITE)
        Config._global_config = None
        Config._cached_config = None
