"""
Path utility helpers shared across Flocks modules.
"""

import hashlib
import os
from pathlib import Path, PureWindowsPath

# On Windows a colon in a file name is a drive or an NTFS stream separator.
_ON_WINDOWS = os.name == "nt"


def is_safe_path_segment(value: object) -> bool:
    """Whether *value* can be joined to a directory as exactly one path component.

    Identifiers such as account ids, agent or MCP server names and storage keys
    become file or directory names.  One holding a separator, a drive (``C:x``
    on Windows), ``.``/``..`` or a NUL byte would address a place other than
    an entry of the directory it is joined to, so it never names a file there.
    A colon elsewhere (``github:copilot``) is left alone on POSIX, where
    existing names use it; on Windows it is refused (a stream separator).
    """
    if not isinstance(value, str) or not value.strip():
        return False
    if value in {".", ".."}:
        return False
    if any(ch in value for ch in ("/", "\\", "\x00")):
        return False
    if _ON_WINDOWS and ":" in value:
        return False
    return not PureWindowsPath(value).drive


def safe_path_segment(value: str, *, prefix: str = "id") -> str:
    """*value* when it is a safe single path component, else a stable stand-in.

    For identifiers that must keep working when they hold path characters (an
    account id written into a state file name): the stand-in is derived from a
    hash of the value, so it stays the same for the same identifier and never
    leaves the directory it is joined to.
    """
    if is_safe_path_segment(value):
        return value
    digest = hashlib.sha256(str(value).encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def find_flocks_project_root() -> Path | None:
    """Walk upward from cwd and return the first directory that contains ``.flocks/``.

    Unlike :func:`find_project_root`, this returns ``None`` when none is found—no
    fallback to cwd. Use this for security-sensitive checks (e.g. avoid treating
    the whole filesystem as a project when cwd is ``/``).
    """
    current = Path.cwd().resolve()
    for directory in (current, *current.parents):
        if (directory / ".flocks").is_dir():
            return directory
    return None


def find_project_root() -> Path:
    """Walk up from cwd to locate the Flocks project root.

    Mimics how git locates ``.git/`` — searches the current directory and each
    ancestor in turn until it finds a directory that contains ``.flocks/``, or
    until the filesystem root is reached.

    Falls back to ``Path.cwd()`` when nothing is found (e.g. first-run before
    ``.flocks/`` has been created). Prefer :func:`find_flocks_project_root` for
    HTTP file access and other security-sensitive path checks.

    Returns:
        The nearest ancestor directory (inclusive of cwd) that contains a
        ``.flocks/`` sub-directory, or ``Path.cwd()`` as a fallback.
    """
    found = find_flocks_project_root()
    return found if found is not None else Path.cwd().resolve()


__all__ = [
    "find_project_root",
    "find_flocks_project_root",
    "is_safe_path_segment",
    "safe_path_segment",
]
