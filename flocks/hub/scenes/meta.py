"""What a suite's own files say about it as a scene.

* the ``scene`` block of its component manifest: the business category the
  SOC menu files it under, its place among the built-in scenes, its icon and
  whether it is open yet (``availability: comingSoon`` lists it as a preview);
* its parts (the component refs) and whether one of them is a WebUI;
* the configuration it declares (``config.schema.json`` next to the
  manifest, or ``scene.config`` inline or naming another file);
* its README and the version history in its CHANGELOG.

Nothing here is required: a suite with none of it is listed uncategorised, in
catalog order, open, with no declared configuration and no history.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError

from flocks.hub.models import HubPluginManifest
from flocks.hub.paths import safe_relative_path
from flocks.hub.scenes.models import SceneCapability, SceneConfigDeclaration, SceneMeta
from flocks.utils.log import Log

log = Log.create(service="hub.scenes.meta")

CONFIG_DECLARATION_FILE = "config.schema.json"
README_FILE = "README.md"
CHANGELOG_FILE = "CHANGELOG.md"
MAX_TEXT_BYTES = 512_000

# Display names of the part types, in the order the scene manager lists them.
COMPOSITION_LABELS: dict[str, str] = {
    "skill": "Skill",
    "agent": "Agent",
    "workflow": "Workflow",
    "tool": "Tool",
    "device": "Device",
    "webui": "WebUI",
}
_RECOGNIZED_TYPES = {"tool", "agent"}
# The business category of a scene that names none in its scene block, from the
# taxonomy domain its manifest declares (the spec's packages declare one).
DOMAIN_CATEGORIES: dict[str, tuple[str, str]] = {
    "security-ops": ("安全运营", "Security operations"),
    "it-ops": ("IT 运维", "IT operations"),
    "devops": ("研发运维", "DevOps"),
}


def scene_block(manifest: HubPluginManifest) -> dict[str, Any]:
    extra = getattr(manifest, "model_extra", None) or {}
    block = extra.get("scene")
    return block if isinstance(block, dict) else {}


def scene_meta(manifest: HubPluginManifest) -> SceneMeta:
    block = scene_block(manifest)
    refs = [ref for ref in manifest.components if ref.type != "component"]
    types = []
    for kind in COMPOSITION_LABELS:
        if any(ref.type == kind for ref in refs):
            types.append(kind)
    workspace_id = next((ref.id for ref in refs if ref.type == "webui"), None)
    order = block.get("order")
    availability = block.get("availability")
    category, category_en = _text(block.get("category")), _text(block.get("categoryEn"))
    if category is None:
        domain = next((DOMAIN_CATEGORIES[item] for item in manifest.domains if item in DOMAIN_CATEGORIES), None)
        if domain is not None:
            category, category_en = domain
    return SceneMeta(
        category=category,
        categoryEn=category_en,
        order=order if isinstance(order, int) and not isinstance(order, bool) else None,
        icon=_text(block.get("icon")),
        availability="comingSoon" if availability == "comingSoon" else "available",
        composition=types,
        hasWebui=workspace_id is not None,
        workspaceId=workspace_id,
    )


def capabilities(manifest: HubPluginManifest, names: Optional[dict[tuple[str, str], str]] = None) -> list[SceneCapability]:
    names = names or {}
    result = []
    for ref in manifest.components:
        if ref.type == "component":
            continue
        result.append(SceneCapability(
            type=ref.type,
            id=ref.id,
            name=names.get((ref.type, ref.id)),
            optional=ref.optional,
            recognized=ref.type in _RECOGNIZED_TYPES,
        ))
    return result


def _text(value: Any) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return value.strip()[:64]
    return None


# ── configuration declaration ────────────────────────────────────────────────


class DeclarationResult(BaseModel):
    """What the suite declares about its configuration.

    ``declared`` False: no declaration at all (a suite from before
    declarations: it keeps working as it did, and nothing is asked).
    ``error`` set: a declaration that cannot be read; it blocks saving.
    """

    declared: bool = False
    declaration: Optional[SceneConfigDeclaration] = None
    error: Optional[str] = None
    source: Optional[str] = None


def declares_inline(manifest: HubPluginManifest) -> bool:
    """The manifest itself carries the declaration (no file of the package needs reading)."""
    return isinstance(scene_block(manifest).get("config"), dict)


def read_declaration_file(root: Optional[Path]) -> DeclarationResult:
    """The declaration file at the root of an installed copy (its manifest is not there)."""
    if root is None or not (root / CONFIG_DECLARATION_FILE).is_file():
        return DeclarationResult()
    try:
        raw = json.loads((root / CONFIG_DECLARATION_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return DeclarationResult(declared=True, error=f"配置声明无法读取：{exc}", source=CONFIG_DECLARATION_FILE)
    return parse_declaration(raw, CONFIG_DECLARATION_FILE)


def read_declaration(manifest: HubPluginManifest, root: Optional[Path]) -> DeclarationResult:
    block = scene_block(manifest)
    inline = block.get("config")
    if isinstance(inline, dict):
        return parse_declaration(inline, "manifest.json#scene.config")
    if root is None:
        return DeclarationResult()
    relative = inline if isinstance(inline, str) and inline.strip() else CONFIG_DECLARATION_FILE
    try:
        path = root / safe_relative_path(relative)
    except ValueError:
        return DeclarationResult(declared=True, error=f"配置声明路径不安全：{relative}", source=relative)
    if not path.is_file():
        if isinstance(inline, str) and inline.strip():
            return DeclarationResult(declared=True, error=f"配置声明文件不存在：{relative}", source=relative)
        return DeclarationResult()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return DeclarationResult(declared=True, error=f"配置声明无法读取：{exc}", source=relative)
    return parse_declaration(raw, relative)


def parse_declaration(raw: Any, source: str) -> DeclarationResult:
    if not isinstance(raw, dict):
        return DeclarationResult(declared=True, error="配置声明应为 JSON 对象", source=source)
    try:
        declaration = SceneConfigDeclaration.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(part) for part in first.get("loc", ()))
        return DeclarationResult(declared=True, error=f"配置声明格式不对：{where} {first.get('msg', '')}".strip(), source=source)
    keys = [field.key for field in declaration.fields]
    duplicated = sorted({key for key in keys if keys.count(key) > 1})
    if duplicated:
        return DeclarationResult(declared=True, error=f"配置字段重复：{', '.join(duplicated)}", source=source)
    for field in declaration.fields:
        if field.type in {"enum", "multiEnum"} and not field.options:
            return DeclarationResult(declared=True, error=f"选择型字段 {field.key} 没有选项", source=source)
        if field.dependsOn and field.dependsOn not in keys:
            return DeclarationResult(declared=True, error=f"字段 {field.key} 依赖的 {field.dependsOn} 不存在", source=source)
        if field.pattern:
            try:
                re.compile(field.pattern)
            except re.error:
                return DeclarationResult(declared=True, error=f"字段 {field.key} 的格式规则无效", source=source)
    return DeclarationResult(declared=True, declaration=declaration, source=source)


# ── README and version history ───────────────────────────────────────────────


def read_text_file(root: Optional[Path], name: str) -> Optional[str]:
    """A text file at the root of the suite's directory, by its exact name."""
    if root is None or not root.is_dir():
        return None
    # The exact name: a readme.md does not stand in for README.md.
    match = next((child for child in root.iterdir() if child.name == name and child.is_file()), None)
    if match is None:
        return None
    try:
        data = match.read_bytes()[:MAX_TEXT_BYTES]
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


class VersionChange(BaseModel):
    version: str
    date: Optional[str] = None
    title: str = ""
    changes: list[str] = Field(default_factory=list)
    configImpact: Optional[str] = None
    dependencyImpact: Optional[str] = None


_VERSION_RE = re.compile(r"v?(\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.]+)?)")
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_CONFIG_PREFIXES = ("配置影响", "config impact", "configuration impact")
_DEPENDENCY_PREFIXES = ("组成与依赖", "依赖", "dependencies", "composition")


def parse_changelog(text: Optional[str]) -> list[VersionChange]:
    """Version entries of a CHANGELOG.md, newest first.

    Each ``## <version> <date> <title>`` heading starts an entry (version and
    date in any order, separated by spaces, ``·``, ``-``, ``|`` or brackets);
    bullets under it are the changes, and lines starting with 配置影响 or
    组成与依赖 carry those impacts.
    """
    if not text:
        return []
    entries: list[VersionChange] = []
    current: Optional[VersionChange] = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            heading = line[3:].strip()
            version_match = _VERSION_RE.search(heading)
            if not version_match:
                current = None
                continue
            date_match = _DATE_RE.search(heading)
            title = heading
            for part in filter(None, [version_match.group(0), date_match.group(0) if date_match else None]):
                title = title.replace(part, " ", 1)
            title = re.sub(r"^[\s·|\-–—:：()（）\[\]]+|[\s·|\-–—:：()（）\[\]]+$", "", re.sub(r"\s+", " ", title))
            current = VersionChange(
                version=version_match.group(1),
                date=date_match.group(1) if date_match else None,
                title=title,
            )
            entries.append(current)
            continue
        if current is None or not line or line.startswith("#"):
            continue
        lowered = line.lower().lstrip("-*• ").strip()
        if lowered.startswith(_CONFIG_PREFIXES):
            current.configImpact = _after_colon(line)
            continue
        if lowered.startswith(_DEPENDENCY_PREFIXES):
            current.dependencyImpact = _after_colon(line)
            continue
        if line[:1] in {"-", "*", "•"} or re.match(r"^\d+[.)]\s", line):
            current.changes.append(re.sub(r"^([-*•]|\d+[.)])\s*", "", line))
        elif not current.title:
            current.title = line
    return sorted(entries, key=lambda entry: _version_key(entry.version), reverse=True)


def _after_colon(line: str) -> str:
    text = line.lstrip("-*• ").strip()
    for separator in ("：", ":"):
        if separator in text:
            return text.split(separator, 1)[1].strip()
    return text


def _version_key(value: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", value or "")
    return tuple(int(part) for part in parts) if parts else (0,)


def version_key(value: Optional[str]) -> tuple[int, ...]:
    return _version_key(value or "")
