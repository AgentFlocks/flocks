"""Which plugin a name, a tool or a file belongs to, and what kind of plugin it is.

A plugin is named the way the rest of Flocks names it: a skill and an agent by
their name, a workflow by its directory (its id), a tool or device plugin by
its directory under ``tools/`` (the hub's id), a WebUI package and a scene
suite by their hub id.

What kind of plugin it is decides who may change it:

* official -- shipped with the deployment or installed from the hub; only
  admins change it;
* personal -- created by a user, who owns it (the rule names the owner);
* enterprise -- everything else made locally (before plugins had owners, or
  handed over from a personal plugin); admins change it, and members only
  when it runs no code and they were given edit rights.

Built-in agents and tools (``rex``, ``bash`` ...) are part of Flocks, not
plugins: no rule applies to them.
"""

from __future__ import annotations

import inspect
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, NamedTuple, Optional

from flocks.utils.log import Log

log = Log.create(service="plugin_access.resolve")

_CODE_SUFFIXES = {".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".rb", ".pl", ".bat", ".cmd", ".php"}
_TOOL_GROUPS = {"api", "device", "mcp", "generated", "python"}
_SCAN_LIMIT = 400  # files looked at when telling whether a plugin carries code


class PluginRef(NamedTuple):
    type: str
    id: str


@dataclass
class PluginInfo:
    type: str
    id: str
    name: str
    has_code: bool
    risk: str = "low"
    path: Optional[str] = None
    #: Tools (and skills) a composite plugin declares it calls (agents: their tool list).
    declared_tools: list[str] = field(default_factory=list)
    declared_skills: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Roots
# ---------------------------------------------------------------------------


def _resolved(path: Path | str) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def user_plugins_root() -> Path:
    from flocks.config.config import get_user_plugins_root

    return _resolved(get_user_plugins_root())


def project_dir() -> Path:
    try:
        from flocks.project.instance import Instance

        directory = Instance.get_directory()
        if directory:
            return _resolved(directory)
    except Exception:
        pass
    return _resolved(os.getcwd())


def project_plugins_root() -> Path:
    return project_dir() / ".flocks" / "plugins"


def _source_plugins_root() -> Optional[Path]:
    """The plugins shipped next to the Flocks sources (a source checkout)."""
    try:
        import flocks

        root = _resolved(Path(flocks.__file__).parent.parent / ".flocks" / "plugins")
        return root if root.is_dir() else None
    except Exception:
        return None


def plugin_roots() -> list[tuple[Path, bool]]:
    """(root, shipped) for every plugins directory: shipped roots hold official content."""
    roots: list[tuple[Path, bool]] = [(user_plugins_root(), False), (project_plugins_root(), True)]
    source = _source_plugins_root()
    if source is not None and all(source != root for root, _ in roots):
        roots.append((source, True))
    return roots


def _legacy_workflow_roots() -> list[tuple[Path, bool]]:
    from flocks.config.config import get_flocks_root

    home = _resolved(get_flocks_root())
    project = project_dir() / ".flocks"
    return [
        (home / "plugins" / "workflow", False),
        (home / "workflow", False),
        (project / "plugins" / "workflow", True),
        (project / "workflow", True),
    ]


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Hub records (what was installed from the hub is official)
# ---------------------------------------------------------------------------

_records_cache: tuple[float, set[tuple[str, str]]] = (0.0, set())


def hub_installed() -> set[tuple[str, str]]:
    global _records_cache
    stamp, cached = _records_cache
    if time.monotonic() - stamp < 5.0:
        return cached
    try:
        from flocks.hub.local import load_installed_records

        records = {(str(record.type), str(record.id)) for record in load_installed_records().values()}
    except Exception as exc:
        log.debug("plugin_access.hub_records_unreadable", {"error": str(exc)})
        records = set()
    _records_cache = (time.monotonic(), records)
    return records


# ---------------------------------------------------------------------------
# Skills and agents: name <-> directory
# ---------------------------------------------------------------------------


@dataclass
class _Located:
    name: str
    directory: Optional[Path]
    official: bool


_skill_cache: tuple[float, dict[str, "_Located"]] = (0.0, {})


async def skill_index() -> dict[str, _Located]:
    """Every skill Flocks loads, by name (cached for a few seconds)."""
    global _skill_cache
    stamp, cached = _skill_cache
    if cached and time.monotonic() - stamp < 5.0:
        return cached
    from flocks.skill.skill import Skill

    located: dict[str, _Located] = {}
    hub = hub_installed()
    for skill in await Skill.all():
        directory = _resolved(skill.location).parent if skill.location else None
        source = str(skill.source or "")
        if source == "user":
            official = directory is not None and ("skill", directory.name) in hub
        else:
            # Shipped with the deployment (built-in, project) or managed by it.
            official = source not in {"claude"}
        located[skill.name] = _Located(skill.name, directory, official)
    _skill_cache = (time.monotonic(), located)
    return located


def _skill_name_in(directory: Path) -> Optional[str]:
    skill_md = directory / "SKILL.md"
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return None
    return frontmatter_name(text)


def frontmatter_name(text: str) -> Optional[str]:
    """``name:`` of a SKILL.md front matter, None without one."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    block = text[3:end] if end != -1 else ""
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("name:"):
            value = stripped[len("name:"):].strip().strip("\"'").strip()
            return value or None
    return None


_agent_cache: tuple[float, dict[str, _Located]] = (0.0, {})


def agent_index() -> dict[str, _Located]:
    """Plugin agents by name (built-in agents are not plugins and are left out)."""
    global _agent_cache
    stamp, cached = _agent_cache
    if time.monotonic() - stamp < 5.0:
        return cached
    located: dict[str, _Located] = {}
    hub = hub_installed()
    try:
        from flocks.agent.agent_factory import _agent_search_dirs, _iter_agent_dirs, agent_definitions

        sources = {_resolved(scan_dir): source for scan_dir, _native, source in _agent_search_dirs()}
        for name, yaml_path in agent_definitions():
            directory = _resolved(yaml_path).parent
            source = next(
                (value for root, value in sources.items() if _is_within(directory, root)),
                "extra",
            )
            if source == "builtin" or name in located:
                continue
            if source == "user":
                official = (("agent", directory.name) in hub) or (("agent", name) in hub)
            else:
                official = source == "project"
            located[name] = _Located(name, directory, official)
        _ = _iter_agent_dirs  # imported for its module's side effects only
    except Exception as exc:
        log.debug("plugin_access.agent_scan_failed", {"error": str(exc)})
    _agent_cache = (time.monotonic(), located)
    return located


async def storage_agent_names() -> set[str]:
    """Agents created on the agents page (kept in storage, not as files)."""
    try:
        from flocks.storage.storage import Storage

        return {str(key).rsplit("/", 1)[-1] for key in await Storage.list_keys("agent/custom/")}
    except Exception:
        return set()


def _agent_name_in(directory: Path) -> Optional[str]:
    for suffix in ("agent.yaml", "agent.yml"):
        path = directory / suffix
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            import yaml

            data = yaml.safe_load(text) or {}
            name = data.get("name") if isinstance(data, dict) else None
            return str(name).strip() if name else directory.name
        except Exception:
            return directory.name
    return None


def invalidate() -> None:
    global _agent_cache, _records_cache, _tool_cache, _skill_cache
    _skill_cache = (0.0, {})
    _agent_cache = (0.0, {})
    _records_cache = (0.0, set())
    _tool_cache = (None, {})
    _code_cache.clear()


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


@dataclass
class PathPlugin:
    """A plugin a file belongs to, as far as the file tells."""

    type: str
    directory: Path
    #: The directory's name: the plugin's id for every type but skills and agents.
    dir_id: str
    shipped: bool
    #: True when the path is the plugin's own directory or below it; False when
    #: it is a container (``skills/``) whose change touches no single plugin.
    inside: bool = True


def plugin_for_path(path: Path | str) -> Optional[PathPlugin]:
    """The plugin directory a path lies in, None outside every plugins directory."""
    target = _resolved(path)
    for root, shipped in plugin_roots():
        if not _is_within(target, root):
            continue
        parts = target.relative_to(root).parts
        if not parts:
            return None
        head = parts[0]
        if head == "skills" and len(parts) >= 2:
            return PathPlugin("skill", root / "skills" / parts[1], parts[1], shipped)
        if head == "agents" and len(parts) >= 2:
            first = root / "agents" / parts[1]
            if len(parts) >= 3 and not (first / "agent.yaml").is_file() and (first / parts[2]).is_dir():
                # A collection pack: agents/<pack>/<agent>/...
                return PathPlugin("agent", first / parts[2], parts[2], shipped)
            name = parts[1]
            if len(parts) == 2 and Path(name).suffix in {".yaml", ".yml"}:
                return PathPlugin("agent", first, Path(name).stem, shipped)
            return PathPlugin("agent", first, name, shipped)
        if head == "workflows" and len(parts) >= 2:
            return PathPlugin("workflow", root / "workflows" / parts[1], parts[1], shipped)
        if head == "components" and len(parts) >= 2:
            return PathPlugin("component", root / "components" / parts[1], parts[1], shipped)
        if head == "contracts" and len(parts) >= 3 and parts[1] == "webui":
            return PathPlugin("webui", root / "contracts" / "webui" / parts[2], parts[2], shipped)
        if head == "tools" and len(parts) >= 2:
            group = parts[1]
            if group in _TOOL_GROUPS:
                if len(parts) < 3:
                    return None
                entry = parts[2]
                kind = "device" if group == "device" else "tool"
                entry_id = Path(entry).stem if Path(entry).suffix in {".yaml", ".yml", ".py"} else entry
                return PathPlugin(kind, root / "tools" / group / entry, entry_id, shipped)
            entry_id = Path(group).stem if Path(group).suffix in {".yaml", ".yml", ".py"} else group
            return PathPlugin("tool", root / "tools" / group, entry_id, shipped)
        return None
    for root, shipped in _legacy_workflow_roots():
        if _is_within(target, root):
            parts = target.relative_to(root).parts
            if parts:
                return PathPlugin("workflow", root / parts[0], parts[0], shipped)
    return None


async def skill_root_dirs() -> list[Path]:
    """Directories that hold skill directories (besides the plugins roots)."""
    roots: set[Path] = set()
    for located in (await skill_index()).values():
        if located.directory is not None:
            roots.add(located.directory.parent)
    return sorted(roots)


async def resolve_path(path: Path | str, *, content: Optional[str] = None) -> Optional[tuple[PluginRef, PathPlugin]]:
    """The plugin (by its runtime id) a file belongs to, None for any other file.

    *content* is what is about to be written there: a new skill's SKILL.md
    names the skill before the file exists.
    """
    target = _resolved(path)
    found = plugin_for_path(target)
    if found is None:
        # Skills load from more places than the plugins roots (.claude/skills,
        # <flocks root>/skills): a file in a loaded skill's directory belongs to it.
        skills = await skill_index()
        for located in skills.values():
            if located.directory is not None and _is_within(target, located.directory):
                return PluginRef("skill", located.name), PathPlugin(
                    "skill", located.directory, located.directory.name, located.official
                )
        for root in await skill_root_dirs():
            if _is_within(target, root) and target != root:
                parts = target.relative_to(root).parts
                directory = root / parts[0]
                name = _new_skill_name(directory, target, content)
                return PluginRef("skill", name), PathPlugin("skill", directory, parts[0], False)
        return None
    if found.type == "skill":
        return PluginRef("skill", _new_skill_name(found.directory, target, content)), found
    if found.type == "agent":
        name = _agent_name_in(found.directory) if found.directory.is_dir() else None
        if name is None and found.directory.suffix in {".yaml", ".yml"} and found.directory.is_file():
            name = found.dir_id
        if name is None and content and target.name in {"agent.yaml", "agent.yml"}:
            try:
                import yaml

                data = yaml.safe_load(content) or {}
                if isinstance(data, dict) and data.get("name"):
                    name = str(data["name"]).strip()
            except Exception:
                name = None
        return PluginRef("agent", name or found.dir_id), found
    return PluginRef(found.type, found.dir_id), found


def _new_skill_name(directory: Path, target: Path, content: Optional[str]) -> str:
    name = _skill_name_in(directory) if directory.is_dir() else None
    if name is None and content is not None and target.name == "SKILL.md":
        name = frontmatter_name(content)
    return name or directory.name


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

_tool_cache: tuple[Optional[Any], dict[str, PluginRef]] = (None, {})


def _tool_definition_path(tool: Any, python_sources: dict[str, Path]) -> Optional[Path]:
    for attr in ("_yaml_path", "_definition_path"):
        value = getattr(tool, attr, None)
        if value:
            return Path(value)
    name = getattr(getattr(tool, "info", None), "name", None)
    if name and name in python_sources:
        return python_sources[name]
    handler = getattr(tool, "handler", None)
    if handler is not None:
        try:
            source_file = inspect.getsourcefile(handler)
            if source_file:
                return Path(source_file)
        except (TypeError, OSError):
            return None
    return None


def tool_plugins() -> dict[str, PluginRef]:
    """Tool name -> the tool or device plugin that provides it (built-in tools are left out)."""
    global _tool_cache
    from flocks.tool.registry import ToolRegistry

    revision = (getattr(ToolRegistry, "_revision", None), len(getattr(ToolRegistry, "_tools", {}) or {}))
    cached_revision, cached = _tool_cache
    if cached_revision == revision and cached_revision is not None:
        return cached
    try:
        from flocks.tool.tool_loader import discover_python_tool_sources

        python_sources = discover_python_tool_sources()
    except Exception:
        python_sources = {}
    mapping: dict[str, PluginRef] = {}
    for tool in list((getattr(ToolRegistry, "_tools", {}) or {}).values()):
        info = getattr(tool, "info", None)
        name = getattr(info, "name", None)
        if not name:
            continue
        source = str(getattr(info, "source", "") or "")
        if source in {"", "builtin"} and not getattr(tool, "_yaml_path", None):
            # Registered by Flocks itself unless its file lies in a plugins root.
            pass
        path = _tool_definition_path(tool, python_sources)
        if path is None:
            continue
        found = plugin_for_path(path)
        if found is not None and found.type in {"tool", "device"}:
            mapping[name] = PluginRef(found.type, found.dir_id)
    _tool_cache = (revision, mapping)
    return mapping


def runtime_ref(plugin_type: str, plugin_id: str) -> PluginRef:
    """The plugin a run checks for *plugin_id*.

    A workflow node names the tool it calls (``virustotal_ip_query``); the run checks the tool or
    device plugin that provides it (``tool:virustotal``).  A plugin's own id, and a tool Flocks
    itself provides, stay as they are.
    """
    if plugin_type == "tool" and _tool_directory(plugin_type, plugin_id)[0] is None:
        found = tool_plugins().get(plugin_id)
        if found is not None:
            return found
    return PluginRef(plugin_type, plugin_id)


# ---------------------------------------------------------------------------
# Describing a plugin
# ---------------------------------------------------------------------------

#: Directory -> (its mtime, when it was walked, whether it holds code).  The mtime only changes
#: for its own entries: a script added in a subdirectory is seen once the walk is this old.
_code_cache: dict[str, tuple[float, float, bool]] = {}
_CODE_CACHE_TTL = 30.0


def _directory_has_code(directory: Path) -> bool:
    if directory.is_file():
        return directory.suffix in _CODE_SUFFIXES
    if not directory.is_dir():
        return False
    try:
        stamp = directory.stat().st_mtime
    except OSError:
        return False
    key = str(directory)
    cached = _code_cache.get(key)
    now = time.monotonic()
    if cached is not None and cached[0] == stamp and now - cached[1] < _CODE_CACHE_TTL:
        return cached[2]
    found = False
    seen = 0
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"__pycache__", "node_modules"}]
        for filename in files:
            seen += 1
            if Path(filename).suffix in _CODE_SUFFIXES:
                found = True
                break
            if seen > _SCAN_LIMIT:
                break
        if found or seen > _SCAN_LIMIT:
            break
    _code_cache[key] = (stamp, now, found)
    return found


def workflow_has_code(workflow_json: Any) -> bool:
    """A workflow runs code when one of its nodes carries code (python nodes do by default)."""
    nodes = workflow_json.get("nodes") if isinstance(workflow_json, dict) else None
    if not isinstance(nodes, list):
        return False
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = str(node.get("type") or "python")
        if node_type == "python" or (isinstance(node.get("code"), str) and node.get("code").strip()):
            return True
    return False


def _workflow_file(directory: Path) -> Optional[Path]:
    path = directory / "workflow.json"
    return path if path.is_file() else None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _workflow_directory(workflow_id: str) -> Optional[Path]:
    for root, _shipped in plugin_roots():
        candidate = root / "workflows" / workflow_id
        if candidate.is_dir():
            return candidate
    for root, _shipped in _legacy_workflow_roots():
        candidate = root / workflow_id
        if candidate.is_dir():
            return candidate
    return None


def _tool_directory(plugin_type: str, plugin_id: str) -> tuple[Optional[Path], bool]:
    for root, shipped in plugin_roots():
        base = root / "tools"
        groups = ("device",) if plugin_type == "device" else ("api", "mcp", "generated", "python", "")
        for group in groups:
            parent = base / group if group else base
            for candidate in (
                parent / plugin_id, parent / f"{plugin_id}.yaml", parent / f"{plugin_id}.yml", parent / f"{plugin_id}.py",
            ):
                if candidate.exists():
                    return candidate, shipped
    return None, False


def tool_plugin_present(plugin_type: str, plugin_id: str) -> bool:
    """Whether a tool or device plugin of this id has a definition on disk, in any plugins root.

    A definition file under the id, or a directory of that name holding one: a provider
    directory whose tools were all deleted is no plugin any more.
    """
    for root, _shipped in plugin_roots():
        base = root / "tools"
        groups = ("device",) if plugin_type == "device" else ("api", "mcp", "generated", "python", "")
        for group in groups:
            parent = base / group if group else base
            if any((parent / f"{plugin_id}{suffix}").is_file() for suffix in (".yaml", ".yml", ".py")):
                return True
            if not group and plugin_id in _TOOL_GROUPS:
                continue  # tools/mcp, tools/api, ...: a category holding other plugins, not one of this name
            directory = parent / plugin_id
            if directory.is_dir() and any(child.is_file() and _entry_id(child) for child in _children(directory)):
                return True
    return False


async def describe(plugin_type: str, plugin_id: str, *, hub_entry: Any = None) -> PluginInfo:
    """What kind of plugin *plugin_id* is (a plugin Flocks cannot find: no path, no code found)."""
    if plugin_type == "skill":
        located = (await skill_index()).get(plugin_id)
        directory = located.directory if located else None
        return PluginInfo(
            "skill", plugin_id, plugin_id,
            has_code=bool(directory and _directory_has_code(directory)),
            risk=_hub_risk(hub_entry), path=str(directory) if directory else None,
        )
    if plugin_type == "agent":
        located = agent_index().get(plugin_id)
        tools: list[str] = []
        skills: list[str] = []
        try:
            from flocks.agent.registry import Agent

            agent = await Agent.get(plugin_id)
            if agent is not None:
                tools = list(agent.tools or [])
                skills = list(agent.skills or [])
        except Exception:
            pass
        return PluginInfo(
            "agent", plugin_id, plugin_id,
            has_code=bool(located and located.directory and _directory_has_code(located.directory)),
            risk=_hub_risk(hub_entry), path=str(located.directory) if located and located.directory else None,
            declared_tools=tools, declared_skills=skills,
        )
    if plugin_type == "workflow":
        directory = _workflow_directory(plugin_id)
        workflow_json = _read_json(_workflow_file(directory)) if directory and _workflow_file(directory) else None
        name = plugin_id
        if isinstance(workflow_json, dict):
            name = str(workflow_json.get("name") or plugin_id)
        meta = _read_json(directory / "meta.json") if directory else None
        if isinstance(meta, dict) and meta.get("name"):
            name = str(meta["name"])
        return PluginInfo(
            "workflow", plugin_id, name,
            has_code=workflow_has_code(workflow_json) or bool(directory and _has_code_files(directory)),
            risk=_hub_risk(hub_entry, default="medium"), path=str(directory) if directory else None,
        )
    if plugin_type in {"tool", "device"}:
        directory, _shipped = _tool_directory(plugin_type, plugin_id)
        return PluginInfo(
            plugin_type, plugin_id, plugin_id,
            has_code=True,
            risk="high" if plugin_type == "device" else _hub_risk(hub_entry),
            path=str(directory) if directory else None,
        )
    # webui pages and scene suites carry code (page scripts, server code).
    return PluginInfo(
        plugin_type, plugin_id, plugin_id, has_code=True, risk=_hub_risk(hub_entry),
    )


def _entry_id(entry: Path) -> Optional[str]:
    """A plugin's id from its entry under ``tools/`` (a directory, or a .yaml/.py file), as plugin_for_path names it."""
    if entry.name.startswith((".", "_")) or entry.name.endswith(".handler.py"):
        return None  # a .handler.py is a YAML tool's script, not a tool (the loader skips it too)
    if entry.is_dir():
        return entry.name
    if entry.is_file() and entry.suffix in {".yaml", ".yml", ".py"}:
        return entry.stem
    return None


def _children(directory: Path) -> list[Path]:
    try:
        return sorted(directory.iterdir()) if directory.is_dir() else []
    except OSError:
        return []


def _listed_workflows() -> dict[str, Path]:
    """The workflows the workflow page lists (its directories and rules), by id, with their directory."""
    from flocks.workflow.fs_store import is_managed_workflow, read_workflow_dir, workflow_scan_dirs
    from flocks.workflow.visibility import is_hidden_workflow_data

    listed: dict[str, Path] = {}
    # Lowest priority first: a later root's definition wins; a directory without one (a leftover
    # config.json) or with a hidden one leaves an earlier definition listed, as on the page.
    for root, source in workflow_scan_dirs():
        for entry in _children(root):
            if not entry.is_dir() or is_managed_workflow(entry.name):
                continue  # the deployment's own copy replaces a local one
            try:
                data = read_workflow_dir(entry, entry.name, source)
            except Exception:
                data = None
            if data is not None and not is_hidden_workflow_data(data):
                listed[entry.name] = entry
    return listed


async def local_plugins() -> list[tuple[PluginRef, Optional[Path]]]:
    """Every skill, agent, workflow, tool and device made locally that Flocks has, with its directory.

    Made locally: not shipped with the deployment, not installed from the hub -- created on the pages
    or through Rex, imported, or copied in by hand, whether or not a rule names an owner (plugins
    made before the rules were on have none).  Agents created on the agents page have no directory.
    """
    found: list[tuple[PluginRef, Optional[Path]]] = []
    for located in (await skill_index()).values():
        if not located.official:
            found.append((PluginRef("skill", located.name), located.directory))
    for located in agent_index().values():
        if not located.official:
            found.append((PluginRef("agent", located.name), located.directory))
    found.extend((PluginRef("agent", name), None) for name in sorted(await storage_agent_names()))
    hub = hub_installed()
    found.extend(
        (PluginRef("workflow", workflow_id), directory)
        for workflow_id, directory in _listed_workflows().items()
        if ("workflow", workflow_id) not in hub
    )
    for root, shipped in plugin_roots():
        if shipped:
            continue
        tools = root / "tools"
        for entry in _children(tools):
            groups = [entry] if entry.name in _TOOL_GROUPS else []
            entries = [child for group in groups for child in _children(group)] if groups else [entry]
            kind = "device" if entry.name == "device" else "tool"
            for item in entries:
                plugin_id = _entry_id(item)
                if plugin_id and (kind, plugin_id) not in hub:
                    found.append((PluginRef(kind, plugin_id), item))
    return found


def is_code_file(path: Path) -> bool:
    """A file a plugin runs (a script or a module), by its name."""
    return path.suffix.lower() in _CODE_SUFFIXES


def _has_code_files(directory: Path) -> bool:
    """Code besides workflow.json in a workflow's directory (helper modules)."""
    try:
        return any(child.suffix in _CODE_SUFFIXES for child in directory.iterdir() if child.is_file())
    except OSError:
        return False


def _hub_risk(entry: Any, default: str = "low") -> str:
    value = getattr(entry, "riskLevel", None) if entry is not None else None
    return str(value or default)


def unique(refs: Iterable[PluginRef]) -> list[PluginRef]:
    seen: set[PluginRef] = set()
    ordered: list[PluginRef] = []
    for ref in refs:
        if ref not in seen:
            seen.add(ref)
            ordered.append(ref)
    return ordered
