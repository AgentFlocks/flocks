"""Owner access on trees Flocks copies out of read-only places.

``shutil.copytree`` and ``shutil.copy2`` give every copy the permission bits
of its source.  A source can be read-only on purpose: an installed package, an
archive unpacked with its modes, a read-only checkout.  The copy then refuses
its own owner the writes Flocks makes next (building pages into it, patching
metadata in it) and the moves and deletes of later updates and uninstalls.
On Windows the bits are the read-only attribute, which also stops
``os.replace`` onto the copy (WinError 5).
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from flocks.utils.log import Log

_DIRECTORY_BITS = stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR
_FILE_BITS = stat.S_IRUSR | stat.S_IWUSR

log = Log.create(service="file_modes")


def _is_link(path: str, mode: int) -> bool:
    # lstat takes a Windows junction for a plain directory, though it leads elsewhere.
    return stat.S_ISLNK(mode) or os.path.isjunction(path)


def _add_mode_bits(path: str, bits: int) -> None:
    """Add *bits* to the permission bits of *path*; a link is left alone."""
    mode = os.lstat(path).st_mode
    if _is_link(path, mode):
        return
    if stat.S_IMODE(mode) & bits != bits:
        os.chmod(path, stat.S_IMODE(mode) | bits)


def ensure_owner_writable(root: Path, *, recursive: bool = True) -> None:
    """Let the owner read, write and enter everything under *root*.

    For a tree the caller owns.  Bits are only added, so executables stay
    executable, and no symlink or junction is followed.  ``recursive=False``
    opens up *root* alone.
    """
    root_path = os.fspath(root)
    mode = os.lstat(root_path).st_mode
    if _is_link(root_path, mode):
        return
    if not stat.S_ISDIR(mode):
        _add_mode_bits(root_path, _FILE_BITS)
        return
    _add_mode_bits(root_path, _DIRECTORY_BITS)
    if not recursive:
        return
    for directory, dirnames, filenames in os.walk(root_path):
        # os.walk goes through junctions; they lead out of the tree.
        dirnames[:] = [name for name in dirnames if not os.path.isjunction(os.path.join(directory, name))]
        # A directory opens up before the walk goes into it.
        for name in dirnames:
            _add_mode_bits(os.path.join(directory, name), _DIRECTORY_BITS)
        for name in filenames:
            _add_mode_bits(os.path.join(directory, name), _FILE_BITS)


def clear_read_only(path: Path | str) -> bool:
    """Let the owner write the file at *path* again; True when it could not before.

    For a file Flocks owns and rewrites, such as its configuration.  On Windows
    a file with the read-only attribute can be neither opened for writing nor
    replaced -- ``os.replace`` onto it fails with WinError 5 -- and the
    attribute is cleared; elsewhere the owner gets ``u+w`` and no other bit
    changes.  A missing path, a link and anything but a regular file are left
    alone, and a failure is logged, not raised: the write that follows reports
    it.
    """
    path_str = os.fspath(path)
    try:
        mode = os.lstat(path_str).st_mode
        if _is_link(path_str, mode) or not stat.S_ISREG(mode) or mode & stat.S_IWUSR:
            return False
        if os.name == "nt":
            # chmod sets or clears the read-only attribute and nothing else, so
            # a file put there since the lstat can only stay as open as it is.
            os.chmod(path_str, stat.S_IREAD | stat.S_IWRITE)
            changed = True
        else:
            changed = _add_owner_write(path_str)
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.warn("file.read_only_clear_failed", {"path": path_str, "error": str(exc)})
        return False
    if changed:
        log.warn("file.read_only_cleared", {"path": path_str})
    return changed


def _add_owner_write(path: str) -> bool:
    """Add ``u+w`` to the regular file at *path*; read and changed through one descriptor.

    Never by name: a file another process puts at *path* in between (the secret
    store's 0600 replacement, say) keeps its own bits instead of getting the
    ones read from the file it replaced.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & stat.S_IWUSR:
            return False
        os.fchmod(fd, stat.S_IMODE(mode) | stat.S_IWUSR)
        return True
    finally:
        os.close(fd)


def remove_tree(path: Path, *, ignore_errors: bool = False) -> None:
    """``shutil.rmtree`` for a copy that may hold read-only directories.

    Removing an entry takes write access to the directory holding it, which a
    copy of a read-only source does not give.
    """
    try:
        ensure_owner_writable(path)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=ignore_errors)
