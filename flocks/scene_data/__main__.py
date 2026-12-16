"""
``python -m flocks.scene_data check <dir>``
    What in a scene package or plugin directory keeps data in SQLite files.
    Exits 1 when something must change before the scene can be installed where
    the main database is not SQLite (``--backend sqlite``: only report).
``python -m flocks.scene_data import <scene> <file.db> [--table T ...]``
    Copy an existing SQLite file into the scene's collections (``importer.py``).
``python -m flocks.scene_data call <method> '<params as JSON>'``
    One call of the service, its answer printed as JSON (``-`` reads the
    params from stdin).  Needs Flocks running, like the two above.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional


def _check(args: argparse.Namespace) -> int:
    from flocks.scene_data import lint

    root = Path(args.path)
    if not root.exists():
        print(f"{root}: no such file or directory", file=sys.stderr)
        return 2
    if root.is_file():
        findings = lint.check_file(root, root.name)
    else:
        findings = lint.check_tree(root)
    findings = lint.on_backend(findings, sqlite=args.backend == "sqlite")
    errors = sum(1 for f in findings if f.severity == lint.ERROR)
    if args.json:
        print(json.dumps(
            {"errors": errors, "warnings": len(findings) - errors, "findings": [f.as_dict() for f in findings]},
            ensure_ascii=False, indent=2,
        ))
    else:
        for f in findings:
            print(f"{f.path}:{f.line}: {f.severity}: [{f.code}] {f.message}")
        print(f"{errors} error(s), {len(findings) - errors} warning(s)")
    return 1 if errors else 0


def _import(args: argparse.Namespace) -> int:
    from flocks.scene_data import SceneDataError
    from flocks.scene_data.importer import ImportFailed, ImportRefused, import_sqlite

    try:
        result = import_sqlite(args.scene, Path(args.file), tables=args.table or None, progress=print)
    except (ImportRefused, SceneDataError) as exc:
        print(f"import refused: {exc}", file=sys.stderr)
        return 1
    except ImportFailed as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 1
    print(f"imported {len(result.collections)} table(s), {sum(result.collections.values())} record(s)")
    for note in result.notes:
        print(f"note: {note}")
    return 0


def _call(args: argparse.Namespace) -> int:
    from flocks.scene_data import SceneDataError
    from flocks.scene_data.client import default_transport

    text = sys.stdin.read() if args.params == "-" else args.params
    try:
        params = json.loads(text)
    except ValueError as exc:
        print(f"params are not JSON: {exc}", file=sys.stderr)
        return 2
    try:
        result = default_transport().call(args.method, params)
    except SceneDataError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m flocks.scene_data", description="Scene data service tools")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="find code that keeps data in SQLite files")
    check.add_argument("path", help="a scene package, plugin directory or file")
    check.add_argument(
        "--backend", choices=("postgresql", "sqlite"), default="postgresql",
        help="judge as where the main database is this (default: postgresql, the strict one)",
    )
    check.add_argument("--json", action="store_true", help="print the findings as JSON")
    check.set_defaults(run=_check)

    imp = commands.add_parser("import", help="copy a SQLite file into a scene's collections")
    imp.add_argument("scene", help="the scene's id")
    imp.add_argument("file", help="the SQLite file to copy from (opened read-only)")
    imp.add_argument("--table", action="append", help="copy only this table (repeatable)")
    imp.set_defaults(run=_import)

    call = commands.add_parser("call", help="make one call of the service and print its answer")
    call.add_argument("method", help="insert, get, find, count, update, update_many, upsert, delete, delete_many, "
                                     "batch or collections")
    call.add_argument("params", help='the call\'s params as JSON, e.g. \'{"scene": "s", "collection": "c"}\'; '
                                     "- reads them from stdin")
    call.set_defaults(run=_call)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
