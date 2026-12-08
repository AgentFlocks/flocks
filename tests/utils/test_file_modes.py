import os
import stat
import sys

import pytest

from flocks.utils import file_modes
from flocks.utils.file_modes import clear_read_only, ensure_owner_writable, remove_tree

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")


def _mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _read_only_copy(root):
    """A copy of a read-only source: no write bit anywhere, one executable."""
    (root / "page" / "src").mkdir(parents=True)
    (root / "page" / "src" / "index.tsx").write_text("export default 1;\n", encoding="utf-8")
    (root / "page" / "build.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / "page" / "build.sh").chmod(0o555)
    (root / "page" / "src" / "index.tsx").chmod(0o444)
    for directory in (root / "page" / "src", root / "page", root):
        directory.chmod(0o555)


def test_owner_gets_write_access_and_nothing_else_changes(tmp_path):
    root = tmp_path / "copy"
    _read_only_copy(root)

    ensure_owner_writable(root)

    assert _mode(root) == _mode(root / "page") == _mode(root / "page" / "src") == 0o755
    assert _mode(root / "page" / "src" / "index.tsx") == 0o644
    assert _mode(root / "page" / "build.sh") == 0o755


def test_non_recursive_opens_up_the_root_alone(tmp_path):
    root = tmp_path / "copy"
    _read_only_copy(root)

    ensure_owner_writable(root, recursive=False)

    assert _mode(root) == 0o755
    assert _mode(root / "page") == 0o555
    for directory in (root / "page" / "src", root / "page"):
        directory.chmod(0o755)


def test_symlinks_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.txt").write_text("not ours", encoding="utf-8")
    (outside / "file.txt").chmod(0o444)
    outside.chmod(0o555)
    root = tmp_path / "copy"
    root.mkdir()
    (root / "file-link").symlink_to(outside / "file.txt")
    (root / "dir-link").symlink_to(outside, target_is_directory=True)
    try:
        ensure_owner_writable(root)
        assert _mode(outside) == 0o555
        assert _mode(outside / "file.txt") == 0o444
    finally:
        outside.chmod(0o755)


def test_junctions_are_not_followed(tmp_path, monkeypatch):
    """lstat takes a Windows junction for a plain directory, and os.walk goes through it."""
    root = tmp_path / "copy"
    junction = root / "linked"
    junction.mkdir(parents=True)
    (junction / "file.txt").write_text("not ours", encoding="utf-8")
    (junction / "file.txt").chmod(0o444)
    junction.chmod(0o555)
    monkeypatch.setattr(os.path, "isjunction", lambda path: os.fspath(path) == os.fspath(junction))
    try:
        ensure_owner_writable(root)
        ensure_owner_writable(junction)
        assert _mode(junction) == 0o555
        assert _mode(junction / "file.txt") == 0o444
    finally:
        junction.chmod(0o755)


def test_a_single_file_is_handled(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("x", encoding="utf-8")
    path.chmod(0o444)

    ensure_owner_writable(path)

    assert _mode(path) == 0o644


def test_remove_tree_deletes_a_copy_holding_read_only_directories(tmp_path):
    root = tmp_path / "scratch"
    _read_only_copy(root)

    remove_tree(root)

    assert not root.exists()


def test_clear_read_only_gives_the_owner_write_access_back(tmp_path):
    path = tmp_path / "flocks.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o444)

    assert clear_read_only(path) is True
    assert _mode(path) == 0o644
    assert clear_read_only(path) is False
    assert _mode(path) == 0o644


def test_clear_read_only_leaves_links_directories_and_missing_paths_alone(tmp_path):
    template = tmp_path / "flocks.json.example"
    template.write_text("{}", encoding="utf-8")
    template.chmod(0o444)
    link = tmp_path / "flocks.json"
    link.symlink_to(template)
    directory = tmp_path / "config"
    directory.mkdir()
    directory.chmod(0o555)
    try:
        assert clear_read_only(link) is False
        assert clear_read_only(directory) is False
        assert clear_read_only(tmp_path / "missing.json") is False
        assert _mode(template) == 0o444
        assert _mode(directory) == 0o555
    finally:
        directory.chmod(0o755)


def test_clear_read_only_logs_a_failure_instead_of_raising(tmp_path, monkeypatch):
    path = tmp_path / "flocks.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o444)
    warnings = []
    monkeypatch.setattr(file_modes.log, "warn", lambda message=None, extra=None: warnings.append((message, extra)))

    def refuse(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted", os.fspath(path))

    monkeypatch.setattr(os, "fchmod", refuse)

    assert clear_read_only(path) is False
    assert warnings == [(
        "file.read_only_clear_failed",
        {"path": os.fspath(path), "error": f"[Errno 1] Operation not permitted: '{path}'"},
    )]


@pytest.mark.parametrize("swap_after", ["lstat", "fstat"])
def test_clear_read_only_leaves_a_file_swapped_in_meanwhile_as_it_is(tmp_path, monkeypatch, swap_after):
    """Another writer replaces the file (the secret store, with a 0600 one) between the read of its bits and their change."""
    path = tmp_path / ".secret.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o444)
    replacement = tmp_path / "replacement.json"
    replacement.write_text("{}", encoding="utf-8")
    replacement.chmod(0o600)
    read_bits = getattr(os, swap_after)
    swapped = []

    def read_then_swap(target, *args, **kwargs):
        result = read_bits(target, *args, **kwargs)
        if not swapped:
            swapped.append(target)
            os.replace(replacement, path)
        return result

    monkeypatch.setattr(os, swap_after, read_then_swap)
    clear_read_only(path)
    monkeypatch.undo()

    assert swapped
    assert _mode(path) == 0o600
