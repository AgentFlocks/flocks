"""Which plugins at the user level a managed release put there (its record, what people put there themselves)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from flocks.config.config import Config
from flocks.hub import local
from flocks.plugin import shipped


@pytest.fixture
def plugins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FLOCKS_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "root" / "data"))
    monkeypatch.setattr(Config, "_global_config", None)
    root = tmp_path / "root" / "plugins"
    root.mkdir(parents=True)
    yield root
    Config._global_config = None


RECORD = ".flockspro-shipped.json"


def record(plugins: Path, *packages: str, name: str = RECORD) -> None:
    (plugins / name).write_text(
        json.dumps({"version": 1, "packages": {name: "a digest" for name in packages}}), encoding="utf-8",
    )


def test_what_a_release_recorded_is_shipped(plugins: Path) -> None:
    record(plugins, "tools/api/fofa", "tools/device/tdp_v3", "tools/python/lone.py", "workflows/triage", "tasks/daily.yaml")

    for path in (
        "tools/api/fofa", "tools/api/fofa/_provider.yaml", "tools/api/fofa/deep/er.yaml", "tools/python/lone.py",
        "workflows/triage/workflow.json", "tasks/daily.yaml",
    ):
        assert shipped.is_shipped(plugins / path), path
    for path in (
        "tools/api/fofa2/_provider.yaml", "tools/api", "tools", "tools/api/greynoise/_provider.yaml", "workflows/mine/workflow.json",
        "workflows", ".", "../elsewhere/tools/api/fofa/_provider.yaml",
    ):
        assert not shipped.is_shipped(plugins / path), path


def test_a_link_to_the_plugin_directory_is_the_plugin_directory(plugins: Path, tmp_path: Path, monkeypatch) -> None:
    record(plugins, "tools/api/fofa")
    (tmp_path / "link").symlink_to(tmp_path / "root")
    assert shipped.is_shipped(tmp_path / "link" / "plugins" / "tools" / "api" / "fofa" / "_provider.yaml")
    monkeypatch.setenv("FLOCKS_ROOT", str(tmp_path / "link"))
    assert shipped.is_shipped(plugins / "tools" / "api" / "fofa" / "_provider.yaml")


def test_without_a_record_nothing_is(plugins: Path) -> None:
    assert not shipped.is_shipped(plugins / "tools/api/fofa/_provider.yaml")


@pytest.mark.parametrize("damaged", ["", "{", "[]", "{}", '{"packages": null}', '{"packages": ["tools/api/fofa"]}'])
def test_a_record_nobody_can_read_says_nothing(plugins: Path, damaged: str) -> None:
    (plugins / RECORD).write_text(damaged, encoding="utf-8")
    assert not shipped.is_shipped(plugins / "tools/api/fofa/_provider.yaml")


def test_a_newer_record_counts_at_once(plugins: Path) -> None:
    record(plugins, "tools/api/fofa")
    assert shipped.is_shipped(plugins / "tools/api/fofa")
    record(plugins, "tools/api/greynoise", "tools/api/urlscan")
    assert not shipped.is_shipped(plugins / "tools/api/fofa")
    assert shipped.is_shipped(plugins / "tools/api/urlscan")


def test_every_release_records_its_own(plugins: Path) -> None:
    record(plugins, "tools/api/fofa")
    record(plugins, "tools/api/greynoise", name=".another-shipped.json")
    record(plugins, "tools/api/urlscan", name="shipped.json")
    assert shipped.shipped_packages() == {"tools/api/fofa", "tools/api/greynoise"}


def test_what_the_hub_installed_over_a_copy_is_somebodys_choice(plugins: Path) -> None:
    record(plugins, "tools/api/fofa", "tools/api/greynoise")
    local.save_installed_record(local.make_record(
        plugin_type="tool", plugin_id="fofa", version="1", source="bundled", install_path=plugins / "tools" / "api" / "fofa",
    ))
    assert not shipped.is_shipped(plugins / "tools/api/fofa/_provider.yaml")
    assert shipped.is_shipped(plugins / "tools/api/greynoise/_provider.yaml")
