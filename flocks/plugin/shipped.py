"""Which plugins in the user's plugin directory a managed release put there.

A managed release runs outside its own tree: before each start it copies the
plugins it ships (all but the skills) into the user's plugin directory, next to
what people install, and records there what it copied.  The copies load as the
user's own, but nobody installed them: what installing a plugin does is not
theirs to have, and a newer release replaces them.
"""

from __future__ import annotations

import json
from pathlib import Path

from flocks.config.config import get_user_plugins_root

#: A release's record of what it copied, in the plugin directory (each release's own name, then this).
RECORD_PATTERN = ".*-shipped.json"

_cache: dict[str, tuple[tuple[int, int], frozenset[str]]] = {}


def shipped_packages() -> frozenset[str]:
    """The packages a release copied, as paths in the plugin directory (``tools/api/fofa``, ``workflows/triage``)."""
    found: frozenset[str] = frozenset()
    for record in get_user_plugins_root().glob(RECORD_PATTERN):
        found |= _recorded(record)
    return found


def _recorded(record: Path) -> frozenset[str]:
    try:
        stat = record.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        cached = _cache.get(str(record))
        if cached is not None and cached[0] == key:
            return cached[1]
        packages = json.loads(record.read_text(encoding="utf-8"))["packages"]
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()
    found = frozenset(packages) if isinstance(packages, dict) else frozenset()
    _cache[str(record)] = (key, found)
    return found


def is_shipped(path: Path) -> bool:
    """Whether *path* is in a package a release copied, also one somebody has changed since.

    Not in one the Hub has installed over it: that one somebody chose.
    """
    packages = shipped_packages()
    if not packages:
        return False
    root = get_user_plugins_root().resolve()
    try:
        parts = Path(path).resolve().relative_to(root).parts
    except ValueError:
        return False
    # One entry of a kind's directory, or of a group's under tools/.
    for depth in (2, 3):
        if len(parts) >= depth and "/".join(parts[:depth]) in packages:
            return not _installed_from_hub(root.joinpath(*parts[:depth]))
    return False


def _installed_from_hub(package: Path) -> bool:
    from flocks.hub.local import load_installed_records

    return any(
        record.installPath and Path(record.installPath).resolve() == package
        for record in load_installed_records().values()
    )
