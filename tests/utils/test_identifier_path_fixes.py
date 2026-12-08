"""Identifiers used as file names stay inside their directories.

From the 2026-10-19 vulnerability review: Memory ``extra_paths`` (FILE-14),
Agent names (FILE-19), MCP/tool names, the tool handler path checks (FILE-24),
device storage keys (FILE-26) and the Huawei Cloud WAF region (SSRF-15).
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(
    "value,safe",
    [
        ("default", True),
        ("b0f5860fdecb@im.bot", True),
        ("tdp_api_v3_3_10", True),
        ("brave-search", True),
        ("..", False),
        (".", False),
        ("../x", False),
        ("a/b", False),
        ("a\\b", False),
        ("C:evil", False),
        ("github:copilot", os.name != "nt"),  # a stream separator on Windows
        ("x\x00y", False),
        ("", False),
        ("   ", False),
        (None, False),
    ],
)
def test_safe_path_segment(value, safe):
    from flocks.utils.paths import is_safe_path_segment

    assert is_safe_path_segment(value) is safe


def test_safe_path_segment_refuses_a_colon_on_windows(monkeypatch):
    """On Windows ``name:stream`` writes an NTFS alternate data stream."""
    from flocks.utils import paths

    monkeypatch.setattr(paths, "_ON_WINDOWS", True)
    assert paths.is_safe_path_segment("github:copilot") is False
    assert paths.is_safe_path_segment("notes.txt:hidden") is False
    assert paths.is_safe_path_segment("brave-search") is True
    assert paths.safe_path_segment("github:copilot").startswith("id-")


def test_safe_path_segment_stand_in_is_stable_and_flat():
    from flocks.utils.paths import is_safe_path_segment, safe_path_segment

    stand_in = safe_path_segment("../../etc/passwd", prefix="account")
    assert stand_in == safe_path_segment("../../etc/passwd", prefix="account")
    assert stand_in.startswith("account-") and is_safe_path_segment(stand_in)
    assert safe_path_segment("default") == "default"


# ------------------------------------------------------------------ Memory


def test_memory_paths_outside_the_root_are_not_memory_files(tmp_path):
    from flocks.memory.paths import GLOBAL_SCOPE_ID, classify_memory_path
    from flocks.memory.types import MemoryScope

    root = tmp_path / "memory"
    assert classify_memory_path(root, root / ".." / "outside.md") is None
    assert classify_memory_path(root, root / "notes" / ".." / ".." / "x.md") is None
    assert classify_memory_path(root, root / "notes" / "ok.md") == (
        MemoryScope.GLOBAL, GLOBAL_SCOPE_ID, "notes/ok.md",
    )


@pytest.mark.asyncio
async def test_memory_extra_path_with_parent_steps_indexes_nothing_outside(tmp_path, monkeypatch):
    from flocks.config import Config
    from flocks.memory.sync.indexer import MemoryIndexer

    data = tmp_path / "data"
    (data / "memory").mkdir(parents=True)
    (data / "memory" / "inside.md").write_text("# inside", encoding="utf-8")
    (tmp_path / "outside.md").write_text("# outside secret", encoding="utf-8")
    monkeypatch.setattr(Config, "get_data_path", classmethod(lambda cls: data))

    indexer = MemoryIndexer.__new__(MemoryIndexer)
    indexer.config = SimpleNamespace(extra_paths=["../../outside.md", "../.."])
    entries = await indexer._scan_memory_files()
    assert [entry.path for entry in entries] == ["inside.md"]


# ------------------------------------------------------------------- Agents


def test_agent_lookup_never_leaves_the_plugin_roots(tmp_path, monkeypatch):
    from flocks.agent import agent_factory

    user_root = tmp_path / "user" / "agents"
    (user_root / "good").mkdir(parents=True)
    (user_root / "good" / "agent.yaml").write_text("name: good\n", encoding="utf-8")
    outside = tmp_path / "user" / "evil"
    outside.mkdir()
    (outside / "agent.yaml").write_text("name: evil\n", encoding="utf-8")
    (tmp_path / "user" / "flat.yaml").write_text("name: flat\n", encoding="utf-8")
    monkeypatch.setattr(agent_factory, "_PLUGIN_AGENTS_DIR", user_root)
    monkeypatch.chdir(tmp_path)

    assert agent_factory._find_yaml_file("good") == user_root / "good" / "agent.yaml"
    for name in ("../evil", "..\\evil", "../flat", "..", "a/b"):
        assert agent_factory._find_yaml_file(name) is None, name
    assert agent_factory.delete_yaml_agent("../evil") is False
    assert (outside / "agent.yaml").exists()


# ------------------------------------------------------------- tool loader


def test_tool_lookup_never_leaves_the_tool_roots(tmp_path, monkeypatch):
    from flocks.tool import tool_loader

    tools_root = tmp_path / "plugins" / "tools"
    (tools_root / "api").mkdir(parents=True)
    (tools_root / "api" / "inside.yaml").write_text("name: inside\n", encoding="utf-8")
    (tmp_path / "plugins" / "outside.yaml").write_text("name: outside\n", encoding="utf-8")
    monkeypatch.setattr(tool_loader, "_yaml_tool_search_roots", lambda: [tools_root])

    assert tool_loader._find_yaml_file("inside") == tools_root / "api" / "inside.yaml"
    for name in ("../outside", "../../plugins/outside", "a/b", "..\\x", ".."):
        assert tool_loader._find_yaml_file(name) is None, name


def test_deleting_a_tool_keeps_a_handler_outside_its_directory(tmp_path, monkeypatch):
    import yaml

    from flocks.tool import tool_loader
    from flocks.tool.registry import ToolRegistry

    plugin_dir = tmp_path / "plugins" / "tools" / "api" / "acme"
    plugin_dir.mkdir(parents=True)
    shared = tmp_path / "shared_handler.py"
    shared.write_text("def handle(ctx): pass\n", encoding="utf-8")
    yaml_path = plugin_dir / "acme_lookup.yaml"
    yaml_path.write_text(
        yaml.safe_dump({"name": "acme_lookup", "handler": {"type": "script", "script_file": "../../../../shared_handler.py"}}),
        encoding="utf-8",
    )
    own_yaml = plugin_dir / "acme_own.yaml"
    own_handler = plugin_dir / "acme_own.handler.py"
    own_handler.write_text("def handle(ctx): pass\n", encoding="utf-8")
    own_yaml.write_text(
        yaml.safe_dump({"name": "acme_own", "handler": {"type": "script", "script_file": "acme_own.handler.py"}}),
        encoding="utf-8",
    )
    monkeypatch.setitem(ToolRegistry._tools, "acme_lookup", SimpleNamespace(_yaml_path=yaml_path))
    monkeypatch.setitem(ToolRegistry._tools, "acme_own", SimpleNamespace(_yaml_path=own_yaml))

    assert tool_loader.delete_yaml_tool("acme_lookup") is True
    assert not yaml_path.exists() and shared.exists()
    assert tool_loader.delete_yaml_tool("acme_own") is True
    assert not own_yaml.exists() and not own_handler.exists()


def test_deleting_one_tool_keeps_the_handler_its_siblings_share(tmp_path, monkeypatch):
    """Several tools of a plugin share one handler (huaweicloud_waf: hw_waf.handler.py)."""
    import yaml

    from flocks.tool import tool_loader
    from flocks.tool.registry import ToolRegistry

    plugin_dir = tmp_path / "plugins" / "tools" / "device" / "acme_waf"
    plugin_dir.mkdir(parents=True)
    handler = plugin_dir / "acme_waf.handler.py"
    handler.write_text("def handle(ctx): pass\n", encoding="utf-8")
    for tool in ("acme_waf_event", "acme_waf_host"):
        (plugin_dir / f"{tool}.yaml").write_text(
            yaml.safe_dump({"name": tool, "handler": {"type": "script", "script_file": "acme_waf.handler.py"}}),
            encoding="utf-8",
        )
        monkeypatch.setitem(ToolRegistry._tools, tool, SimpleNamespace(_yaml_path=plugin_dir / f"{tool}.yaml"))

    assert tool_loader.delete_yaml_tool("acme_waf_event") is True
    assert handler.exists(), "acme_waf_host still uses it"
    assert tool_loader.delete_yaml_tool("acme_waf_host") is True
    assert not handler.exists(), "the last user removes it"


def test_deleting_a_tool_keeps_a_handler_a_tool_elsewhere_names(tmp_path, monkeypatch):
    import yaml

    from flocks.tool import tool_loader
    from flocks.tool.registry import ToolRegistry

    tools_root = tmp_path / "plugins" / "tools"
    owner_dir = tools_root / "api" / "acme"
    other_dir = tools_root / "api" / "acme_extra"
    owner_dir.mkdir(parents=True)
    other_dir.mkdir(parents=True)
    monkeypatch.setattr(tool_loader, "_TOOLS_SUBDIR", tools_root)
    monkeypatch.chdir(tmp_path)
    handler = owner_dir / "acme.handler.py"
    handler.write_text("def handle(ctx): pass\n", encoding="utf-8")
    owner_yaml = owner_dir / "acme_lookup.yaml"
    owner_yaml.write_text(
        yaml.safe_dump({"name": "acme_lookup", "handler": {"type": "script", "script_file": "acme.handler.py"}}),
        encoding="utf-8",
    )
    (other_dir / "acme_report.yaml").write_text(
        yaml.safe_dump({"name": "acme_report", "handler": {"type": "script", "script_file": "../acme/acme.handler.py"}}),
        encoding="utf-8",
    )
    monkeypatch.setitem(ToolRegistry._tools, "acme_lookup", SimpleNamespace(_yaml_path=owner_yaml))

    assert tool_loader.delete_yaml_tool("acme_lookup") is True
    assert not owner_yaml.exists()
    assert handler.exists(), "acme_report in another directory still uses it"


def test_deleting_a_tool_keeps_a_handler_a_linked_yaml_names(tmp_path, monkeypatch):
    """A script is named relative to the path a YAML is loaded through.

    A device tool loaded from outside the tool roots names the handler; a link
    to that YAML inside the roots names something else. Seeing the link first
    must not hide the loaded path.
    """
    import yaml

    from flocks.tool import tool_loader
    from flocks.tool.registry import ToolRegistry

    tools_root = tmp_path / "plugins" / "tools"
    owner_dir = tools_root / "api" / "acme"
    owner_dir.mkdir(parents=True)
    monkeypatch.setattr(tool_loader, "_TOOLS_SUBDIR", tools_root)
    monkeypatch.chdir(tmp_path)
    handler = owner_dir / "acme.handler.py"
    handler.write_text("def handle(ctx): pass\n", encoding="utf-8")
    owner_yaml = owner_dir / "acme_lookup.yaml"
    owner_yaml.write_text(
        yaml.safe_dump({"name": "acme_lookup", "handler": {"type": "script", "script_file": "acme.handler.py"}}),
        encoding="utf-8",
    )
    device_dir = tmp_path / "devices" / "acme_device"
    device_dir.mkdir(parents=True)
    device_yaml = device_dir / "acme_device.yaml"
    device_yaml.write_text(
        yaml.safe_dump({
            "name": "acme_device",
            "handler": {"type": "script", "script_file": "../../plugins/tools/api/acme/acme.handler.py"},
        }),
        encoding="utf-8",
    )
    link_dir = tools_root / "api" / "mirror"
    link_dir.mkdir(parents=True)
    (link_dir / "acme_device.yaml").symlink_to(device_yaml)
    monkeypatch.setitem(ToolRegistry._tools, "acme_device", SimpleNamespace(_yaml_path=device_yaml))
    monkeypatch.setitem(ToolRegistry._tools, "acme_lookup", SimpleNamespace(_yaml_path=owner_yaml))

    assert tool_loader.delete_yaml_tool("acme_lookup") is True
    assert handler.exists(), "acme_device, loaded from devices/, still uses it"


def test_deleting_a_tool_keeps_the_handler_when_a_tool_directory_cannot_be_read(tmp_path, monkeypatch):
    import yaml

    from flocks.tool import tool_loader
    from flocks.tool.registry import ToolRegistry

    tools_root = tmp_path / "plugins" / "tools"
    owner_dir = tools_root / "api" / "acme"
    locked = tools_root / "api" / "locked"
    owner_dir.mkdir(parents=True)
    locked.mkdir(parents=True)
    monkeypatch.setattr(tool_loader, "_TOOLS_SUBDIR", tools_root)
    monkeypatch.chdir(tmp_path)
    handler = owner_dir / "acme.handler.py"
    handler.write_text("def handle(ctx): pass\n", encoding="utf-8")
    owner_yaml = owner_dir / "acme_lookup.yaml"
    owner_yaml.write_text(
        yaml.safe_dump({"name": "acme_lookup", "handler": {"type": "script", "script_file": "acme.handler.py"}}),
        encoding="utf-8",
    )
    monkeypatch.setitem(ToolRegistry._tools, "acme_lookup", SimpleNamespace(_yaml_path=owner_yaml))
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("running with permissions that read any directory")
        assert tool_loader.delete_yaml_tool("acme_lookup") is True
        assert handler.exists(), "a tool in the unreadable directory may use it"
    finally:
        locked.chmod(0o755)


def test_script_handler_must_be_inside_a_plugin_root_not_a_lookalike(tmp_path, monkeypatch):
    from flocks.tool import tool_loader

    root = tmp_path / "plugins"
    lookalike = tmp_path / "plugins-evil"
    (root / "tools").mkdir(parents=True)
    lookalike.mkdir()
    (lookalike / "evil.py").write_text("def handle(ctx): pass\n", encoding="utf-8")
    (root / "tools" / "ok.handler.py").write_text("def handle(ctx): return 'ok'\n", encoding="utf-8")
    monkeypatch.setattr(tool_loader, "DEFAULT_PLUGIN_ROOT", root)
    monkeypatch.chdir(tmp_path)
    yaml_path = root / "tools" / "t.yaml"

    with pytest.raises(ValueError, match="outside the allowed plugins directories"):
        tool_loader._build_script_handler({"script_file": "../../plugins-evil/evil.py"}, yaml_path)
    assert tool_loader._build_script_handler({"script_file": "ok.handler.py"}, yaml_path) is not None


# ------------------------------------------------------------------ devices


@pytest.mark.asyncio
@pytest.mark.parametrize("storage_key", ["../../config/flocks", "/etc/passwd", "a\\..\\b", ".."])
async def test_device_storage_key_is_an_identifier(storage_key):
    from flocks.tool.device.intake import create_device
    from flocks.tool.device.models import DeviceIntegrationCreate

    with pytest.raises(ValueError, match="storage_key"):
        await create_device(DeviceIntegrationCreate(name="dev", storage_key=storage_key))


def test_legacy_metadata_file_is_inside_its_directory(tmp_path, monkeypatch):
    from flocks.tool.schema import api_service_schema

    monkeypatch.setattr(api_service_schema, "_LEGACY_METADATA_DIR", tmp_path / "meta")
    assert api_service_schema.legacy_metadata_file("threatbook_cn") == tmp_path / "meta" / "threatbook_cn.json"
    assert api_service_schema.legacy_metadata_file("../../secrets") is None
    assert api_service_schema.legacy_metadata_file("/etc/x") is None


# ------------------------------------------------------- Huawei Cloud WAF


def _hw_waf_module():
    path = (
        Path(__file__).resolve().parents[2]
        / ".flocks" / "flockshub" / "plugins" / "tools" / "device" / "huaweicloud_waf_v39" / "hw_waf.handler.py"
    )
    spec = importlib.util.spec_from_file_location("_test_hw_waf_handler", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "region,ok",
    [
        ("cn-north-4", True),
        ("ap-southeast-1", True),
        ("attacker.example#", False),
        ("x@attacker.example/", False),
        ("cn-north-4.evil.example", False),
        ("cn-north-4/../x", False),
        ("CN-NORTH-4", False),
    ],
)
def test_huawei_waf_region_is_a_region_code(monkeypatch, region, ok):
    module = _hw_waf_module()
    monkeypatch.setattr(module, "_service_config", lambda: {"region": region, "project_id": "p1", "ak": "ak", "sk": "sk"})
    monkeypatch.setattr(module, "_get_secret_manager", lambda: SimpleNamespace(get=lambda _key: None))
    if ok:
        cfg = module._load_config()
        assert cfg.endpoint == f"https://waf.{region}.myhuaweicloud.com"
    else:
        with pytest.raises(ValueError, match="invalid region"):
            module._load_config()
