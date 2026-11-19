"""A read-only configuration file must not stop Flocks writing its configuration.

Windows releases are installed read-only, the configuration templates in them
included.  ``ensure_config_files`` created ``flocks.json`` with ``shutil.copy2``,
which copies the read-only attribute too, and from then on every ``os.replace``
onto the file failed with WinError 5: on 2026.11.18.3 the tool registry's write
during startup took the Pro ingress plugin down with it.  A rename on POSIX
replaces a read-only file, so ``windows_replace`` gives ``os.replace`` the
Windows rule; a write that opens the file in place fails on POSIX as it does on
Windows.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from flocks.config.config import Config, ConfigInfo

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permission bits, for a user they apply to",
)

_READ_ONLY = 0o444


def _writable(path) -> bool:
    return bool(os.lstat(path).st_mode & stat.S_IWUSR)


def _read_only_file(path, text: str):
    path.write_text(text, encoding="utf-8")
    path.chmod(_READ_ONLY)
    return path


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    home = tmp_path / "home"
    directory = home / ".flocks" / "config"
    directory.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(directory))
    monkeypatch.delenv("FLOCKS_ROOT", raising=False)
    Config._global_config = None
    Config._cached_config = None
    yield directory
    Config._global_config = None
    Config._cached_config = None


@pytest.fixture
def release_templates(tmp_path, monkeypatch):
    """The templates of a release installed read-only, as ``ensure_config_files`` finds them."""
    from flocks.config import config_writer

    directory = tmp_path / "release" / ".flocks"
    directory.mkdir(parents=True)
    # Like the shipped template: no ``memory`` section, which startup then adds.
    _read_only_file(directory / "flocks.json.example", json.dumps({"provider": {}, "api_services": {}}))
    _read_only_file(directory / "mcp_list.json.example", '{"version": "1.0.0", "categories": {}, "servers": []}')
    _read_only_file(directory / ".secret.json.example", "{}")
    monkeypatch.setattr(config_writer, "_get_example_config_dir", lambda: directory)
    return directory


@pytest.fixture
def windows_replace(monkeypatch):
    """``os.replace`` as Windows runs it: a read-only destination is refused."""
    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        try:
            mode = os.lstat(dst).st_mode
        except FileNotFoundError:
            mode = 0
        if stat.S_ISREG(mode) and not mode & stat.S_IWUSR:
            raise PermissionError(13, "Access is denied", os.fspath(src), None, os.fspath(dst))
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)


def test_configuration_created_from_read_only_templates_is_writable(
    config_dir, release_templates, windows_replace,
):
    from flocks.config.config_writer import ensure_config_files

    ensure_config_files()

    for name in ("flocks.json", "mcp_list.json", ".secret.json"):
        assert _writable(config_dir / name), name
    # Startup's own first write, the Memory defaults, went through.
    assert "memory" in json.loads((config_dir / "flocks.json").read_text(encoding="utf-8"))
    for template in release_templates.iterdir():
        assert not _writable(template), template.name


def test_read_only_configuration_of_an_earlier_install_is_made_writable(config_dir, release_templates):
    from flocks.config.config_writer import ensure_config_files

    contents = {
        # Holds a memory section already, so startup has nothing to write to it.
        "flocks.json": json.dumps({"memory": {"dream": {"enabled": False}}}),
        "mcp_list.json": '{"version": "1.0.0", "categories": {}, "servers": []}',
    }
    for name, text in contents.items():
        _read_only_file(config_dir / name, text)
    secret_file = config_dir / ".secret.json"
    secret_file.write_text("{}", encoding="utf-8")
    secret_file.chmod(0o400)

    ensure_config_files()

    for name, text in contents.items():
        assert _writable(config_dir / name), name
        assert (config_dir / name).read_text(encoding="utf-8") == text
    # The secret store's file: its mode is SecretManager's to set (0600), never this.
    assert stat.S_IMODE(os.lstat(secret_file).st_mode) == 0o400


def test_tool_registry_adds_its_api_service_to_a_read_only_flocks_json(
    config_dir, monkeypatch, windows_replace,
):
    """The write that stopped 2026.11.18.3 while the Pro ingress plugin loaded."""
    from flocks.tool.registry import ToolRegistry

    flocks_json = _read_only_file(config_dir / "flocks.json", '{"api_services": {}}')
    user_tool = SimpleNamespace(info=SimpleNamespace(source="api", provider="acme_feed", native=False, enabled=True))
    monkeypatch.setattr(ToolRegistry, "_tools", {"acme_feed_lookup": user_tool})

    ToolRegistry._bootstrap_user_api_services()

    assert json.loads(flocks_json.read_text(encoding="utf-8"))["api_services"] == {"acme_feed": {"enabled": True}}
    assert _writable(flocks_json)


def test_api_service_migration_rewrites_a_read_only_flocks_json(config_dir, windows_replace):
    from flocks.config.api_versioning import _atomic_write_json

    flocks_json = _read_only_file(config_dir / "flocks.json", "{}")

    _atomic_write_json(flocks_json, {"api_services": {"acme_feed_v1": {"enabled": True}}})

    assert json.loads(flocks_json.read_text(encoding="utf-8")) == {"api_services": {"acme_feed_v1": {"enabled": True}}}


def test_secret_store_rewrites_a_read_only_secret_file(config_dir, windows_replace):
    """SecretManager makes the file 0600 when it opens it, which clears the attribute too."""
    from flocks.security.secrets import SecretManager

    secret_file = _read_only_file(config_dir / ".secret.json", "{}")

    SecretManager(secret_file).set("acme_feed", "placeholder")

    assert json.loads(secret_file.read_text(encoding="utf-8")) == {"acme_feed": "placeholder"}


@pytest.mark.asyncio
async def test_config_update_writes_a_read_only_flocks_json_in_place(config_dir):
    flocks_json = _read_only_file(config_dir / "flocks.json", "{}")

    await Config.update(ConfigInfo(theme="dark"))

    assert json.loads(flocks_json.read_text(encoding="utf-8"))["theme"] == "dark"


def test_mcp_add_writes_a_read_only_flocks_json_in_place(config_dir):
    import flocks.cli.commands.mcp as mcp_cmd

    flocks_json = _read_only_file(config_dir / "flocks.json", "{}")

    result = CliRunner(mix_stderr=False).invoke(mcp_cmd.mcp_app, ["add", "-n", "local1", "-t", "local", "-c", "echo"])

    assert result.exit_code == 0, result.output
    assert "local1" in json.loads(flocks_json.read_text(encoding="utf-8"))["mcp"]
