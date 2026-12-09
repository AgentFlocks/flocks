"""Plugin rules tests: an isolated Flocks root, the rules on, and a few accounts.

Accounts: ``admin`` (admin), ``alice``, ``bob``, ``carol`` (members) and
``dave`` (a disabled member).  ``set_user(name)`` makes a request's signed-in
user; ``account(name)`` gives the principal.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

ACCOUNTS = {
    "admin": "admin",
    "alice": "member",
    "bob": "member",
    "carol": "member",
    "dave": "member",
}
DISABLED = {"dave"}


def local_user(name: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"u-{name}", username=name, role=ACCOUNTS[name],
        status="disabled" if name in DISABLED else "active",
    )


@pytest.fixture(autouse=True)
async def access_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("FLOCKS_ROOT", str(tmp_path / ".flocks"))
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FLOCKS_CONFIG_DIR", raising=False)
    monkeypatch.setenv("FLOCKS_PLUGIN_ACCESS", "on")
    monkeypatch.chdir(project)

    from flocks.auth.service import AuthService
    from flocks.config.config import Config
    from flocks.plugin_access import hook, resolve, users
    from flocks.plugin_access.store import AccessStore
    from flocks.storage.storage import Storage

    async def list_users(cls=None):
        return [local_user(name) for name in ACCOUNTS]

    async def get_user_by_id(user_id: str):
        for name in ACCOUNTS:
            if f"u-{name}" == user_id:
                return local_user(name)
        return None

    monkeypatch.setattr(AuthService, "list_users", list_users)
    monkeypatch.setattr(AuthService, "get_user_by_id", get_user_by_id)

    def reset() -> None:
        AccessStore._reset_for_testing()
        users.forget()
        resolve.invalidate()
        hook._reset_for_testing()

    Config._global_config = None
    Config._cached_config = None
    Storage._db_path = None
    Storage._initialized = False
    await Storage.init()
    reset()
    yield SimpleNamespace(root=tmp_path / ".flocks", project=project)
    reset()
    Config._global_config = None
    Config._cached_config = None
    Storage._db_path = None
    Storage._initialized = False


@pytest.fixture
def account():
    from flocks.plugin_access.users import principal_of

    def make(name: str):
        return principal_of(local_user(name))

    return make


@pytest.fixture
def set_user():
    """Sign *name* in for the rest of the test (the request context the routes read)."""
    from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user

    tokens = []

    def sign_in(name: str) -> None:
        user = local_user(name)
        tokens.append(set_current_auth_user(AuthUser(id=user.id, username=user.username, role=user.role, status=user.status)))

    yield sign_in
    for token in reversed(tokens):
        try:
            reset_current_auth_user(token)
        except ValueError:
            # Set inside an async test's own context, which ended with the test.
            pass


def tool_args(tool: str, args: dict) -> dict:
    """*args* as the file tool takes them: the registry refuses any other shape before a hook sees it."""
    import importlib

    from flocks.tool.registry import ToolRegistry

    importlib.import_module(f"flocks.tool.file.{tool}")
    schema = ToolRegistry.get(tool).info.get_schema()
    taken = set(schema.properties or {})
    assert set(args) <= taken and set(schema.required or ()) <= set(args), f"{tool} takes {sorted(taken)}, not {sorted(args)}"
    return args


def edit_args(path, *pairs: tuple[str, str]) -> dict:
    return {"filePath": str(path), "edits": [{"oldString": old, "newString": new} for old, new in pairs]}


def write_skill(root: Path, name: str, *, body: str = "Do the thing.", script: bool = False) -> Path:
    folder = root / "plugins" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} skill\n---\n{body}\n", encoding="utf-8")
    if script:
        (folder / "run.py").write_text("print('hi')\n", encoding="utf-8")
    from flocks.plugin_access import resolve
    from flocks.skill.skill import Skill

    Skill.clear_cache()
    resolve.invalidate()
    return folder
