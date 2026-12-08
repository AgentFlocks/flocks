#!/usr/bin/env python3
"""生成一个可以直接提交检查的 Flocks 场景包目录。

只在 --out 下新建 <场景ID>/ 一个目录，不连服务端、不写 Hub。生成后由 Rex 补
README 和页面，再用 scene_package action="submit" 走上传的同一套检查。

    python3 create.py --out <目录> --name 场景名称 [--description 用途] [--id 场景ID]
                      [--category 业务分类] [--ref 类型:ID ...] [--no-webui] [--version 1.0.0]

不做「把已有页面整理成场景」：页面按 ID 全局查找，搬过来要换 ID，而页面代码引用自己 ID
的写法太多（页面地址、工作区地址、页面接口、SDK 调用、访问契约），脚本改不全。要复用已有
页面时，新建场景后由 Rex 读原代码、按新页面 ID 改写进新页面。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

# 和场景上传检查（flockspro.scenes.validate）同一套规则。
SUITE_ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
VERSION_RE = re.compile(
    r"^[0-9]{1,6}(\.[0-9]{1,6}){0,3}(-[0-9A-Za-z][0-9A-Za-z.-]{0,31})?(\+[0-9A-Za-z][0-9A-Za-z.-]{0,31})?$"
)
REF_TYPES = ("skill", "agent", "workflow", "tool", "device")
CATEGORY = "workflow-automation"  # 受控词表里的类别；SOC 菜单的分组另由 scene.category 决定
COMPAT = {"flocks": ">=0.8.0", "os": ["darwin", "linux", "windows"]}
AUTHOR = "Flocks"


def fail(message: str) -> None:
    sys.exit(message)


def checked_name(value: str) -> str:
    name = unicodedata.normalize("NFC", (value or "").strip())
    if not 1 <= len(name) <= 64 or any(unicodedata.category(c).startswith("C") for c in name):
        fail("场景名称须为 1 至 64 个可显示字符。")
    return name


def checked_text(value: str, limit: int = 200) -> str:
    text = unicodedata.normalize("NFC", (value or "").strip())
    text = "".join(c for c in text if not unicodedata.category(c).startswith("C"))
    return text[:limit]


def suite_id_for(name: str, explicit: str | None) -> str:
    if explicit:
        ident = explicit.strip()
    else:
        words = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        ident = words if len(words) >= 3 and words.isascii() else "scene-" + hashlib.sha256(name.casefold().encode()).hexdigest()[:10]
    if not SUITE_ID_RE.fullmatch(ident) or len(ident) > 64:
        fail(f"场景 ID 只能用小写字母、数字和连字符（最长 64 位）：{ident}")
    return ident


def parse_refs(values: list[str]) -> list[dict]:
    refs, seen = [], set()
    for value in values:
        kind, _, ident = value.partition(":")
        kind, ident = kind.strip(), ident.strip()
        if kind not in REF_TYPES or not PLUGIN_ID_RE.fullmatch(ident):
            fail(f"--ref 要写成 类型:ID（类型是 {'、'.join(REF_TYPES)}）：{value}")
        if (kind, ident) not in seen:
            seen.add((kind, ident))
            refs.append({"type": kind, "id": ident})
    return refs


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def plugin_manifest(kind: str, ident: str, version: str, path: str, *, name: str, name_cn: str,
                    description: str, description_cn: str, entrypoints: list[str], **extra) -> dict:
    data = {
        "schemaVersion": "hub.plugin.v1", "id": ident, "type": kind, "name": name, "nameCn": name_cn,
        "description": description, "descriptionCn": description_cn, "version": version,
        "author": AUTHOR, "license": "MIT", "homepage": "", "category": CATEGORY, "tags": [], "useCases": [],
        "domains": ["security-ops"], "capabilities": [], "trust": "community", "edition": "oss",
        "source": {"kind": "bundled", "path": path}, "compatibility": COMPAT,
        "dependencies": {"skills": [], "tools": [], "python": [], "external": []},
        "permissions": {"tools": [], "network": False, "shell": False, "filesystem": "read"},
        "risk": {"level": "low", "reasons": []}, "entrypoints": entrypoints, "checksums": {},
    }
    data.update(extra)
    return data


def index_entry(manifest: dict) -> dict:
    keys = ("id", "type", "name", "nameCn", "description", "descriptionCn", "version", "category", "tags", "useCases", "trust", "edition")
    entry = {key: manifest[key] for key in keys}
    entry["riskLevel"] = manifest["risk"]["level"]
    entry["manifestPath"] = manifest["source"]["path"] + "/manifest.json"
    return entry


def readme(name: str, description: str, version: str, has_webui: bool) -> str:
    opening = "从顶栏或 SOC 菜单打开「%s」" % name if has_webui else "在 Rex 对话里按下面的说明使用"
    return f"""# {name}

{description or "（一两句话说明场景解决的问题）"}

## 适用人员与前置条件
- （谁会用、用之前要准备什么）

## 使用方法
1. 在场景管理里安装本场景，需要配置的按提示填写
2. {opening}
3. （按场景内容补充具体步骤）

## 输入与输出
- 输入：（补充）
- 输出：（补充）

## 使用边界
- （不适用的情况、不会做的事）

## 版本变更
### v{version}
- 首个版本
"""


def page_source(name: str, description: str) -> str:
    title, text = json.dumps(name, ensure_ascii=True), json.dumps(description or "这里是场景首页，按需要补充内容。", ensure_ascii=True)
    return (
        "import React from 'react';\n\n"
        f"const title = {title};\n"
        f"const summary = {text};\n\n"
        "export default function Overview() {\n"
        "  return (\n"
        "    <main style={{ padding: 24 }}>\n"
        "      <h1 style={{ fontSize: 20, fontWeight: 600, margin: '0 0 8px' }}>{title}</h1>\n"
        "      <p style={{ color: '#6b7280', margin: 0 }}>{summary}</p>\n"
        "    </main>\n"
        "  );\n"
        "}\n"
    )


def default_workspace(root: Path, ws: str, page: str, version: str, name: str, description: str) -> None:
    base = root / "plugins/webuis" / ws
    write_json(base / "workspace.json", {
        "id": ws, "version": version, "title": name, "titleEn": name, "icon": "LayoutDashboard", "order": 100,
        "enabled": True, "placement": "sceneWorkspace", "defaultPageId": page,
        "sections": [{"id": "main", "label": "概览", "labelEn": "Overview", "pageIds": [page], "defaultPageId": page}],
    })
    write_json(base / page / "manifest.json", {
        "id": page, "title": "概览", "titleEn": "Overview", "route": f"/contracts/webui/{page}", "icon": "LayoutDashboard",
        "order": 1, "enabled": True, "placement": "home.after", "entry": "src/index.tsx",
    })
    source = base / page / "src/index.tsx"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(page_source(name, description), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成一个可以提交检查的场景包目录")
    parser.add_argument("--out", required=True, type=Path, help="放场景包目录的上级目录")
    parser.add_argument("--name", required=True, help="场景名称")
    parser.add_argument("--description", default="", help="一句话用途")
    parser.add_argument("--id", dest="ident", help="场景 ID，小写字母、数字和连字符")
    parser.add_argument("--category", default="安全运营", help="SOC 菜单里的业务分类")
    parser.add_argument("--ref", action="append", default=[], help="引用已有能力，类型:ID，可重复")
    parser.add_argument("--no-webui", action="store_true", help="不要页面入口")
    parser.add_argument("--version", default="1.0.0", help="版本号")
    args = parser.parse_args()

    name = checked_name(args.name)
    description = checked_text(args.description)
    category = checked_text(args.category, 32) or "安全运营"
    ident = suite_id_for(name, args.ident)
    version = args.version.strip()
    if not VERSION_RE.fullmatch(version):
        fail(f"版本号不合法：{version}（例如 1.0.0）")
    refs = parse_refs(args.ref)
    if args.no_webui and not refs:
        fail("不要页面入口时，至少用 --ref 引用一个已有能力。")

    out = args.out.expanduser()
    target = out / ident
    if target.exists():
        fail(f"目录已存在：{target.resolve()}。直接改里面的文件，或换一个 --id。")
    out.mkdir(parents=True, exist_ok=True)
    # 先在 --out 下的临时目录里拼好，最后一步改名成 <场景ID>/：中途出错不留半个目录。
    with tempfile.TemporaryDirectory(prefix=f".{ident}-", dir=out) as tmp:
        staging = Path(tmp) / ident
        staging.mkdir()
        ws = page = None
        components = []
        plugins = []
        if not args.no_webui:
            ws = ident.replace("-", "_")
            page = f"{ident}-home"
            default_workspace(staging, ws, page, version, name, description)
            components.append({"type": "webui", "id": ws})
            plugins.append(plugin_manifest(
                "webui", ws, version, f"plugins/webuis/{ws}", name=f"{name} workspace", name_cn=f"{name}工作区",
                description=f"Workspace of the {name} scene.", description_cn=f"「{name}」场景的工作区。",
                entrypoints=["workspace.json"],
            ))
        components += refs
        suite_path = f"plugins/components/{ident}"
        suite = plugin_manifest(
            "component", ident, version, suite_path, name=name, name_cn=name,
            description=description or f"{name} scene.", description_cn=description or f"{name}场景。",
            entrypoints=["component.json"], components=components, scene={"category": category},
        )
        plugins.insert(0, suite)
        for manifest in plugins:
            write_json(staging / manifest["source"]["path"] / "manifest.json", manifest)
        write_json(staging / suite_path / "component.json", {
            "schemaVersion": "hub.component.v1", "id": ident, "name": name, "nameCn": name,
            "description": suite["description"], "descriptionCn": suite["descriptionCn"], "components": components,
        })
        write_json(staging / suite_path / "config.schema.json", {"schemaVersion": "scene.config.v1", "fields": []})
        write_json(staging / "index.json", {"schemaVersion": "hub.index.v1", "plugins": [index_entry(m) for m in plugins]})
        (staging / "README.md").write_text(readme(name, description, version, ws is not None), encoding="utf-8")
        staging.rename(target)
    target = target.resolve()
    files = sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file())
    print(json.dumps({
        "path": str(target), "id": ident, "name": name, "version": version, "workspaceId": ws, "pageId": page,
        "references": refs, "files": files,
        "next": f'补好 README.md 和页面后调用 scene_package action="submit" path="{target}"',
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
