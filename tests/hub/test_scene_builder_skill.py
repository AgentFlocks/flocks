"""The bundled scene-builder skill: listed in the Hub, installed with its script, and the
script writes scene packages the Hub can read (the upload check itself lives in the
commercial edition)."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from flocks.hub import catalog, local, paths
from flocks.hub.files import plugin_root
from flocks.hub.installer import install_plugin
from flocks.hub.models import HubIndex, HubPluginManifest
from flocks.hub.security import SKIP_NAMES, validate_package
from flocks.project.instance import Instance
from flocks.skill.skill import Skill


SKILL_ID = "scene-builder"
HUB_ROOT = Path(__file__).resolve().parents[2] / ".flocks" / "flockshub"
SCRIPT = HUB_ROOT / "plugins" / "skills" / SKILL_ID / "scripts" / "create.py"


@pytest.fixture()
def hub_env(isolated_hub_env, monkeypatch: pytest.MonkeyPatch):
    """Keep discovery and install records inside the temporary home."""
    project = str(isolated_hub_env["project_dir"])
    monkeypatch.setenv("FLOCKS_ROOT", str(isolated_hub_env["home"] / ".flocks"))
    monkeypatch.setenv("FLOCKS_HUB_ROOT", str(HUB_ROOT))
    monkeypatch.setattr(Instance, "get_directory", classmethod(lambda cls: project))
    monkeypatch.setattr(Instance, "get_worktree", classmethod(lambda cls: project))
    monkeypatch.setattr(paths, "_EXTENSION_HUB_ROOTS", {})
    catalog.clear_catalog_caches()
    Skill.clear_cache()
    yield isolated_hub_env
    catalog.clear_catalog_caches()
    Skill.clear_cache()


def _payload_files(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
        and path.relative_to(root).as_posix() != "manifest.json"
        and not any(part in SKIP_NAMES for part in path.relative_to(root).parts)
    }


def _create(out: Path, *args: str) -> subprocess.CompletedProcess:
    # -B: no __pycache__ in the bundled package (validate_flockshub.py refuses one there).
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), "--out", str(out), *args],
        capture_output=True, text=True, encoding="utf-8",
    )


def test_bundled_package_is_checksummed_and_valid(hub_env):
    manifest = catalog.load_manifest("skill", SKILL_ID)
    package = plugin_root("skill", SKILL_ID, prefer_bundled=True)
    assert manifest.edition == "oss" and "SKILL.md" in manifest.entrypoints
    assert manifest.checksums == {
        relative: "sha256:" + hashlib.sha256((package / relative).read_bytes()).hexdigest()
        for relative in _payload_files(package)
    }
    validate_package(package, manifest)
    front = (package / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
    description = next(line for line in front.splitlines() if line.startswith("description:"))
    # Rex's prompt keeps a skill's description up to its first ASCII full stop.
    assert "创建场景" in description.split(".")[0]


@pytest.mark.parametrize("query", ["创建场景", "scene-builder"])
def test_the_hub_search_finds_it_by_its_card_name(hub_env, query: str):
    assert [entry.id for entry in catalog.list_catalog(plugin_type="skill", q=query)] == [SKILL_ID]


async def test_install_brings_the_scripts_and_discovery_finds_the_skill(hub_env):
    entries = [entry for entry in catalog.list_catalog(plugin_type="skill") if entry.id == SKILL_ID]
    assert len(entries) == 1 and entries[0].state == "available"
    record = await install_plugin("skill", SKILL_ID)

    destination = hub_env["home"] / ".flocks" / "plugins" / "skills" / SKILL_ID
    assert Path(record.installPath) == destination
    assert local.get_record("skill", SKILL_ID) == record
    assert _payload_files(destination) == _payload_files(plugin_root("skill", SKILL_ID, prefer_bundled=True))
    skill = await Skill.get(SKILL_ID)
    assert skill is not None and Path(skill.location) == destination / "SKILL.md"


def test_script_writes_a_package_the_hub_can_read(tmp_path: Path):
    result = _create(tmp_path, "--name", "Analyst's Dashboard", "--description", "It's for the SOC team",
                     "--ref", "skill:ndr-alert-analysis")
    assert result.returncode == 0, result.stderr
    made = json.loads(result.stdout)
    root = Path(made["path"])
    assert (root / "README.md").read_text(encoding="utf-8").strip()

    index = HubIndex.model_validate(json.loads((root / "index.json").read_text(encoding="utf-8")))
    manifests = {}
    for entry in index.plugins:
        manifest = HubPluginManifest.model_validate(json.loads((root / entry.manifestPath).read_text(encoding="utf-8")))
        assert (manifest.id, manifest.type, manifest.version) == (entry.id, entry.type, entry.version)
        manifests[manifest.type] = manifest
    suite = manifests["component"]
    assert suite.nameCn == "Analyst's Dashboard" and suite.descriptionCn == "It's for the SOC team"
    suite_dir = root / "plugins" / "components" / made["id"]
    listed = json.loads((suite_dir / "component.json").read_text(encoding="utf-8"))["components"]
    assert [(ref["type"], ref["id"]) for ref in listed] == [(ref.type, ref.id) for ref in suite.components] == [
        ("webui", made["workspaceId"]), ("skill", "ndr-alert-analysis")]
    assert json.loads((suite_dir / "config.schema.json").read_text(encoding="utf-8")) == {"schemaVersion": "scene.config.v1", "fields": []}

    workspace_dir = root / "plugins" / "webuis" / made["workspaceId"]
    workspace = json.loads((workspace_dir / "workspace.json").read_text(encoding="utf-8"))
    assert workspace["id"] == made["workspaceId"] and workspace["version"] == suite.version
    assert workspace["defaultPageId"] == made["pageId"]
    page = json.loads((workspace_dir / made["pageId"] / "manifest.json").read_text(encoding="utf-8"))
    assert page["route"] == f"/contracts/webui/{made['pageId']}"
    assert (workspace_dir / made["pageId"] / page["entry"]).is_file()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--name", "x", "--id", "Bad_ID"], "场景 ID"),
        (["--name", "x", "--id", "ok", "--ref", "skills:foo"], "--ref"),
        (["--name", "x", "--id", "ok", "--version", "../1"], "版本号"),
        (["--name", "x", "--id", "ok", "--no-webui"], "--ref"),
    ],
)
def test_bad_input_is_refused_before_anything_is_written(tmp_path: Path, args: list[str], message: str):
    result = _create(tmp_path, *args)
    assert result.returncode == 1 and message in result.stderr
    assert not any(tmp_path.iterdir())


def test_importing_existing_pages_is_not_offered(tmp_path: Path):
    """Moving pages into a scene means new page ids, and pages name their own id in too many ways
    (page and workspace addresses, page APIs, SDK calls, access contracts) for a script to rewrite."""
    result = _create(tmp_path, "--name", "x", "--source", str(tmp_path))
    assert result.returncode == 2 and "--source" in result.stderr
    assert not any(tmp_path.iterdir())
