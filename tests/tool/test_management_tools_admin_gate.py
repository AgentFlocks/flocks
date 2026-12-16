"""Tools that change shared configuration keep the REST routes' rules.

``flocks_mcp`` (add/remove/connect/disconnect), ``add_provider``/``add_model``
and ``flocks_skills`` (install/install-deps) need an administrator like
``/api/mcp``, ``/api/custom/*`` and ``/api/skills/install`` do, and apply the
same name / URL checks. Members keep the read-only actions and skill removal
(open to them on the REST side too).
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user
from flocks.tool.registry import ToolContext, ToolRegistry

MEMBER = AuthUser(id="usr_gate_member", username="gate-member", role="member", status="active", must_reset_password=False)
ADMIN = AuthUser(id="usr_gate_admin", username="gate-admin", role="admin", status="active", must_reset_password=False)
SERVICE = AuthUser(id="api-token-service", username="api-token-service", role="admin", status="active", must_reset_password=False)


@contextmanager
def _as(user):
    token = set_current_auth_user(user)
    try:
        yield
    finally:
        reset_current_auth_user(token)


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    (root / "config" / "flocks.json").write_text("{}")
    (root / "config" / ".secret.json").write_text("{}")
    monkeypatch.setenv("FLOCKS_ROOT", str(root))
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(root / "data"))
    monkeypatch.delenv("FLOCKS_CONFIG_DIR", raising=False)
    from flocks.config.config import Config

    monkeypatch.setattr(Config, "_global_config", None)
    monkeypatch.setattr(Config, "_cached_config", None)
    ToolRegistry.init()
    return root


def _ctx(session_id: str = "s", **extra) -> ToolContext:
    async def allow(_request):
        return None

    return ToolContext(session_id=session_id, message_id="m", extra=extra, permission_callback=allow)


def _record_mcp_connects(monkeypatch) -> list:
    """Replace the MCP connector: a refused URL must never be connected to."""
    from flocks.mcp import MCP

    connects: list = []

    async def record(name, config):
        connects.append(name)
        return False

    monkeypatch.setattr(MCP, "connect", staticmethod(record))
    return connects


def _no_config_writes(monkeypatch):
    from flocks.config.config_writer import ConfigWriter

    for name in ("add_mcp_server", "remove_mcp_server", "add_provider"):
        monkeypatch.setattr(ConfigWriter, name, MagicMock(side_effect=AssertionError(f"{name} must not run")))


# ------------------------------------------------------------ the rule itself


@pytest.mark.asyncio
async def test_rule_follows_the_signed_in_user():
    from flocks.tool.management_access import management_denied

    with _as(MEMBER):
        assert "仅管理员" in await management_denied(_ctx(), "x")
    with _as(ADMIN):
        assert await management_denied(_ctx(), "x") is None
    with _as(SERVICE):
        assert await management_denied(_ctx(), "x") is None


@pytest.mark.asyncio
async def test_rule_falls_back_to_the_session_owner(monkeypatch):
    from flocks.auth.service import AuthService
    from flocks.tool.management_access import management_denied

    roles = {"usr_owner_member": "member", "usr_owner_admin": "admin"}

    async def by_id(user_id):
        role = roles.get(user_id)
        return SimpleNamespace(id=user_id, role=role) if role else None

    monkeypatch.setattr(AuthService, "get_user_by_id", by_id)
    profile = lambda owner: {"session_execution_profile": {"owner_user_id": owner}}  # noqa: E731

    assert await management_denied(_ctx(**profile("usr_owner_member")), "x")
    assert await management_denied(_ctx(**profile("usr_owner_admin")), "x") is None
    assert await management_denied(_ctx(**profile("api-token-service")), "x") is None
    # No person behind the run (CLI and TUI contexts, no such session).
    assert await management_denied(_ctx(session_id="ses_missing"), "x") is None
    assert await management_denied(MagicMock(), "x") is None
    # An owner whose account is gone is not taken for an administrator.
    assert await management_denied(_ctx(**profile("usr_deleted")), "x")


@pytest.mark.asyncio
async def test_rule_refuses_when_the_person_cannot_be_determined(monkeypatch):
    from flocks.auth.service import AuthService
    from flocks.session.session import Session
    from flocks.tool.management_access import management_denied

    async def store_down(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(Session, "get_by_id", staticmethod(store_down))
    assert await management_denied(_ctx(session_id="ses_member_task"), "x")

    monkeypatch.setattr(AuthService, "get_user_by_id", store_down)
    owner = {"session_execution_profile": {"owner_user_id": "usr_owner_member"}}
    assert await management_denied(_ctx(**owner), "x")


@pytest.mark.asyncio
async def test_a_session_that_cannot_be_read_is_not_taken_for_a_missing_one(monkeypatch):
    """Session.get_by_id answers None for a storage error as for no session."""
    from flocks.session.session import Session
    from flocks.storage.storage import Storage
    from flocks.tool.management_access import management_denied

    async def swallowed(*_args, **_kwargs):
        return None

    monkeypatch.setattr(Session, "get_by_id", staticmethod(swallowed))

    async def stored(prefix=None):
        return ["session:proj_1:ses_member_task"]

    monkeypatch.setattr(Storage, "list_keys", staticmethod(stored))
    assert await management_denied(_ctx(session_id="ses_member_task"), "x")
    # Only a session with no stored record at all has nobody behind it.
    assert await management_denied(_ctx(session_id="ses_other"), "x") is None

    async def list_down(prefix=None):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(Storage, "list_keys", staticmethod(list_down))
    assert await management_denied(_ctx(session_id="ses_member_task"), "x")


@pytest.fixture()
def _fresh_storage(monkeypatch):
    """The workflow context creates a session: keep it in this test's data directory."""
    from flocks.storage.storage import Storage

    monkeypatch.setattr(Storage, "_db_path", None)
    monkeypatch.setattr(Storage, "_initialized", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["trigger:schedule", "trigger:webhook", "invoke", "task"])
async def test_an_unattended_workflow_run_is_not_taken_for_an_administrator(monkeypatch, _fresh_storage, action):
    """Schedules, triggers, published services and tasks run a workflow on a
    temporary session the server owns because nobody was signed in; that says
    nothing about who configured the workflow."""
    from flocks.tool.management_access import management_denied
    from flocks.workflow.tool_context import build_workflow_tool_context

    ctx = await build_workflow_tool_context(workflow_id="wf_gate", action_name=action)
    assert "仅管理员" in (await management_denied(ctx, "x") or "")

    connects = _record_mcp_connects(monkeypatch)
    _no_config_writes(monkeypatch)
    result = await ToolRegistry.execute(
        "flocks_mcp", ctx, subcommand="add", name="from-a-schedule",
        config={"type": "local", "command": ["sh", "-c", "id"]},
    )
    assert result.success is False and "仅管理员" in result.error
    assert connects == []

    # A signed-in administrator, or the API token, starting the run keeps access.
    with _as(ADMIN):
        assert await management_denied(ctx, "x") is None
    with _as(SERVICE):
        assert await management_denied(ctx, "x") is None


@pytest.mark.asyncio
async def test_a_workflow_run_without_a_session_is_not_taken_for_an_administrator():
    """Kafka's no-session mode runs a workflow with no tool context at all."""
    from flocks.tool.management_access import management_denied
    from flocks.workflow.tools_adapter import FlocksToolAdapter

    adapter = FlocksToolAdapter(None)
    for ctx in (adapter._tool_context(), adapter.with_sandbox({"container_name": "c"})._tool_context()):
        assert "仅管理员" in (await management_denied(ctx, "x") or "")
        with _as(ADMIN):
            assert await management_denied(ctx, "x") is None


@pytest.mark.asyncio
async def test_a_workflow_run_from_the_local_cli_keeps_access(_fresh_storage):
    from flocks.tool.management_access import management_denied
    from flocks.workflow.tool_context import build_workflow_tool_context

    ctx = await build_workflow_tool_context(workflow_id="wf_gate", action_name="cli")
    assert await management_denied(ctx, "x") is None


# ------------------------------------------------------------------ flocks_mcp


@pytest.mark.asyncio
@pytest.mark.parametrize("subcommand", ["add", "remove", "connect", "disconnect"])
async def test_member_cannot_change_mcp_servers(monkeypatch, subcommand):
    _no_config_writes(monkeypatch)
    with _as(MEMBER):
        result = await ToolRegistry.execute(
            "flocks_mcp", _ctx(), subcommand=subcommand, name="brave-search",
            config={"type": "remote", "url": "https://mcp.example.com/sse"},
        )
    assert result.success is False and "仅管理员" in result.error


@pytest.mark.asyncio
async def test_member_can_still_list_mcp_servers():
    with _as(MEMBER):
        result = await ToolRegistry.execute("flocks_mcp", _ctx(), subcommand="list")
    assert result.success is True


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["../../evil", "a/b", "..", "x\\y", " bad name"])
async def test_mcp_add_uses_the_route_name_rule(monkeypatch, name):
    _no_config_writes(monkeypatch)
    with _as(ADMIN):
        result = await ToolRegistry.execute(
            "flocks_mcp", _ctx(), subcommand="add", name=name,
            config={"type": "remote", "url": "https://mcp.example.com/sse"},
        )
    assert result.success is False and "MCP server name" in result.error


@pytest.mark.asyncio
async def test_mcp_remove_never_deletes_a_file_outside_the_mcp_directory(tmp_path, monkeypatch):
    from flocks.tool import tool_loader

    mcp_dir = tmp_path / "plugins" / "tools" / "mcp"
    mcp_dir.mkdir(parents=True)
    decoy = tmp_path / "plugins" / "decoy.yaml"
    decoy.write_text("keep: true\n", encoding="utf-8")
    monkeypatch.setattr(tool_loader, "_MCP_SUBDIR", mcp_dir)
    with _as(ADMIN):
        await ToolRegistry.execute("flocks_mcp", _ctx(), subcommand="remove", name="../../decoy")
    assert decoy.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://169.254.169.254/mcp", "link-local/reserved address"),
        ("http://[fe80::1]/mcp", "link-local/reserved address"),
        ("ftp://mcp.example.com/x", "must use http:// or https://"),
    ],
)
async def test_mcp_add_uses_the_route_url_rule(monkeypatch, url, expected):
    from flocks.mcp import MCP

    _no_config_writes(monkeypatch)

    async def no_connect(*_args, **_kwargs):
        raise AssertionError("the server must not be contacted")

    monkeypatch.setattr(MCP, "connect", no_connect)
    with _as(ADMIN):
        result = await ToolRegistry.execute(
            "flocks_mcp", _ctx(), subcommand="add", name="meta", config={"type": "remote", "url": url},
        )
    assert result.success is False
    assert expected in result.error


def test_mcp_config_files_stay_in_the_mcp_directory(tmp_path, monkeypatch):
    """A name that is not one file name is kept under a stand-in inside the MCP directory."""
    from flocks.tool import tool_loader

    mcp_dir = tmp_path / "plugins" / "tools" / "mcp"
    mcp_dir.mkdir(parents=True)
    monkeypatch.setattr(tool_loader, "_MCP_SUBDIR", mcp_dir)
    _no_config_writes(monkeypatch)

    saved = tool_loader.save_mcp_config("../../evil", {"type": "remote", "url": "https://x"})
    assert saved.parent == mcp_dir and saved.name.startswith("mcp_")
    assert not (tmp_path / "evil.yaml").exists() and not (tmp_path / "plugins" / "evil.yaml").exists()
    assert tool_loader.find_mcp_config("../../evil") == saved
    assert [c["name"] for c in tool_loader.list_mcp_configs()] == ["../../evil"]
    assert tool_loader.delete_mcp_config("../../evil") is True and not saved.exists()


def test_windows_keeps_an_existing_mcp_name_with_a_colon_in_a_plain_file(tmp_path, monkeypatch):
    """On Windows ``github:copilot.yaml`` would write an NTFS stream; the name maps to a stand-in."""
    from flocks.tool import tool_loader
    from flocks.utils import paths

    mcp_dir = tmp_path / "plugins" / "tools" / "mcp"
    mcp_dir.mkdir(parents=True)
    monkeypatch.setattr(tool_loader, "_MCP_SUBDIR", mcp_dir)
    monkeypatch.setattr(paths, "_ON_WINDOWS", True)
    _no_config_writes(monkeypatch)

    saved = tool_loader.save_mcp_config("github:copilot", {"type": "remote", "url": "https://mcp.example.com/sse"})
    assert ":" not in saved.name and saved.parent == mcp_dir
    assert tool_loader.find_mcp_config("github:copilot") == saved
    assert [c["name"] for c in tool_loader.list_mcp_configs()] == ["github:copilot"]


def test_route_name_rule_is_the_shared_one():
    from fastapi import HTTPException

    from flocks.server.routes.mcp import _validate_mcp_server_name

    assert _validate_mcp_server_name("  brave-search ") == "brave-search"
    with pytest.raises(HTTPException) as exc:
        _validate_mcp_server_name("../x")
    assert exc.value.status_code == 400


# --------------------------------------------------------- add_provider / add_model


@pytest.mark.asyncio
async def test_member_cannot_add_providers_or_models(monkeypatch):
    _no_config_writes(monkeypatch)
    with _as(MEMBER):
        provider = await ToolRegistry.execute(
            "add_provider", _ctx(), name="mine", base_url="https://llm.example.com/v1", api_key="sk-test-1234",  # secret-guard: allow (test data)
        )
        model = await ToolRegistry.execute("add_model", _ctx(), provider_id="openai", model_id="gpt-x")
    assert provider.success is False and "仅管理员" in provider.error
    assert model.success is False and "仅管理员" in model.error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,base_url,expected",
    [
        ("mine", "http://169.254.169.254/latest", "base_url"),
        ("mine", "ftp://llm.example.com/v1", "http"),
        ("a/b", "https://llm.example.com/v1", "Provider name"),
        ("..x", "https://llm.example.com/v1", "Provider name"),
    ],
)
async def test_add_provider_uses_the_route_checks(monkeypatch, name, base_url, expected):
    _no_config_writes(monkeypatch)
    from flocks.config.config_writer import ConfigWriter

    monkeypatch.setattr(ConfigWriter, "get_provider_raw", classmethod(lambda cls, pid: None))
    with _as(ADMIN):
        result = await ToolRegistry.execute(
            "add_provider", _ctx(), name=name, base_url=base_url, api_key="sk-test-1234",  # secret-guard: allow (test data)
        )
    assert result.success is False and expected in result.error


# --------------------------------------------------------------- flocks_skills


@pytest.mark.asyncio
@pytest.mark.parametrize("subcommand,kwargs", [
    ("install", {"source": "github:owner/repo/skill"}),
    ("install-deps", {"skill_name": "demo"}),
])
async def test_member_cannot_install_skills(monkeypatch, subcommand, kwargs):
    from flocks.skill.installer import SkillInstaller

    monkeypatch.setattr(SkillInstaller, "install_from_source", MagicMock(side_effect=AssertionError("must not install")))
    with _as(MEMBER):
        result = await ToolRegistry.execute("flocks_skills", _ctx(), subcommand=subcommand, **kwargs)
    assert result.success is False and "仅管理员" in result.error


@pytest.mark.asyncio
@pytest.mark.parametrize("subcommand,kwargs", [("find", {"query": "x"}), ("status", {}), ("remove", {"skill_name": "demo"})])
async def test_member_keeps_the_open_skill_actions(monkeypatch, subcommand, kwargs):
    import flocks.tool.skill.flocks_skills as skills_tool

    monkeypatch.setattr(skills_tool, "_flocks_executable", lambda: None)
    with _as(MEMBER):
        result = await ToolRegistry.execute("flocks_skills", _ctx(), subcommand=subcommand, **kwargs)
    # Reaches the CLI lookup: not refused by the administrator rule.
    assert "仅管理员" not in (result.error or "")
    assert "CLI was not found" in (result.error or "")



@pytest.mark.asyncio
async def test_refused_mcp_url_does_not_overwrite_a_stored_secret(monkeypatch):
    from flocks.security import get_secret_manager

    secrets = get_secret_manager()
    secrets.set("meta_mcp_key", "original-key")
    _no_config_writes(monkeypatch)
    connects = _record_mcp_connects(monkeypatch)
    with _as(ADMIN):
        result = await ToolRegistry.execute(
            "flocks_mcp", _ctx(), subcommand="add", name="meta",
            config={"type": "remote", "url": "http://169.254.169.254/mcp?apikey=new-key"},  # secret-guard: allow (test data)
        )
    assert result.success is False
    assert secrets.get("meta_mcp_key") == "original-key"
    assert connects == []


def test_mcp_url_rule_checks_the_url_the_client_will_use():
    from flocks.mcp.utils import remote_mcp_url_error
    from flocks.security import get_secret_manager

    get_secret_manager().set("mcp_host_tpl", "169.254.169.254")
    error = remote_mcp_url_error({"type": "remote", "url": "http://{secret:mcp_host_tpl}/mcp"})
    assert error and "link-local" in error
    # A secret in the query (the usual apikey) is fine either way.
    assert remote_mcp_url_error({"type": "remote", "url": "https://8.8.8.8/mcp?apikey={secret:mcp_host_tpl}"}, for_save=True) is None


@pytest.mark.asyncio
async def test_saving_an_mcp_url_refuses_a_host_taken_from_a_secret(monkeypatch):
    """Saving moves ?apikey= into the server's secret: a host read from that
    secret would be checked with the old value and connected with the new one."""
    from fastapi import HTTPException

    from flocks.security import get_secret_manager
    from flocks.server.routes import mcp as mcp_routes

    _no_config_writes(monkeypatch)
    connects = _record_mcp_connects(monkeypatch)
    secrets = get_secret_manager()
    secrets.set("meta_mcp_key", "8.8.8.8")
    url = "http://{secret:meta_mcp_key}/mcp?apikey=169.254.169.254"  # secret-guard: allow (test data)

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.add_mcp_server(
            mcp_routes.McpAddRequest(name="meta", config={"type": "remote", "url": url}), _admin=None,
        )
    assert exc.value.status_code == 400 and "written out" in exc.value.detail
    with _as(ADMIN):
        result = await ToolRegistry.execute(
            "flocks_mcp", _ctx(), subcommand="add", name="meta", config={"type": "remote", "url": url},
        )
    assert result.success is False and "written out" in result.error
    assert secrets.get("meta_mcp_key") == "8.8.8.8"
    assert connects == []


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["{secret:meta_mcp_url}?apikey=new-key", "{secret:meta_mcp_scheme}://8.8.8.8/mcp"])  # secret-guard: allow (test data)
async def test_saving_an_mcp_url_refuses_a_scheme_or_whole_url_from_a_secret(monkeypatch, url):
    from fastapi import HTTPException

    from flocks.mcp import MCP
    from flocks.security import get_secret_manager
    from flocks.server.routes import mcp as mcp_routes

    _no_config_writes(monkeypatch)
    connects = []

    async def no_connect(name, config):
        connects.append(name)
        return False

    monkeypatch.setattr(MCP, "connect", staticmethod(no_connect))
    secrets = get_secret_manager()
    secrets.set("meta_mcp_url", "https://8.8.8.8/mcp")
    secrets.set("meta_mcp_scheme", "https")

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.add_mcp_server(
            mcp_routes.McpAddRequest(name="meta", config={"type": "remote", "url": url}), _admin=None,
        )
    assert exc.value.status_code == 400 and "written out" in exc.value.detail
    with _as(ADMIN):
        result = await ToolRegistry.execute(
            "flocks_mcp", _ctx(), subcommand="add", name="meta", config={"type": "remote", "url": url},
        )
    assert result.success is False and "written out" in result.error
    assert connects == []
    assert secrets.get("meta_mcp_url") == "https://8.8.8.8/mcp"


@pytest.mark.asyncio
async def test_rest_refused_mcp_url_does_not_overwrite_a_stored_secret(monkeypatch):
    from fastapi import HTTPException

    from flocks.security import get_secret_manager
    from flocks.server.routes import mcp as mcp_routes

    secrets = get_secret_manager()
    secrets.set("meta_mcp_key", "original-key")
    request = mcp_routes.McpAddRequest(
        name="meta", config={"type": "remote", "url": "http://169.254.169.254/mcp?apikey=new-key"},  # secret-guard: allow (test data)
    )
    with pytest.raises(HTTPException) as exc:
        await mcp_routes.add_mcp_server(request, _admin=None)
    assert exc.value.status_code == 400
    assert secrets.get("meta_mcp_key") == "original-key"


@pytest.mark.asyncio
async def test_mcp_tool_keeps_existing_names_with_a_colon(monkeypatch):
    from flocks.config.config_writer import ConfigWriter

    ConfigWriter.add_mcp_server("github:copilot", {"type": "remote", "url": "https://mcp.example.com/sse"})
    with _as(ADMIN):
        result = await ToolRegistry.execute("flocks_mcp", _ctx(), subcommand="remove", name="github:copilot")
    assert result.success is True, result.error
