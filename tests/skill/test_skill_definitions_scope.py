"""``Skill.definitions`` (the strict listing a name check reads) looks only where skills are read from.

缺陷：严格列举为了让读不了的目录报错，先把每个根目录（``~/.flocks``、``~/.claude``、项目和安装
目录的 ``.flocks``）整棵遍历一遍，每个模式一遍；而技能只会出现在 ``skills``、``plugins/skills``
这几个子目录里。根目录下还有 workspace、日志、数据库，workspace 上百万条目时，企业版上传场景
在「登记」核对名称这一步要走十分钟以上，上传超时。
"""
from __future__ import annotations

import errno
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from flocks.skill.skill import Skill

_SKILL_FOLDERS = {("skill",), ("skills",), ("plugins", "skill"), ("plugins", "skills")}

_as_root = hasattr(os, "geteuid") and os.geteuid() == 0
_needs_permissions = pytest.mark.skipif(os.name == "nt" or _as_root, reason="chmod 0 does not lock a folder here")


def _write_skill_md(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: test\n---\n# Body\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def _clear_cache():
    Skill.clear_cache()
    yield
    Skill.clear_cache()


@pytest.fixture
def roots(tmp_path, monkeypatch):
    """An instance root, a home and a project, each with a skill and with folders that hold none."""
    tmp_path = tmp_path.resolve()
    home, root, project = tmp_path / "home", tmp_path / "instance-root", tmp_path / "project"
    _write_skill_md(root / "plugins" / "skills" / "installed" / "SKILL.md", "installed")
    _write_skill_md(root / "skills" / "group" / "built-in" / "SKILL.md", "built-in")
    _write_skill_md(home / ".claude" / "skills" / "claude-skill" / "SKILL.md", "claude-skill")
    _write_skill_md(project / ".flocks" / "plugins" / "skills" / "project-skill" / "SKILL.md", "project-skill")
    for elsewhere in (
        root / "workspace" / "outputs" / "run-1",
        root / "logs",
        root / "plugins" / "tools" / "api",
        home / ".claude" / "projects" / "one",
        project / ".flocks" / "data",
    ):
        elsewhere.mkdir(parents=True)
    monkeypatch.setenv("FLOCKS_ROOT", str(root))
    with (
        patch("os.path.expanduser", return_value=str(home)),
        patch("flocks.skill.skill.Instance.get_directory", return_value=str(project)),
        patch("flocks.skill.skill.Instance.get_worktree", return_value=str(project)),
    ):
        yield home, root, project


def test_definitions_walk_only_the_folders_skills_are_read_from(roots):
    home, root, project = roots
    bases = [root, home / ".claude", project / ".flocks", Skill._source_root() / ".flocks"]
    walked: list[Path] = []
    real_walk = os.walk

    def walk(top, *args, **kwargs):
        for item in real_walk(top, *args, **kwargs):
            walked.append(Path(item[0]))
            yield item

    with patch("flocks.skill.skill.os.walk", walk):
        names = {skill.name for skill in Skill.definitions()}

    assert {"installed", "built-in", "claude-skill", "project-skill"} <= names
    # The check for unreadable folders still goes through the folders skills are read from...
    assert root / "plugins" / "skills" / "installed" in walked
    assert root / "skills" / "group" / "built-in" in walked
    assert home / ".claude" / "skills" / "claude-skill" in walked
    assert project / ".flocks" / "plugins" / "skills" / "project-skill" in walked

    # ...and through nothing else under any root.
    def below(path: Path) -> tuple[str, ...]:
        return next(path.relative_to(base).parts for base in bases if path.is_relative_to(base))

    outside = [path for path in walked if below(path)[:1] not in _SKILL_FOLDERS and below(path)[:2] not in _SKILL_FOLDERS]
    assert outside == []


@_needs_permissions
def test_definitions_are_not_stopped_by_an_unreadable_folder_that_holds_no_skills(roots):
    _home, root, _project = roots
    locked = root / "workspace" / "outputs" / "run-1"
    os.chmod(locked, 0)
    try:
        names = {skill.name for skill in Skill.definitions()}
    finally:
        os.chmod(locked, 0o755)
    assert "installed" in names


@_needs_permissions
def test_definitions_refuse_a_skills_folder_whose_parent_they_cannot_look_into(roots):
    """What stands between a root and its skills folder is still part of the check: with
    ``plugins`` locked nobody can tell which skills are installed below it."""
    _home, root, _project = roots
    os.chmod(root / "plugins", 0)
    try:
        assert "installed" not in {skill.name for skill in Skill._all_sync()}
        Skill.clear_cache()
        with pytest.raises(OSError):
            Skill.definitions()
    finally:
        os.chmod(root / "plugins", 0o755)


@_needs_permissions
def test_definitions_list_the_skills_below_a_parent_that_may_be_entered_but_not_listed(roots):
    """The loader reaches the skills folder by its path (``plugins`` is not listed to find it) and
    loads what is in it: the strict listing is complete here, and has nothing to refuse."""
    _home, root, _project = roots
    os.chmod(root / "plugins", 0o300)
    try:
        assert "installed" in {skill.name for skill in Skill._all_sync()}
        Skill.clear_cache()
        assert "installed" in {skill.name for skill in Skill.definitions()}
    finally:
        os.chmod(root / "plugins", 0o755)


def test_definitions_refuse_a_skills_folder_they_cannot_tell_is_there(roots):
    """A failing disk is not a missing folder: nothing is decided on what could not be looked at."""
    _home, root, _project = roots
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == str(root / "plugins" / "skills"):
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real_stat(path, *args, **kwargs)

    with patch("flocks.skill.skill.os.stat", stat), pytest.raises(OSError) as refused:
        Skill.definitions()
    assert refused.value.errno == errno.EIO


def test_definitions_pass_over_a_link_windows_cannot_resolve(roots):
    """Windows reports a link to itself as ERROR_CANT_RESOLVE_FILENAME (1921, an EINVAL), not ELOOP."""
    _home, root, _project = roots
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == str(root / "skill"):
            error = OSError(errno.EINVAL, "The name of the file cannot be resolved by the system", str(path))
            error.winerror = 1921
            raise error
        return real_stat(path, *args, **kwargs)

    with patch("flocks.skill.skill.os.stat", stat):
        assert {"installed", "built-in"} <= {skill.name for skill in Skill.definitions()}


@pytest.mark.parametrize("in_its_place", ["a file", "a link to nothing", "a link to itself"])
def test_definitions_pass_over_what_is_no_folder_where_a_skills_folder_would_be(roots, in_its_place):
    """Nothing loads from it and nothing can hide in it: as when the folder is not there."""
    _home, root, _project = roots
    place = root / "skill"
    if in_its_place == "a file":
        place.write_text("not a folder", encoding="utf-8")
    else:
        try:
            os.symlink(root / "gone" if in_its_place == "a link to nothing" else place, place)
        except OSError:
            pytest.skip("links cannot be made here")
    assert {"installed", "built-in"} <= {skill.name for skill in Skill.definitions()}
