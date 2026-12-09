"""Bundled Hub catalog reader and state merger."""

from __future__ import annotations

import json
import platform
import re
import os
import threading
from collections import OrderedDict
from concurrent.futures import Future, InvalidStateError
from contextvars import ContextVar
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any, Iterable, NamedTuple, Optional

from flocks.hub import local, providers, tool_tree
from flocks.hub.models import (
    HubCatalogEntry,
    HubGuidedInstall,
    HubIndex,
    HubIndexEntry,
    HubPluginManifest,
    HubTaxonomy,
    PluginType,
)
from flocks.hub.paths import extension_hub_roots, get_bundled_hub_root, owning_hub_root
from flocks.utils.log import Log

log = Log.create(service="hub.catalog")

_LEGACY_REMOVED_PLUGINS: dict[tuple[PluginType, str], dict[str, Optional[str]]] = {
    ("agent", "alert-triage-agent"): {
        "replacement": "swarm-orchestrator",
        "reason": "Superseded by the pentest agent pack.",
    },
    ("workflow", "quick-alert-summary"): {
        "replacement": "tdp_alert_triage",
        "reason": "Replaced by maintained bundled triage workflows.",
    },
    ("tool", "hub_echo"): {
        "replacement": None,
        "reason": "Removed from bundled Hub plugins.",
    },
}

_TOOL_TYPE_DIRS = frozenset({"api", "device", "python", "mcp", "generated"})
_SKIP_PLUGIN_DIRS = frozenset({"__pycache__"})
_PATH_SIGNATURE_MISSING = -1
_CATALOG_ENTRIES_LOCK = threading.Lock()
_CATALOG_GENERATION = 0
_CATALOG_SNAPSHOTS = OrderedDict()
_CATALOG_BUILDS = {}
_BUILD_MEMO = ContextVar('hub_build_memo', default=None)
_BUILD_GENERATION = ContextVar('hub_build_generation', default=None)


def _cache_generation():
    building = _BUILD_GENERATION.get()
    return _CATALOG_GENERATION if building is None else building


def _finish_build(future, error=None, value=None):
    try:
        if error is None:
            future.set_result(value)
        else:
            future.set_exception(error)
    except InvalidStateError:
        pass  # An explicit refresh already woke this build's waiters.


def _once_per_build(fn):
    """Reuse parsed manifests within one build, never across users/refreshes."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        memo = _BUILD_MEMO.get()
        if memo is None:
            return fn(*args, **kwargs)
        key = (fn, args, tuple(sorted(kwargs.items())))
        if key not in memo:
            memo[key] = fn(*args, **kwargs)
        return memo[key]
    return wrapped


def _safe_yaml(text):
    import yaml
    # Both loaders use SafeConstructor; C acceleration is optional.
    return yaml.load(text, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader))


@_once_per_build
def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@_once_per_build
def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = _safe_yaml(path.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@_once_per_build
def _read_plugin_json(path: Path) -> dict[str, Any]:
    """A local plugin's JSON, ``{}`` when it is not a readable object.

    _read_yaml and _frontmatter already read a plugin's own broken file this
    way: what someone wrote into their plugin directory decides how that plugin
    is listed, not whether the catalog can be built.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warn("hub.plugin_file.invalid", {"path": str(path), "error": str(exc)})
        return {}
    return data if isinstance(data, dict) else {}


def _string_items(value: Any) -> list[str]:
    """The strings of a list field; ``tools:`` with nothing after it reads as null."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set, dict)):
        return [item for item in value if isinstance(item, str)]
    return []


def _read_local_plugin(reader, *args) -> Optional[HubPluginManifest]:
    """``reader(*args)`` -- ending in the plugin's id and root -- or None when it fails.

    Scanning the plugin directories is how the whole catalog gets built, so a
    plugin someone left half-written costs that plugin its place in the listing
    and nothing else.
    """
    try:
        return reader(*args)
    except tool_tree.Superseded:
        raise
    except Exception as exc:
        log.warn(
            "hub.local_plugin.unreadable",
            {"id": str(args[-2]), "path": str(args[-1]), "type": type(exc).__name__, "error": str(exc)},
        )
        return None


def _path_signature(path: Path) -> tuple[str, int, int]:
    try:
        stat = path.stat()
    except OSError:
        return (str(path), _PATH_SIGNATURE_MISSING, _PATH_SIGNATURE_MISSING)
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _is_plugin_dir(path: Path) -> bool:
    name = path.name
    return path.is_dir() and not name.startswith("_") and name not in _SKIP_PLUGIN_DIRS


def _iter_tool_plugin_dirs(tools_root: Path) -> Iterable[Path]:
    """Yield tool plugin roots under ``tools/`` without descending into payload dirs."""
    if not tools_root.is_dir():
        return
    for child in sorted(tools_root.iterdir(), key=lambda item: item.name):
        if not _is_plugin_dir(child):
            continue
        if child.name in _TOOL_TYPE_DIRS:
            if _has_direct_tool_payload(child):
                yield child
            for plugin_dir in sorted(child.iterdir(), key=lambda item: item.name):
                if _is_plugin_dir(plugin_dir):
                    yield plugin_dir
            continue
        yield child


def _plugin_manifest_signature(plugin_type: PluginType, root: Path) -> tuple[tuple[str, int, int], ...]:
    if plugin_type == "skill":
        candidates = [root / "SKILL.md"]
    elif plugin_type == "agent":
        candidates = [root / "agent.yaml"]
    elif plugin_type == "workflow":
        candidates = [root / "workflow.json", root / "workflow.md"]
    elif plugin_type == "webui":
        candidates = [root / "workspace.json", root / "manifest.json"]
    else:
        try:
            candidates = [
                path
                for path in root.iterdir()
                if path.is_file()
                and (
                    path.name == "_provider.yaml"
                    or (path.suffix in {".yaml", ".yml", ".py"} and not path.name.startswith("_"))
                )
            ]
        except OSError:
            candidates = []
    return tuple(_path_signature(path) for path in sorted(candidates, key=lambda item: item.name))


def _contains_cjk(value: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in value or "")


def legacy_removed_plugin_message(plugin_type: PluginType, plugin_id: str) -> Optional[str]:
    info = _LEGACY_REMOVED_PLUGINS.get((plugin_type, plugin_id))
    if not info:
        return None
    replacement = info.get("replacement")
    reason = info.get("reason") or "Removed from bundled Hub plugins."
    if replacement:
        return f"{plugin_type}:{plugin_id} has been removed. {reason} Use {replacement} instead."
    return f"{plugin_type}:{plugin_id} has been removed. {reason}"


@_once_per_build
def _frontmatter(path: Path) -> dict[str, Any]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            try:
                data = _safe_yaml("\n".join(lines[1:index])) or {}
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
    return {}


def _read_index(root: Path) -> Optional[HubIndex]:
    path = root / "index.json"
    if not path.is_file():
        return None
    return HubIndex.model_validate(_read_json(path))


def _index_signatures() -> tuple[tuple[str, int, int], ...]:
    """Signatures of the bundled index and each extension index, in merge order."""
    return (
        _path_signature(get_bundled_hub_root() / "index.json"),
        *(_path_signature(root / "index.json") for root in extension_hub_roots()),
    )


@lru_cache(maxsize=8)
def _load_merged_index(signatures, generation) -> tuple[HubIndex, dict[tuple[str, str], Path]]:
    """The bundled index with extension entries merged in, plus each entry's root.

    Keyed by every index file's signature, so editing the bundled or an
    extension index, or registering another extension root, reloads it.
    """
    bundled_root = Path(signatures[0][0]).parent
    index = _read_index(bundled_root) or HubIndex(schemaVersion="hub.index.v1", plugins=[])
    plugins = list(index.plugins)
    owners = {(item.type, item.id): bundled_root.resolve() for item in plugins}
    for signature in signatures[1:]:
        root = Path(signature[0]).parent
        try:
            extension_index = _read_index(root)
        except Exception as exc:
            log.warn("hub.extension_index.invalid", {"root": str(root), "error": str(exc)})
            continue
        for item in extension_index.plugins if extension_index else []:
            key = (item.type, item.id)
            position = next((i for i, current in enumerate(plugins) if (current.type, current.id) == key), None)
            if position is None:
                plugins.append(item)
            else:
                plugins[position] = item
            owners[key] = root
    return index.model_copy(update={"plugins": plugins}), owners


@_once_per_build
def _merged_index() -> tuple[HubIndex, dict[tuple[str, str], Path]]:
    return _load_merged_index(_index_signatures(), _cache_generation())


def load_index() -> HubIndex:
    return _merged_index()[0]


@lru_cache(maxsize=8)
def _load_taxonomy(signature, generation) -> HubTaxonomy:
    path = Path(signature[0])
    if not path.is_file():
        return HubTaxonomy(schemaVersion="hub.taxonomy.v1")
    return HubTaxonomy.model_validate(_read_json(path))


@_once_per_build
def load_taxonomy() -> HubTaxonomy:
    return _load_taxonomy(_path_signature(get_bundled_hub_root() / 'taxonomy.json'), _cache_generation())


@lru_cache(maxsize=8)
def _manifest_lookup(signatures, generation) -> dict[tuple[str, str], tuple[Path, str]]:
    index, owners = _load_merged_index(signatures, generation)
    return {(item.type, item.id): (owners[(item.type, item.id)], item.manifestPath) for item in index.plugins}


@_once_per_build
def _manifest_path_lookup() -> dict[tuple[str, str], tuple[Path, str]]:
    return _manifest_lookup(_index_signatures(), _cache_generation())


# Preserve existing explicit refresh/test hooks on the public readers.
load_index.cache_clear = _load_merged_index.cache_clear
_merged_index.cache_clear = _load_merged_index.cache_clear
load_taxonomy.cache_clear = _load_taxonomy.cache_clear
_manifest_path_lookup.cache_clear = _manifest_lookup.cache_clear


def _direct_manifest_path(root: Path, plugin_type: PluginType, plugin_id: str) -> Optional[Path]:
    direct = root / "plugins" / f"{plugin_type}s" / plugin_id / "manifest.json"
    if direct.is_file():
        return direct
    # Device plugins ship inside ``plugins/tools/device/<id>/`` — there
    # is no ``plugins/devices/`` directory. Try the canonical tool path
    # before falling back to the index lookup so on-disk manifest files
    # (when present) are still picked up.
    if plugin_type == "device":
        tool_direct = root / "plugins" / "tools" / "device" / plugin_id / "manifest.json"
        if tool_direct.is_file():
            return tool_direct
    return None


def _indexed_manifest_path(root: Path, manifest_rel: str) -> Path:
    path = (root / manifest_rel).resolve()
    resolved_root = root.resolve()
    if resolved_root not in path.parents and path != resolved_root:
        raise ValueError("manifest path escapes hub root")
    return path


def _within_root(path: Path, root: Path) -> bool:
    resolved, resolved_root = path.resolve(), root.resolve()
    return resolved == resolved_root or resolved_root in resolved.parents


def manifest_path(plugin_type: PluginType, plugin_id: str) -> Path:
    # Extension roots come first: they may replace a bundled placeholder.
    for extension_root in reversed(extension_hub_roots()):
        direct = _direct_manifest_path(extension_root, plugin_type, plugin_id)
        if direct is not None:
            if not _within_root(direct, extension_root):
                raise ValueError("manifest path escapes hub root")
            return direct
    root = get_bundled_hub_root()
    indexed = _manifest_path_lookup().get((plugin_type, plugin_id))
    if indexed is not None and indexed[0] != root.resolve():
        return _indexed_manifest_path(*indexed)
    direct = _direct_manifest_path(root, plugin_type, plugin_id)
    if direct is not None:
        return direct
    if indexed is not None:
        return _indexed_manifest_path(*indexed)
    return root / "plugins" / f"{plugin_type}s" / plugin_id / "manifest.json"


def manifest_relative_path(plugin_type: PluginType, plugin_id: str) -> str:
    """Manifest path relative to the hub root that ships the plugin."""
    path = manifest_path(plugin_type, plugin_id)
    root = owning_hub_root(path) or get_bundled_hub_root()
    return str(path.resolve().relative_to(root))


def load_manifest(plugin_type: PluginType, plugin_id: str) -> HubPluginManifest:
    # During an operation the manifest of what was staged is the one that
    # counts, whatever the provider lists by now.
    pinned = providers.staged_manifest(plugin_type, plugin_id)
    if pinned is not None:
        return pinned
    # A provider's own manifest wins over a hub root's listing of the same
    # plugin: that listing at most announces what the provider delivers.
    delivered = providers.provided_manifest(plugin_type, plugin_id)
    if delivered is not None:
        return delivered
    path = manifest_path(plugin_type, plugin_id)
    if path.is_file():
        return HubPluginManifest.model_validate(_read_json(path))
    manifest = system_plugin_manifest(plugin_type, plugin_id)
    if manifest:
        return manifest
    return HubPluginManifest.model_validate(_read_json(path))


def _safe_tags(values: Iterable[str]) -> list[str]:
    allowed = set(load_taxonomy().tags)
    return [value for value in values if value in allowed]


def _system_manifest_path(plugin_type: PluginType, plugin_id: str) -> str:
    return f"system/{plugin_type}s/{plugin_id}/manifest.json"


def _system_source_path(root: Path) -> str:
    project_root = local._project_plugins_root().parent.parent
    try:
        return root.relative_to(project_root).as_posix()
    except Exception:
        return str(root)


def _base_manifest(
    *,
    plugin_type: PluginType,
    plugin_id: str,
    name: str,
    description: str,
    category: str,
    name_cn: Optional[str] = None,
    version: str = "1.0.0",
    description_cn: Optional[str] = None,
    tags: Optional[list[str]] = None,
    use_cases: Optional[list[str]] = None,
    capabilities: Optional[list[str]] = None,
    entrypoints: Optional[list[str]] = None,
    root: Path,
    network: bool = False,
    shell: bool = False,
    filesystem: str = "none",
    tools: Optional[list[str]] = None,
    risk_level: str = "low",
) -> HubPluginManifest:
    return HubPluginManifest(
        schemaVersion="hub.plugin.v1",
        id=plugin_id,
        type=plugin_type,
        name=name or plugin_id,
        nameCn=name_cn,
        description=description or "",
        descriptionCn=description_cn,
        version=version or "1.0.0",
        author="Flocks Team",
        license="MIT",
        homepage="",
        category=category,
        tags=_safe_tags(tags or []),
        useCases=use_cases or ["other"],
        domains=["security-ops"],
        capabilities=capabilities or [],
        trust="official",
        source={"kind": "bundled", "path": _system_source_path(root)},
        compatibility={"flocks": ">=0.8.0", "os": ["darwin", "linux", "windows"]},
        dependencies={"skills": [], "tools": [], "python": [], "external": []},
        permissions={
            "tools": tools or [],
            "network": network,
            "shell": shell,
            "filesystem": filesystem,
        },
        risk={"level": risk_level, "reasons": []},
        entrypoints=entrypoints or [],
        checksums={},
    )


@_once_per_build
def _skill_manifest(plugin_id: str, root: Path) -> Optional[HubPluginManifest]:
    skill_file = root / "SKILL.md"
    if not skill_file.is_file():
        return None
    data = _frontmatter(skill_file)
    return _base_manifest(
        plugin_type="skill",
        plugin_id=plugin_id,
        name=str(data.get("name") or plugin_id),
        description=str(data.get("description") or ""),
        category="devtools" if plugin_id == "agent-browser" else "threat-intel",
        tags=_safe_tags(["api-security"] if plugin_id == "agent-browser" else ["ndr"]),
        use_cases=["integration"] if plugin_id == "agent-browser" else ["threat-intelligence"],
        capabilities=["file-analysis"],
        entrypoints=["SKILL.md"],
        root=root,
        filesystem="read",
    )


@_once_per_build
def _agent_manifest(plugin_id: str, root: Path) -> Optional[HubPluginManifest]:
    agent_file = root / "agent.yaml"
    if not agent_file.is_file():
        return None
    data = _read_yaml(agent_file)
    tools = _string_items(data.get("tools"))
    network = any(item in {"websearch", "webfetch"} or item.endswith("_query") for item in tools)
    shell = "bash" in tools
    filesystem = "write" if any(item in {"edit", "write"} for item in tools) else "read"
    return _base_manifest(
        plugin_type="agent",
        plugin_id=plugin_id,
        name=str(data.get("name") or plugin_id),
        description=str(data.get("description") or data.get("description_cn") or ""),
        description_cn=str(data.get("description_cn") or "") or None,
        category="detection",
        tags=_safe_tags(_string_items(data.get("tags"))),
        use_cases=["alert-triage"],
        capabilities=["llm-agent"],
        entrypoints=[item for item in ("agent.yaml", str(data.get("prompt_file") or "prompt.md")) if (root / item).exists()],
        root=root,
        network=network,
        shell=shell,
        filesystem=filesystem,
        tools=tools,
        risk_level="medium" if network or shell else "low",
    )


@_once_per_build
def _workflow_manifest(plugin_id: str, root: Path) -> Optional[HubPluginManifest]:
    workflow_file = root / "workflow.json"
    if not workflow_file.is_file() and not (root / "workflow.md").is_file():
        return None
    data = _read_plugin_json(workflow_file) if workflow_file.is_file() else {}
    entrypoints = [name for name in ("workflow.json", "workflow.md") if (root / name).exists()]
    description_raw = str(data.get("description") or "")
    description_en = str(data.get("description_en") or "").strip()
    description_cn = str(data.get("description_cn") or data.get("descriptionCn") or "").strip()
    name_cn = str(
        data.get("nameCn")
        or data.get("name_cn")
        or data.get("nameZh")
        or data.get("zhName")
        or data.get("cnName")
        or ""
    ).strip()
    description = description_en or description_raw
    if not description_cn and _contains_cjk(description_raw):
        description_cn = description_raw
    return _base_manifest(
        plugin_type="workflow",
        plugin_id=plugin_id,
        name=str(data.get("name") or data.get("id") or plugin_id),
        name_cn=name_cn or None,
        description=description,
        category="workflow-automation",
        description_cn=description_cn or None,
        tags=_safe_tags(["siem", "ndr"] if "tdp" in plugin_id else ["hids", "linux"]),
        use_cases=["alert-triage"] if "tdp" in plugin_id else ["endpoint-forensics"],
        capabilities=["workflow"],
        entrypoints=entrypoints,
        root=root,
        filesystem="write",
    )


def _has_direct_tool_payload(root: Path) -> bool:
    return any(
        path.is_file()
        and (
            (path.suffix in {".yaml", ".yml"} and not path.name.startswith("_"))
            or (path.suffix == ".py" and path.name != "__init__.py")
        )
        for path in root.iterdir()
    )


def _tool_tags(plugin_id: str, description: str) -> list[str]:
    manual_tags: dict[str, list[str]] = {
        "fofa": ["network-mapping", "network", "threat-intelligence"],
        "greynoise": ["threat-intelligence", "network", "ioc"],
        "ngsoc": ["siem", "network", "threat-intelligence"],
        "ngtip_api": ["threat-intelligence", "ioc"],
        "onesec": ["edr", "hids", "threat-intelligence"],
        # onesig is a Secure Internet Gateway — network only, not web-security/EDR
        "onesig": ["network", "threat-intelligence"],
        "qingteng": ["hids", "edr", "vulnerability"],
        "sangfor_af": ["waf", "network"],
        "sangfor_sip": ["siem", "network", "threat-intelligence"],
        "sangfor_xdr": ["xdr", "edr", "ndr"],
        "skyeye_api": ["ndr", "network", "threat-intelligence"],
        "tdp_api": ["ndr", "network", "threat-intelligence"],
        "threatbook-cn": ["threat-intelligence", "ioc"],
        "threatbook-io": ["threat-intelligence", "ioc"],
        "urlscan": ["network-mapping", "web-security", "threat-intelligence"],
        "virustotal": ["threat-intelligence", "ioc"],
        "mcp": ["integration"],
        "python": ["integration"],
    }
    # Support versioned plugin IDs: "sangfor_af_v8_0_48" matches key "sangfor_af".
    for key, tags in manual_tags.items():
        if plugin_id == key or plugin_id.startswith(f"{key}_"):
            return _safe_tags(tags)

    text = (f"{plugin_id} {description}").lower()
    inferred: list[str] = []
    if any(token in text for token in ("threat", "intel", "ioc", "情报", "virustotal", "threatbook", "greynoise")):
        inferred.append("threat-intelligence")
    if any(token in text for token in ("xdr",)):
        inferred.extend(["xdr", "edr", "ndr"])
    if any(token in text for token in ("edr", "endpoint", "终端")):
        inferred.append("edr")
    if any(token in text for token in ("hids", "host intrusion", "主机安全")):
        inferred.append("hids")
    if any(token in text for token in ("ndr", "traffic", "network detection", "流量")):
        inferred.append("ndr")
    if any(token in text for token in ("fofa", "mapping", "测绘", "asset discovery")):
        inferred.append("network-mapping")
    if any(token in text for token in ("network", "gateway", "dns", "ip")):
        inferred.append("network")
    if any(token in text for token in ("web", "url", "waf")):
        inferred.append("web-security")
    if not inferred:
        inferred = ["threat-intelligence"]
    return _safe_tags(inferred)


def _provider_integration_type(provider: dict[str, Any]) -> Optional[str]:
    value = provider.get("integration_type")
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    return cleaned or None


@_once_per_build
def _tool_manifest(plugin_id: str, root: Path) -> Optional[HubPluginManifest]:
    if not _has_direct_tool_payload(root):
        return None
    provider = _read_yaml(root / "_provider.yaml") if (root / "_provider.yaml").is_file() else {}
    yaml_files = sorted(path for path in root.glob("*.y*ml") if not path.name.startswith("_"))
    first_tool = _read_yaml(yaml_files[0]) if yaml_files else {}
    provider_description = str(provider.get("description") or "").strip()
    provider_description_cn = str(provider.get("description_cn") or "").strip()
    first_tool_description = str(first_tool.get("description") or "").strip()
    first_tool_description_cn = str(first_tool.get("description_cn") or "").strip()
    description = provider_description or first_tool_description or provider_description_cn or first_tool_description_cn
    description_cn = provider_description_cn or first_tool_description_cn
    if not description_cn and _contains_cjk(description):
        description_cn = description
    entrypoints = [
        path.name
        for path in sorted(root.iterdir(), key=lambda item: item.name)
        if path.is_file() and path.suffix in {".yaml", ".yml", ".py"}
    ]
    # ``integration_type: device`` in ``_provider.yaml`` upgrades the
    # plugin to the first-class ``device`` Hub type. This drives:
    #   * the marketplace "Device" tab (filterable as ``type=device``),
    #   * the standard install path ``<plugins>/tools/device/<id>/``
    #     (resolved by ``hub.local.install_root("device", ...)``),
    #   * the device-access wizard, which still consumes
    #     ``api_services[storage_key]`` and filters by ``integration_type``
    #     so devices keep showing up there too.
    integration_type = _provider_integration_type(provider)
    plugin_type: PluginType = "device" if integration_type == "device" else "tool"
    return _base_manifest(
        plugin_type=plugin_type,
        plugin_id=plugin_id,
        name=str(provider.get("name") or first_tool.get("name") or plugin_id),
        description=description,
        category="integration",
        version=str(provider.get("version") or "1.0.0"),
        description_cn=description_cn or None,
        tags=_tool_tags(plugin_id, f"{description} {description_cn}"),
        use_cases=["integration", "threat-intelligence"],
        capabilities=["external-api"],
        entrypoints=entrypoints,
        root=root,
        network=True,
        filesystem="none",
        risk_level="medium",
    )


def _system_plugin_roots_cache_key() -> tuple[tuple[str, int, int], ...]:
    signature: list[tuple[str, int, int]] = []

    for plugin_type in ("skill", "agent", "workflow"):
        base = local.install_root(plugin_type, "project")
        signature.append(_path_signature(base))
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir(), key=lambda item: item.name):
            if not _is_plugin_dir(child):
                continue
            signature.append(_path_signature(child))
            signature.extend(_plugin_manifest_signature(plugin_type, child))

    tools_root = local.install_root("tool", "project")
    signature.append(_path_signature(tools_root))
    for directory in _iter_tool_plugin_dirs(tools_root):
        signature.append(_path_signature(directory))
        signature.extend(_plugin_manifest_signature("tool", directory))

    return tuple(signature)


def _discover_system_plugin_roots() -> dict[tuple[PluginType, str], Path]:
    roots: dict[tuple[PluginType, str], Path] = {}

    for plugin_type, detector in (
        ("skill", _skill_manifest),
        ("agent", _agent_manifest),
        ("workflow", _workflow_manifest),
    ):
        base = local.install_root(plugin_type, "project")
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir(), key=lambda item: item.name):
            if _is_plugin_dir(child) and _read_local_plugin(detector, child.name, child):
                roots[(plugin_type, child.name)] = child

    tools_root = local.install_root("tool", "project")
    for directory in _iter_tool_plugin_dirs(tools_root):
        manifest = _read_local_plugin(_tool_manifest, directory.name, directory)
        if manifest:
            # The manifest type already reflects ``integration_type:
            # device`` (see :func:`_tool_manifest`), so we just defer
            # to it instead of hardcoding ``"tool"``.
            roots[(manifest.type, directory.name)] = directory

    return roots


@lru_cache(maxsize=8)
def _cached_system_plugin_roots(
    _signature: tuple[tuple[str, int, int], ...],
    _generation: int,
) -> tuple[tuple[PluginType, str, Path], ...]:
    return tuple(
        (plugin_type, plugin_id, path)
        for (plugin_type, plugin_id), path in _discover_system_plugin_roots().items()
    )


@_once_per_build
def _system_plugin_roots() -> dict[tuple[PluginType, str], Path]:
    return {
        (plugin_type, plugin_id): path
        for plugin_type, plugin_id, path in _cached_system_plugin_roots(_system_plugin_roots_cache_key(), _cache_generation())
    }


def _bundled_tool_roots_cache_key() -> tuple[tuple[str, int, int], ...]:
    from flocks.hub.paths import bundled_tool_plugin_roots

    signature: list[tuple[str, int, int]] = []
    for tools_root in bundled_tool_plugin_roots():
        signature.append(_path_signature(tools_root))
        for directory in _iter_tool_plugin_dirs(tools_root):
            signature.append(_path_signature(directory))
            signature.extend(_plugin_manifest_signature("tool", directory))
    return tuple(signature)


def _discover_bundled_tool_roots() -> dict[tuple[PluginType, str], Path]:
    """Tool plugin directories shipped pre-bundled inside flockshub.

    Returns ``(plugin_type, plugin_id) -> Path`` for every directory
    under ``<flockshub>/plugins/tools/`` that carries an actual tool
    payload (``_provider.yaml`` or any non-underscore YAML/PY file).

    These bundled tools are surfaced in the FlocksHub UI as ``available``
    entries so users can install them through the standard Hub flow
    (``hub.install``); the runtime registry only loads tools that have
    been installed into ``<plugins>/tools/...``.

    Project- and user-installed copies take precedence in the catalog
    listing (see :func:`list_catalog`); this helper does not attempt
    that resolution itself so it stays a pure on-disk discovery.
    """
    from flocks.hub.paths import bundled_tool_plugin_roots

    roots: dict[tuple[PluginType, str], Path] = {}
    for tools_root in bundled_tool_plugin_roots():
        for directory in _iter_tool_plugin_dirs(tools_root):
            name = directory.name
            manifest = _read_local_plugin(_tool_manifest, name, directory)
            if not manifest:
                continue
            # First-wins: keep the highest-priority bundled root entry
            # and let later collisions fall through silently — same
            # contract as ``_system_plugin_roots``. ``manifest.type``
            # honours ``integration_type: device`` so device plugins
            # surface with ``("device", id)`` keys.
            roots.setdefault((manifest.type, name), directory)
    return roots


@lru_cache(maxsize=8)
def _cached_bundled_tool_roots(
    _signature: tuple[tuple[str, int, int], ...],
    _generation: int,
) -> tuple[tuple[PluginType, str, Path], ...]:
    return tuple(
        (plugin_type, plugin_id, path)
        for (plugin_type, plugin_id), path in _discover_bundled_tool_roots().items()
    )


@_once_per_build
def _bundled_tool_roots() -> dict[tuple[PluginType, str], Path]:
    return {
        (plugin_type, plugin_id): path
        for plugin_type, plugin_id, path in _cached_bundled_tool_roots(_bundled_tool_roots_cache_key(), _cache_generation())
    }


def _installed_plugins_cache_key() -> tuple[tuple[str, int, int], ...]:
    signature: list[tuple[str, int, int]] = [_path_signature(local._record_path())]

    for plugin_type in ("skill", "agent", "workflow", "webui", "component"):
        for scope in ("global", "project"):
            base = local.install_root(plugin_type, scope)
            signature.append(_path_signature(base))
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir(), key=lambda item: item.name):
                if not child.is_dir():
                    continue
                signature.append(_path_signature(child))
                signature.extend(_plugin_manifest_signature(plugin_type, child))

    for scope in ("global", "project"):
        base = local.install_root("tool", scope)
        signature.append(_path_signature(base))
        if not base.is_dir():
            continue
        for directory in _iter_tool_plugin_dirs(base):
            signature.append(_path_signature(directory))
            signature.extend(_plugin_manifest_signature("tool", directory))

    return tuple(signature)


def _catalog_entries_cache_key() -> tuple[tuple[str, int, int], ...]:
    from flocks.content.managed import ManagedContent

    root = get_bundled_hub_root()
    return (
        _path_signature(root / "index.json"),
        _path_signature(root / "taxonomy.json"),
        *(_path_signature(extension_root / "index.json") for extension_root in extension_hub_roots()),
        (f"providers:{providers.signature()}", 0, 0),
        # What the deployment serves decides suite states below; it changes
        # without any local file changing.
        (f"managed:{ManagedContent.generation()}", 0, 0),
        *_installed_plugins_cache_key(),
        *local.tool_discovery_signature(),
        *_system_plugin_roots_cache_key(),
        *_bundled_tool_roots_cache_key(),
    )


def _build_catalog_entries(
    _signature: tuple[tuple[str, int, int], ...],
) -> tuple[HubCatalogEntry, ...]:
    records = local.load_installed_records()
    inferred_installs = local.infer_local_installs()
    delivered = providers.provided_plugins_or_empty()
    entries = [
        _entry_from_index(item, records, inferred_installs)
        for item in load_index().plugins
        if (item.type, item.id) not in delivered
    ]
    entries.extend(
        _entry_from_provided(manifest, records, inferred_installs)
        for _provider, manifest in delivered.values()
    )
    seen: set[tuple[PluginType, str]] = {(entry.type, entry.id) for entry in entries}
    for (system_type, system_id), root in _system_plugin_roots().items():
        if (system_type, system_id) in seen:
            continue
        manifest = _read_local_plugin(_manifest_for_system_root, system_type, system_id, root)
        if manifest:
            entries.append(_entry_from_system_manifest(manifest, root))
            seen.add((system_type, system_id))

    # FlocksHub-bundled tool plugins. The runtime ``ToolRegistry`` only
    # discovers tools that have been installed into ``<plugins>/tools``,
    # so the catalog needs an explicit pass to surface bundled-but-not-
    # yet-installed plugins like ``onesig_v2_5_3_D20250710``. These show
    # up as ``state="available"`` until the user installs them, at which
    # point the standard ``records``/``inferred_installs`` flow upgrades
    # them to ``state="installed"`` (see :func:`_entry_from_bundled_tool`).
    for (bundled_type, bundled_id), root in _bundled_tool_roots().items():
        if (bundled_type, bundled_id) in seen:
            continue
        manifest = _read_local_plugin(_manifest_for_system_root, bundled_type, bundled_id, root)
        if manifest:
            entries.append(_entry_from_bundled_tool(manifest, root, records, inferred_installs))
            seen.add((bundled_type, bundled_id))
    # Both Hub and the scene manager consume this state. A suite needs repair
    # when required payloads are missing, even if its version is current. A
    # repair also updates outdated children, so completeness takes precedence.
    by_key = {(entry.type, entry.id): entry for entry in entries}
    # What the deployment controls (flocks.content.managed) counts as present
    # for a suite only while it serves it.  A local copy under such an id is
    # never loaded, so it neither completes a suite nor makes one outdated.
    from flocks.content.managed import ManagedContent

    managed_keys = {
        (kind, content_id)
        for kind in ("agent", "skill", "workflow")
        for content_id in ManagedContent.ids(kind)
    }
    installed_keys = {key for key, entry in by_key.items() if entry.installPath and key not in managed_keys}
    installed_keys |= {
        (kind, content_id)
        for kind in ("agent", "skill", "workflow")
        for content_id in ManagedContent.available_ids(kind)
    }
    for entry in entries:
        if entry.type != "component" or entry.state == "incompatible":
            continue
        try:
            refs = load_manifest("component", entry.id).components
        except Exception:
            continue
        required_keys = {(ref.type, ref.id) for ref in refs if not ref.optional and ref.type != "component"}
        shell_present = ("component", entry.id) in installed_keys
        workspace_present = any(ref.type == "webui" and (ref.type, ref.id) in installed_keys for ref in refs)
        owned_child_present = any(
            (record := records.get(f"{ref.type}:{ref.id}")) is not None
            and record.installedBy == f"component:{entry.id}"
            and (
                (ref.type, ref.id) in installed_keys
                # An access contract can outlive its WebUI payload. Only its
                # owning suite should offer to repair that leftover install.
                or (
                    ref.type == "webui"
                    and (local.install_root("webui", record.scope).parent / "access" / ref.id).exists()
                )
            )
            for ref in refs if ref.type != "component"
        )
        if (
            (not shell_present and (workspace_present or owned_child_present))
            or (shell_present and not required_keys.issubset(installed_keys))
        ):
            entry.state = "partial"
        elif entry.state == "installed" and any(
            child.state == "updateAvailable"
            for ref in refs
            if ref.type != "component"
            and (ref.type, ref.id) not in managed_keys
            and (child := by_key.get((ref.type, ref.id))) is not None
        ):
            entry.state = "updateAvailable"
    return tuple(entries)


def _catalog_entries_snapshot() -> tuple[HubCatalogEntry, ...]:
    while True:
        generation = _CATALOG_GENERATION
        signature = _catalog_entries_cache_key()
        key = (generation, signature)
        # The global lock protects only in-memory bookkeeping. No filesystem
        # work, parsing, logging or waits for other builders happen under it.
        _CATALOG_ENTRIES_LOCK.acquire()
        try:
            if generation != _CATALOG_GENERATION:
                continue
            entries = _CATALOG_SNAPSHOTS.get(key)
            if entries is not None:
                _CATALOG_SNAPSHOTS.move_to_end(key)
            build = _CATALOG_BUILDS.get(key)
            owner = entries is None and build is None
            if owner:
                build = Future()
                _CATALOG_BUILDS[key] = build
        finally:
            _CATALOG_ENTRIES_LOCK.release()
        if entries is not None:
            return entries
        future = build
        if not owner:
            shared = future.result()
            if shared is not None and generation == _CATALOG_GENERATION:
                return shared
            # Refresh superseded the builder; recompute the signature before
            # serving anything. Ordinary joined reads need not scan twice.
            continue
        try:
            token = _BUILD_MEMO.set({})
            generation_token = _BUILD_GENERATION.set(generation)
            try:
                def check_current():
                    if generation != _CATALOG_GENERATION:
                        raise tool_tree.Superseded()
                with tool_tree.checking(check_current), local.discovery_scope():
                    entries = _build_catalog_entries(signature)
            finally:
                _BUILD_GENERATION.reset(generation_token)
                _BUILD_MEMO.reset(token)
            with _CATALOG_ENTRIES_LOCK:
                if generation == _CATALOG_GENERATION:
                    _CATALOG_SNAPSHOTS[key] = entries
                    _CATALOG_SNAPSHOTS.move_to_end(key)
                    while len(_CATALOG_SNAPSHOTS) > 8:
                        _CATALOG_SNAPSHOTS.popitem(last=False)
                _CATALOG_BUILDS.pop(key, None)
            _finish_build(future, value=entries)
            if generation == _CATALOG_GENERATION:
                return entries
        except tool_tree.Superseded:
            with _CATALOG_ENTRIES_LOCK:
                _CATALOG_BUILDS.pop(key, None)
            _finish_build(future)
            continue
        except BaseException as exc:
            with _CATALOG_ENTRIES_LOCK:
                _CATALOG_BUILDS.pop(key, None)
            _finish_build(future, exc)
            raise


def clear_catalog_caches() -> None:
    """Clear Hub filesystem discovery caches after installs or explicit refreshes."""
    global _CATALOG_GENERATION
    with _CATALOG_ENTRIES_LOCK:
        _CATALOG_GENERATION += 1
        _CATALOG_SNAPSHOTS.clear()
        superseded = list(_CATALOG_BUILDS.values())
        _CATALOG_BUILDS.clear()
    tool_tree.clear()
    for future in superseded:
        _finish_build(future)
    load_index.cache_clear()
    load_taxonomy.cache_clear()
    _manifest_path_lookup.cache_clear()
    providers.clear_cache()
    _cached_system_plugin_roots.cache_clear()
    _cached_bundled_tool_roots.cache_clear()


def system_plugin_root(plugin_type: PluginType, plugin_id: str) -> Optional[Path]:
    """Resolve the on-disk root for a plugin, preferring local installs.

    Lookup order (first hit wins):
      1. Project-/user-level installed plugins (``_system_plugin_roots``)
      2. Bundled flockshub tool plugins (``_bundled_tool_roots``)

    The bundled fallback makes ``plugin_root``/``file_tree``/``read_file_content``
    work for FlocksHub-bundled tools even when no copy has been installed
    locally yet, so the UI's plugin detail panel can preview them.
    """
    installed = _system_plugin_roots().get((plugin_type, plugin_id))
    if installed is not None:
        return installed
    # ``tool`` and ``device`` plugins are both materialised as bundled
    # flockshub directories under ``plugins/tools/`` — the device variant
    # just sets ``integration_type: device`` in ``_provider.yaml``.
    if plugin_type in {"tool", "device"}:
        return _bundled_tool_roots().get((plugin_type, plugin_id))
    return None


def system_plugin_manifest(plugin_type: PluginType, plugin_id: str) -> Optional[HubPluginManifest]:
    root = system_plugin_root(plugin_type, plugin_id)
    if root is None:
        return None
    return _manifest_for_system_root(plugin_type, plugin_id, root)


def _manifest_for_system_root(plugin_type: PluginType, plugin_id: str, root: Path) -> Optional[HubPluginManifest]:
    if plugin_type == "skill":
        return _skill_manifest(plugin_id, root)
    if plugin_type == "agent":
        return _agent_manifest(plugin_id, root)
    if plugin_type == "workflow":
        return _workflow_manifest(plugin_id, root)
    if plugin_type in {"tool", "device"}:
        # ``_tool_manifest`` infers the final ``device`` vs ``tool``
        # split from ``_provider.yaml``'s ``integration_type``. Callers
        # that already know the expected type still pass through here
        # so we can confirm the inferred type matches the requested one
        # (e.g. avoid returning a device manifest for a tool query).
        manifest = _tool_manifest(plugin_id, root)
        if manifest and manifest.type != plugin_type:
            return None
        return manifest
    return None


def _version_tuple(value: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", value or "")
    return tuple(int(part) for part in parts) if parts else (0,)


def _catalog_install_state(
    plugin_type: PluginType,
    install_path: Optional[Path],
    record: Optional[local.InstalledPluginRecord],
    available_version: str,
) -> tuple[str, Optional[str]]:
    if install_path is None:
        return "available", None
    if record is None:
        installed_version = local.installed_payload_version(plugin_type, install_path)
        if installed_version is None:
            # Legacy inferred installs have no trustworthy package version.
            # Reconcile them through the update path instead of assuming they
            # are already current.
            return "updateAvailable", None
        if _version_tuple(installed_version) < _version_tuple(available_version):
            return "updateAvailable", installed_version
        return "installed", installed_version
    if _version_tuple(record.version) < _version_tuple(available_version):
        return "updateAvailable", record.version
    return "installed", record.version


def _os_compatible(manifest: HubPluginManifest) -> bool:
    allowed = {item.lower() for item in manifest.compatibility.os}
    if not allowed:
        return True
    current = platform.system().lower()
    aliases = {"darwin": "darwin", "linux": "linux", "windows": "windows"}
    return aliases.get(current, current) in allowed or current in allowed


def _guided_install_state(guided: HubGuidedInstall) -> Optional[tuple[str, Optional[str]]]:
    """State of an entry installed through a Rex conversation, from the product's own readiness."""

    if guided.kind != "rea":
        return None
    from flocks.rea import runtime

    try:
        ready = runtime.is_ready()
    except Exception as exc:
        log.debug("hub.guided_install.state_failed", {"kind": guided.kind, "error": str(exc)})
        ready = False
    return ("installed", runtime.installed_version()) if ready else ("available", None)


def _with_guided_install_state(entries: Iterable[HubCatalogEntry]) -> list[HubCatalogEntry]:
    """Read guided entries' state per request.

    The catalog snapshot is keyed on the files the Hub copies; REA readiness
    lives in its install record and the MCP configuration instead, so a
    cached state would go stale. Snapshot entries are shared and only copied.
    """

    result: list[HubCatalogEntry] = []
    for entry in entries:
        if entry.guidedInstall is not None and entry.state != "incompatible":
            live = _guided_install_state(entry.guidedInstall)
            if live is not None and live != (entry.state, entry.installedVersion):
                entry = entry.model_copy(update={"state": live[0], "installedVersion": live[1]})
        result.append(entry)
    return result


def _entry_from_manifest(manifest: HubPluginManifest) -> HubCatalogEntry:
    record = local.get_record(manifest.type, manifest.id)
    install_path, record = _resolve_install_path(
        manifest.type,
        manifest.id,
        record,
        local.infer_local_installs(),
    )

    state, installed_version = _catalog_install_state(
        manifest.type,
        install_path,
        record,
        manifest.version,
    )
    if not _os_compatible(manifest):
        state = "incompatible"

    return HubCatalogEntry(
        id=manifest.id,
        type=manifest.type,
        name=manifest.name,
        nameCn=getattr(manifest, "nameCn", None),
        description=manifest.description,
        descriptionCn=getattr(manifest, "descriptionCn", None),
        version=manifest.version,
        author=manifest.author,
        category=manifest.category,
        tags=manifest.tags,
        useCases=manifest.useCases,
        domains=manifest.domains,
        capabilities=manifest.capabilities,
        trust=manifest.trust,
        riskLevel=manifest.risk.level,
        edition=getattr(manifest, "edition", "oss"),
        state=state,
        installedVersion=installed_version,
        source=manifest.source.kind,
        manifestPath=manifest_relative_path(manifest.type, manifest.id),
        installPath=str(install_path) if install_path else None,
        native=False,
        guidedInstall=manifest.guidedInstall,
    )


def _resolve_install_path(
    plugin_type: PluginType,
    plugin_id: str,
    record: Optional[local.InstalledPluginRecord],
    inferred_installs: Optional[dict[tuple[PluginType, str], Path]] = None,
) -> tuple[Optional[Path], Optional[local.InstalledPluginRecord]]:
    if record and record.installPath:
        path = Path(record.installPath)
        if local.has_install_payload(plugin_type, path):
            return path, record
        # Access contracts can outlive a missing WebUI payload. Keep their
        # ownership/scope record for a later safe uninstall, while reporting no
        # installed payload or installed version in the catalog response.
        retained_access = (
            plugin_type == "webui"
            and (local.install_root("webui", record.scope).parent / "access" / plugin_id).exists()
        )
        if not retained_access:
            # (What a suite installed keeps saying so in its own record: leftover_suite_workspaces.)
            local.remove_installed_record(plugin_type, plugin_id)
        record = None
    if inferred_installs is not None:
        return inferred_installs.get((plugin_type, plugin_id)), record
    return local.infer_local_install(plugin_type, plugin_id), record


def _entry_from_index(
    item: HubIndexEntry,
    records: dict[str, local.InstalledPluginRecord],
    inferred_installs: dict[tuple[PluginType, str], Path],
) -> HubCatalogEntry:
    record = records.get(f"{item.type}:{item.id}")
    install_path, record = _resolve_install_path(
        item.type,
        item.id,
        record,
        inferred_installs,
    )

    # The manifest is the source of truth for version and OS compatibility;
    # the index is a denormalized listing that can lag behind it.
    manifest: Optional[HubPluginManifest]
    try:
        manifest = load_manifest(item.type, item.id)
    except Exception:
        manifest = None
    version = manifest.version if manifest and manifest.version else item.version

    state, installed_version = _catalog_install_state(
        item.type,
        install_path,
        record,
        version,
    )
    if manifest is not None and not _os_compatible(manifest):
        state = "incompatible"

    return HubCatalogEntry(
        id=item.id,
        type=item.type,
        name=item.name,
        nameCn=item.nameCn,
        description=item.description,
        descriptionCn=item.descriptionCn,
        version=version,
        author=manifest.author if manifest is not None else None,
        category=item.category,
        tags=item.tags,
        useCases=item.useCases,
        trust=item.trust,
        riskLevel=item.riskLevel,
        edition=item.edition,
        state=state,
        installedVersion=installed_version,
        source="bundled",
        manifestPath=item.manifestPath,
        installPath=str(install_path) if install_path else None,
        native=False,
        guidedInstall=item.guidedInstall,
    )


def _entry_from_provided(
    manifest: HubPluginManifest,
    records: dict[str, local.InstalledPluginRecord],
    inferred_installs: dict[tuple[PluginType, str], Path],
) -> HubCatalogEntry:
    """Catalog entry for a plugin an extension provides (flocks.hub.providers):
    listed from its manifest, installed state as for any bundled plugin."""
    record = records.get(f"{manifest.type}:{manifest.id}")
    install_path, record = _resolve_install_path(manifest.type, manifest.id, record, inferred_installs)
    state, installed_version = _catalog_install_state(manifest.type, install_path, record, manifest.version)
    if not _os_compatible(manifest):
        state = "incompatible"
    return HubCatalogEntry(
        id=manifest.id,
        type=manifest.type,
        name=manifest.name,
        nameCn=manifest.nameCn,
        description=manifest.description,
        descriptionCn=getattr(manifest, "descriptionCn", None),
        version=manifest.version,
        author=manifest.author,
        category=manifest.category,
        tags=_safe_tags(manifest.tags),
        useCases=manifest.useCases,
        domains=manifest.domains,
        capabilities=manifest.capabilities,
        trust=manifest.trust,
        riskLevel=manifest.risk.level,
        edition=manifest.edition,
        state=state,
        installedVersion=installed_version,
        source=manifest.source.kind,
        # Where the plugin sits in what its provider stages, so it groups with its kind.
        manifestPath=(providers.payload_path(manifest) / "manifest.json").as_posix(),
        installPath=str(install_path) if install_path else None,
        native=False,
    )


def _entry_from_system_manifest(manifest: HubPluginManifest, root: Path) -> HubCatalogEntry:
    return HubCatalogEntry(
        id=manifest.id,
        type=manifest.type,
        name=manifest.name,
        nameCn=getattr(manifest, "nameCn", None),
        description=manifest.description,
        descriptionCn=getattr(manifest, "descriptionCn", None),
        version=manifest.version,
        author=manifest.author,
        category=manifest.category,
        tags=manifest.tags,
        useCases=manifest.useCases,
        domains=manifest.domains,
        capabilities=manifest.capabilities,
        trust=manifest.trust,
        riskLevel=manifest.risk.level,
        edition=getattr(manifest, "edition", "oss"),
        state="installed",
        installedVersion=manifest.version,
        source="system",
        manifestPath=_system_manifest_path(manifest.type, manifest.id),
        installPath=str(root),
        native=True,
    )


def _entry_from_bundled_tool(
    manifest: HubPluginManifest,
    root: Path,
    records: dict[str, local.InstalledPluginRecord],
    inferred_installs: dict[tuple[PluginType, str], Path],
) -> HubCatalogEntry:
    """Catalog entry for a tool bundled inside flockshub.

    State is computed exactly like :func:`_entry_from_index`:
      * ``installed``       — an installed record confirms the local copy is
                              current.
      * ``updateAvailable`` — the installed copy is older, or an unrecorded
                              on-disk payload needs reconciliation.
      * ``available``       — bundled in flockshub, no local install.
                              The runtime ``ToolRegistry`` only picks up
                              installed tools, so an "available" entry
                              here mirrors the on-disk state truthfully
                              and matches the user's mental model
                              ("not installed" until they click install).
      * ``incompatible``    — manifest declares an incompatible OS.
    """
    record = records.get(f"{manifest.type}:{manifest.id}")
    install_path, record = _resolve_install_path(
        manifest.type,
        manifest.id,
        record,
        inferred_installs,
    )

    state, installed_version = _catalog_install_state(
        manifest.type,
        install_path,
        record,
        manifest.version,
    )
    if not _os_compatible(manifest):
        state = "incompatible"

    bundled_root = get_bundled_hub_root().resolve()
    try:
        manifest_rel = (root.resolve() / "manifest.json").relative_to(bundled_root).as_posix()
    except ValueError:
        manifest_rel = _system_manifest_path(manifest.type, manifest.id)

    return HubCatalogEntry(
        id=manifest.id,
        type=manifest.type,
        name=manifest.name,
        nameCn=getattr(manifest, "nameCn", None),
        description=manifest.description,
        descriptionCn=getattr(manifest, "descriptionCn", None),
        version=manifest.version,
        author=manifest.author,
        category=manifest.category,
        tags=manifest.tags,
        useCases=manifest.useCases,
        domains=manifest.domains,
        capabilities=manifest.capabilities,
        trust=manifest.trust,
        riskLevel=manifest.risk.level,
        edition=getattr(manifest, "edition", "oss"),
        state=state,
        installedVersion=installed_version,
        source="bundled",
        manifestPath=manifest_rel,
        installPath=str(install_path) if install_path else None,
        native=False,
    )


def list_manifests() -> list[HubPluginManifest]:
    index = load_index()
    delivered = providers.provided_plugins_or_empty()
    result: list[HubPluginManifest] = []
    for item in index.plugins:
        if (item.type, item.id) in delivered:
            continue
        try:
            path = manifest_path(item.type, item.id)
            result.append(HubPluginManifest.model_validate(_read_json(path)))
        except Exception:
            continue
    result.extend(manifest for _provider, manifest in delivered.values())
    return result


# ── Scene suites, as the page routes read them ────────────────────────────────
#
# The scene gate runs on every request a scene page makes (its source, its bundle, each asset,
# its data and its server code) and the navigation on every listing.  What they need of the
# catalog -- which suite ships a workspace, whether that suite is installed in full, the
# workspace it opens -- changes only when plugins do.  Taken from the catalog snapshot it costs
# making sure the snapshot is current first, a stat of every plugin and its manifest
# (_catalog_entries_cache_key): whoever adds or removes a plugin (the skill, workflow, agent and
# tool pages, the CLI, another worker) tells the catalog nothing.
#
# So the scene suites are read from a current snapshot once, together with the files that
# reading depends on: the hub's listings, the install records, each suite's manifest and
# installed copy and, per suite, the folders and manifests of its parts.  It serves while those
# files are unchanged and nothing was installed, refreshed or provided meanwhile: a stat per file
# of the scene suites, however many plugins there are.  (What the snapshot itself does not follow
# -- it is keyed by _catalog_entries_cache_key -- this reading does not follow either.)


class SceneSuite(NamedTuple):
    """A scene suite (a component the catalog lists) as the page routes read it."""

    id: str
    state: str
    # Installed here: a copy, or an install record (one whose copy is gone keeps its record until
    # the catalog is listed, see _resolve_install_path).
    installed: bool
    manifest: Optional[HubPluginManifest]  # None when it cannot be read
    workspaces: Optional[tuple[str, ...]]  # the workspaces it ships; None when that cannot be told


class _SceneView(NamedTuple):
    tokens: tuple
    files: tuple[str, ...]
    stamps: tuple
    # Suite id -> what its state follows of its parts: files, their stamps, the tool tree's signature (None: not watched).
    parts: dict
    suites: tuple[SceneSuite, ...]
    by_id: dict
    guided: dict  # suite id -> its catalog entry, when its state is read live (_with_guided_install_state)
    unreadable: frozenset


_SCENE_VIEWS: OrderedDict = OrderedDict()
_SCENE_VIEWS_LOCK = threading.Lock()  # bookkeeping only
_SCENE_VIEW_READING = threading.Lock()  # one reading at a time: those asking meanwhile take it
_SCENE_VIEW_ATTEMPTS = 3
_PART_FOLDER_KINDS = frozenset({"skill", "agent", "workflow", "webui"})


def _stamp(path: str) -> Optional[tuple[int, int, int]]:
    try:
        value = os.stat(path)
    except OSError:
        return None
    return (value.st_ino, value.st_mtime_ns, value.st_size)


def _stamps(paths: Iterable[str]) -> tuple:
    return tuple(_stamp(path) for path in paths)


def _scene_view_context() -> tuple:
    """What a reading of the scene suites is of: the hub roots, the plugin roots (the project
    directory is each request's own) and the install records."""
    return (
        str(get_bundled_hub_root()),
        tuple(map(str, extension_hub_roots())),
        str(local._user_plugins_root()),
        str(local._project_plugins_root()),
        str(local._record_path()),
    )


def _scene_view_tokens() -> tuple:
    """What moves for every suite at once and is kept in memory: an install, update, uninstall or
    refresh made here, a change to what every scene's gate reads (the scene clock: hub content
    changed, say), what the providers and the deployment offer."""
    from flocks.content.managed import ManagedContent
    from flocks.hub.scenes import clock as scene_clock

    return (_CATALOG_GENERATION, scene_clock.mark().versions[0], providers.signature(), ManagedContent.generation())


def _suite_files(entry: HubCatalogEntry) -> list[str]:
    """What a suite is read from: its manifest, and its copy (component.json) where it is installed
    and where it would be (a copy put in place or removed meanwhile)."""
    files: list[str] = []
    try:
        files.append(str(manifest_path("component", entry.id)))
    except Exception:
        pass  # listed by a provider (providers.signature) or by no hub root
    copies = [local.install_dir("component", entry.id, scope) for scope in ("global", "project")]
    if entry.installPath:
        copies.insert(0, Path(entry.installPath))
    for copy in copies:
        files.extend((str(copy), str(copy / "component.json")))
    return files


def _part_dependencies(
    manifest: Optional[HubPluginManifest],
    by_key: dict[tuple[str, str], HubCatalogEntry],
    records: dict[str, local.InstalledPluginRecord],
) -> tuple[tuple[str, ...], tuple, Optional[tuple]]:
    """What the catalog's state of a suite follows of the parts its manifest lists (see
    _build_catalog_entries): where each is found and, for those in folders of their own, where it
    would be installed, with the manifest the catalog stamps in each.  A tool is found anywhere in
    the tool tree: while one is not found the whole tree is watched for it.  One found is there
    while a payload is anywhere below its folder (local.has_install_payload): each folder below
    it, which an entry added or removed moves.  With their stamps now."""
    files: dict[str, None] = {}
    watch_tree = False
    for ref in getattr(manifest, "components", None) or ():
        kind, part_id = ref.type, ref.id
        if kind == "component":
            continue
        entry = by_key.get((kind, part_id))
        record = records.get(f"{kind}:{part_id}")
        places = [Path(path) for path in (getattr(entry, "installPath", None), getattr(record, "installPath", None)) if path]
        if kind in _PART_FOLDER_KINDS:
            places.extend(local.install_dir(kind, part_id, scope) for scope in ("global", "project"))
        elif not getattr(entry, "installPath", None):
            watch_tree = True
        for place in dict.fromkeys(places):  # the entry and the record name the same folder, mostly
            files.setdefault(str(place))
            if place.is_dir():
                for signature in _plugin_manifest_signature(kind, place):
                    files.setdefault(signature[0])
                if kind not in _PART_FOLDER_KINDS:
                    for folder, folders, _names in os.walk(place):
                        files.setdefault(folder)
                        # A linked folder is not walked (nor by the tool tree): the folder it points at is stamped.
                        files.update(dict.fromkeys(os.path.join(folder, name) for name in folders))
    paths = tuple(files)
    return paths, _stamps(paths), local.tool_discovery_signature() if watch_tree else None


def _read_scene_view() -> tuple[_SceneView, bool]:
    """The scene suites as a current catalog snapshot lists them, and whether nothing they were
    read from moved while they were read (one that moved serves once and is not kept).  Each file
    read directly is stamped first; what the snapshot was built from, before and after."""
    view = None
    for _attempt in range(_SCENE_VIEW_ATTEMPTS):
        tokens = _scene_view_tokens()
        files = [
            *(str(root / "index.json") for root in (get_bundled_hub_root(), *extension_hub_roots())),
            str(local._record_path()),
        ]
        stamps = list(_stamps(files))
        try:
            records = local.load_installed_records()
        except Exception:
            records = {}
        key = _catalog_entries_cache_key()
        entries = _catalog_entries_snapshot()
        components = [entry for entry in entries if entry.type == "component"]
        suite_files = list(dict.fromkeys(path for entry in components for path in _suite_files(entry)))
        files.extend(suite_files)
        stamps.extend(_stamps(suite_files))
        by_key = {(entry.type, entry.id): entry for entry in entries}
        recorded = {record.id for record in records.values() if record.type == "component"}
        suites: list[SceneSuite] = []
        parts: dict[str, tuple] = {}
        guided: dict[str, HubCatalogEntry] = {}
        for entry in components:
            try:
                manifest: Optional[HubPluginManifest] = load_manifest("component", entry.id)
            except Exception:
                manifest = None
            workspaces = _suite_webui_refs(entry, manifest)
            suites.append(SceneSuite(
                id=entry.id,
                state=entry.state,
                installed=bool(entry.installPath) or entry.id in recorded,
                manifest=manifest,
                workspaces=tuple(workspaces) if workspaces is not None else None,
            ))
            parts[entry.id] = _part_dependencies(manifest, by_key, records)
            if entry.guidedInstall is not None:
                guided[entry.id] = entry
        # Installed and its workspaces not told, or installed here and gone from the catalog altogether.
        unreadable = {suite.id for suite in suites if suite.installed and suite.workspaces is None}
        unreadable |= recorded - {entry.id for entry in components}
        view = _SceneView(
            tokens=tokens,
            files=tuple(files),
            stamps=tuple(stamps),
            parts=parts,
            suites=tuple(suites),
            by_id={suite.id: suite for suite in suites},
            guided=guided,
            unreadable=frozenset(unreadable),
        )
        if _scene_view_tokens() == tokens and _catalog_entries_cache_key() == key and _stamps(view.files) == view.stamps:
            return view, True
    return view, False


def _scene_view_current(view: _SceneView, suite_id: Optional[str]) -> bool:
    if _scene_view_tokens() != view.tokens or _stamps(view.files) != view.stamps:
        return False
    part = view.parts.get(suite_id) if suite_id is not None else None
    if part is None:
        return True
    files, stamps, tree = part
    return _stamps(files) == stamps and (tree is None or local.tool_discovery_signature() == tree)


def _scene_view(suite_id: Optional[str] = None) -> _SceneView:
    """The scene suites, read again when what they were read from moved (with *suite_id*: also
    what that suite's state follows of its parts)."""
    context = _scene_view_context()
    with _SCENE_VIEWS_LOCK:
        view = _SCENE_VIEWS.get(context)
    if view is not None and _scene_view_current(view, suite_id):
        return view
    with _SCENE_VIEW_READING:
        with _SCENE_VIEWS_LOCK:
            view = _SCENE_VIEWS.get(context)
        if view is not None and _scene_view_current(view, suite_id):
            return view
        view, settled = _read_scene_view()
        if settled:
            with _SCENE_VIEWS_LOCK:
                _SCENE_VIEWS[context] = view
                _SCENE_VIEWS.move_to_end(context)
                while len(_SCENE_VIEWS) > 8:
                    _SCENE_VIEWS.popitem(last=False)
        return view


def scene_suite(suite_id: str) -> Optional[SceneSuite]:
    """The scene suite *suite_id* as the catalog lists it now (None when it lists none): its state,
    whether it is installed here, its manifest, the workspaces it ships.  For what runs on every
    request a page makes (the scene gate): only what the suite and its parts are read from is
    looked at again."""
    view = _scene_view(suite_id)
    suite = view.by_id.get(suite_id)
    entry = view.guided.get(suite_id)
    if suite is not None and entry is not None:
        # Installed through a Rex conversation: the product's own readiness, read now.
        suite = suite._replace(state=_with_guided_install_state([entry])[0].state)
    return suite


def scene_suite_workspace_owners(excluded: Iterable[str] = ()) -> dict[str, str]:
    """Map each WebUI workspace id to the scene suite (component) that ships it.

    A suite's ``webui`` component ref carries the workspace id, so a workspace
    directory nobody in the catalog references (for example one left behind by
    a build of another branch) is simply absent from the result.  Suites in
    *excluded* (hidden from the reader) are left out: a workspace they reuse
    is owned by a suite the reader may see, or by none.
    """
    skip = set(excluded)
    owners: dict[str, str] = {}
    for suite in _scene_view().suites:
        if suite.id in skip:
            continue
        for workspace_id in suite.workspaces or ():
            owners.setdefault(workspace_id, suite.id)
    return owners


def scene_suite_workspace_owner_lists() -> dict[str, list[str]]:
    """Each WebUI workspace id → every scene suite (component) that ships it, in catalog order.

    Whoever asks: what a workspace serves depends on all its suites, the
    ones a reader may not see included (``scene_suite_workspace_owners``
    names one, for showing it).  Read from the scene suites' view, as
    ``scene_suite_workspace_owners`` is: it runs on every scene request.
    """
    owners: dict[str, list[str]] = {}
    for suite in _scene_view().suites:
        for workspace_id in suite.workspaces or ():
            owners.setdefault(workspace_id, []).append(suite.id)
    return owners


def _suite_webui_refs(entry: HubCatalogEntry, manifest: Optional[HubPluginManifest]) -> Optional[list[str]]:
    """The workspaces a suite ships: those of the copy installed here (its component.json: a newer
    version listed meanwhile may ship others, and the installed ones still run) and those of its
    manifest (None: it cannot be read); None when neither can be read."""
    found: Optional[list[str]] = None
    if entry.installPath:
        try:
            data = json.loads((Path(entry.installPath) / "component.json").read_text(encoding="utf-8"))
            refs = data.get("components") if isinstance(data, dict) else None
            if isinstance(refs, list):
                found = [str(ref.get("id")) for ref in refs if isinstance(ref, dict) and ref.get("type") == "webui" and ref.get("id")]
        except Exception:
            found = None
    if manifest is None:
        return found
    listed = [ref.id for ref in manifest.components if ref.type == "webui"]
    return list(dict.fromkeys([*(found or []), *listed]))


def unreadable_suites() -> set[str]:
    """Installed components whose workspaces cannot be told now (neither their manifest nor their
    installed copy can be read): a scene workspace no other suite owns may be one of theirs.

    Installed by the install record as well as by the files: a copy whose ``component.json`` is
    gone keeps its record until the catalog is listed (or it is uninstalled), and what it shipped
    may still be on disk -- see ``leftover_suite_workspaces`` for after that.  One only listed
    (announced, not installed here) ships nothing that is installed.  One installed here and no
    longer in the catalog at all: what it ships cannot be told either.
    """
    return set(_scene_view().unreadable)


def leftover_suite_workspaces() -> set[str]:
    """WebUI packages a suite installed here that is itself installed no longer (its record went
    with its copy, see ``_resolve_install_path``; an uninstall takes its parts along).  Their own
    install records still name the suite: whose they are is known, and that scene cannot be asked
    whether it is checked and switched on."""
    records = local.load_installed_records()
    suites = {record.id for record in records.values() if record.type == "component"}
    left: set[str] = set()
    for record in records.values():
        owner = record.installedBy or ""
        if record.type != "webui" or not owner.startswith("component:"):
            continue
        suite_id = owner.split(":", 1)[1]
        if suite_id not in suites and local.infer_local_install("component", suite_id) is None:
            left.add(record.id)
    return left


def _contains_any(values: Iterable[str], selected: Optional[list[str]]) -> bool:
    if not selected:
        return True
    value_set = {value.lower() for value in values}
    return any(item.lower() in value_set for item in selected)


def filter_catalog_entries(
    entries: Iterable[HubCatalogEntry],
    *,
    plugin_type: Optional[PluginType] = None,
    category: Optional[list[str]] = None,
    tags: Optional[list[str]] = None,
    use_cases: Optional[list[str]] = None,
    state: Optional[list[str]] = None,
    trust: Optional[list[str]] = None,
    risk: Optional[list[str]] = None,
    q: Optional[str] = None,
) -> list[HubCatalogEntry]:
    query = (q or "").strip().lower()

    def keep(entry: HubCatalogEntry) -> bool:
        if plugin_type and entry.type != plugin_type:
            return False
        if category and entry.category not in category:
            return False
        if not _contains_any(entry.tags, tags):
            return False
        if not _contains_any(entry.useCases, use_cases):
            return False
        if state and entry.state not in state:
            return False
        if trust and entry.trust not in trust:
            return False
        if risk and entry.riskLevel not in risk:
            return False
        if query:
            haystack = " ".join(
                [
                    entry.id,
                    entry.name,
                    entry.nameCn or "",
                    entry.description,
                    entry.descriptionCn or "",
                    entry.author or "",
                    entry.category,
                    *entry.tags,
                    *entry.useCases,
                ]
            ).lower()
            if query not in haystack:
                return False
        return True

    return [entry for entry in entries if keep(entry)]


def list_catalog(
    *,
    plugin_type: Optional[PluginType] = None,
    category: Optional[list[str]] = None,
    tags: Optional[list[str]] = None,
    use_cases: Optional[list[str]] = None,
    state: Optional[list[str]] = None,
    trust: Optional[list[str]] = None,
    risk: Optional[list[str]] = None,
    q: Optional[str] = None,
) -> list[HubCatalogEntry]:
    return filter_catalog_entries(
        _with_guided_install_state(_catalog_entries_snapshot()),
        plugin_type=plugin_type,
        category=category,
        tags=tags,
        use_cases=use_cases,
        state=state,
        trust=trust,
        risk=risk,
        q=q,
    )


def category_counts(
    hidden: Iterable[tuple[str, str]] = (), entries: Optional[list[HubCatalogEntry]] = None,
) -> dict:
    """The taxonomy with how many plugins carry each value; ``hidden`` ``(type, id)`` are not counted.

    *entries*: the catalog as already read (a caller that reads who may see what after the catalog
    passes it, so both answer for the same moment); read here otherwise.
    """
    taxonomy = load_taxonomy().model_dump(mode="json")
    excluded = set(hidden)
    entries = [entry for entry in (list_catalog() if entries is None else entries) if (entry.type, entry.id) not in excluded]

    def count_by(attr: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in entries:
            values = getattr(entry, attr)
            if isinstance(values, str):
                values = [values]
            for value in values:
                counts[value] = counts.get(value, 0) + 1
        return counts

    taxonomy["counts"] = {
        "type": count_by("type"),
        "category": count_by("category"),
        "tags": count_by("tags"),
        "useCases": count_by("useCases"),
        "state": count_by("state"),
        "trust": count_by("trust"),
        "riskLevel": count_by("riskLevel"),
    }
    return taxonomy
