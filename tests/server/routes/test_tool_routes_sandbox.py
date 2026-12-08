"""A tool run over /api/tools in a session's context runs in that session's sandbox.

With sandbox mode on, ``POST /api/tools/read/execute`` with a session read
files outside the sandbox's workspace: the route built its tool context
without the sandbox the session runner gives the same tool, and the path
checks in the file tools only apply inside a sandbox (B02, 2026-11-30).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from flocks.config.config import Config
from flocks.sandbox.shared import resolve_sandbox_workspace_dir
from flocks.session.message import Message, MessageRole
from flocks.session.session import Session

MARKER = "host-only-marker-6d475c9e41"


@pytest.fixture
def sandbox_setting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Write the sandbox section of flocks.json; Docker is not needed, the container is only a name."""
    settings = Path(Config.get_config_path()) / "flocks.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    original = settings.read_text(encoding="utf-8") if settings.exists() else None
    containers: list[dict] = []

    async def ensure_container(**kwargs):
        containers.append(kwargs)
        return "flocks-sbx-route-test"

    monkeypatch.setattr("flocks.sandbox.context.ensure_sandbox_container", ensure_container)
    # Pruning reads the container registry, whose path is fixed when flocks.sandbox is first
    # imported (possibly the developer's real one): not this test's business.
    monkeypatch.setattr("flocks.sandbox.context.maybe_prune_sandboxes", AsyncMock())

    def configure(sandbox: dict, agents: dict | None = None) -> None:
        data = json.loads(original) if original else {}
        data["sandbox"] = {"workspace_root": str(tmp_path / "sandboxes"), **sandbox}
        if agents is not None:
            data["agent"] = agents
        settings.write_text(json.dumps(data), encoding="utf-8")
        Config.clear_cache()

    configure.containers = containers  # type: ignore[attr-defined]
    configure.workspace = resolve_sandbox_workspace_dir(  # type: ignore[attr-defined]
        str(tmp_path / "sandboxes"), "agent:default"
    )
    yield configure
    if original is None:
        settings.unlink(missing_ok=True)
    else:
        settings.write_text(original, encoding="utf-8")
    Config.clear_cache()


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    path = tmp_path / "outside" / "secret.txt"
    path.parent.mkdir(parents=True)
    path.write_text(MARKER, encoding="utf-8")
    return path


async def _session(directory: Path, agent: str = "rex") -> tuple[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    session = await Session.create(project_id="default", directory=str(directory), title="sandbox", agent=agent)
    message = await Message.create(session_id=session.id, role=MessageRole.USER, content="run it", agent=agent)
    return session.id, message.id


async def _run(client: AsyncClient, tool: str, ids: tuple[str, str], agent: str = "rex", endpoint: str = "execute", **params):
    session_id, message_id = ids
    if endpoint == "batch":
        return await client.post(
            "/api/tools/batch",
            json={"calls": [{"name": tool, "params": params}], "parallel": False,
                  "sessionID": session_id, "messageID": message_id, "agent": agent},
        )
    return await client.post(
        f"/api/tools/{tool}/{endpoint}",
        json={"params": params, "sessionID": session_id, "messageID": message_id, "agent": agent},
    )


def _result(response) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    return body["results"][0] if "results" in body else body


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["execute", "test", "batch"])
async def test_a_read_outside_the_sandbox_workspace_is_refused(
    client: AsyncClient, sandbox_setting, outside: Path, tmp_path: Path, endpoint: str,
):
    sandbox_setting({"mode": "on"})
    ids = await _session(tmp_path / "project")

    result = _result(await _run(client, "read", ids, endpoint=endpoint, filePath=str(outside)))

    assert result["success"] is False
    assert "Path escapes sandbox workspace" in (result.get("error") or "")
    assert MARKER not in json.dumps(result)


@pytest.mark.asyncio
async def test_search_tools_outside_the_sandbox_workspace_are_refused(
    client: AsyncClient, sandbox_setting, outside: Path, tmp_path: Path,
):
    sandbox_setting({"mode": "on"})
    ids = await _session(tmp_path / "project")

    for tool, params in (
        ("grep", {"pattern": MARKER, "path": str(outside.parent)}),
        ("glob", {"pattern": "*.txt", "path": str(outside.parent)}),
    ):
        result = _result(await _run(client, tool, ids, **params))
        assert result["success"] is False, (tool, result)
        assert "Path escapes sandbox workspace" in (result.get("error") or ""), (tool, result)


@pytest.mark.asyncio
async def test_a_file_in_the_sandbox_workspace_is_read(client: AsyncClient, sandbox_setting, tmp_path: Path):
    sandbox_setting({"mode": "on"})
    ids = await _session(tmp_path / "project")
    workspace = Path(sandbox_setting.workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "notes.txt").write_text("inside-the-sandbox", encoding="utf-8")

    result = _result(await _run(client, "read", ids, filePath="notes.txt"))

    assert result["success"] is True, result
    assert "inside-the-sandbox" in json.dumps(result)
    # The same sandbox the session runner prepares: this session, its agent, its directory.
    assert sandbox_setting.containers[-1]["session_key"] == ids[0]
    assert sandbox_setting.containers[-1]["agent_workspace_dir"] == str(tmp_path / "project")


@pytest.mark.asyncio
async def test_no_sandbox_refuses_the_call_instead_of_reading_on_the_host(
    client: AsyncClient, sandbox_setting, outside: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    sandbox_setting({"mode": "on"})
    ids = await _session(tmp_path / "project")

    async def docker_down(**_kwargs):
        raise RuntimeError("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.")

    monkeypatch.setattr("flocks.sandbox.context.ensure_sandbox_container", docker_down)

    result = _result(await _run(client, "read", ids, filePath=str(outside)))

    assert result["success"] is False
    assert "not run on the host" in (result.get("error") or "")
    assert MARKER not in json.dumps(result)


@pytest.mark.asyncio
async def test_the_sessions_agent_decides_not_the_agent_named_in_the_request(
    client: AsyncClient, sandbox_setting, outside: Path, tmp_path: Path,
):
    # Only the session's own agent runs in a sandbox; the caller names another one.
    sandbox_setting({"mode": "off"}, agents={"sandboxed-agent": {"sandbox": {"mode": "on"}}})
    ids = await _session(tmp_path / "project", agent="sandboxed-agent")

    result = _result(await _run(client, "read", ids, agent="rex", filePath=str(outside)))

    assert result["success"] is False
    assert "Path escapes sandbox workspace" in (result.get("error") or "")


@pytest.mark.asyncio
async def test_with_the_sandbox_off_a_read_works_as_before(
    client: AsyncClient, sandbox_setting, outside: Path, tmp_path: Path,
):
    sandbox_setting({"mode": "off"})
    ids = await _session(tmp_path / "project")

    result = _result(await _run(client, "read", ids, filePath=str(outside)))

    assert result["success"] is True, result
    assert MARKER in json.dumps(result)
    assert sandbox_setting.containers == []


@pytest.mark.asyncio
async def test_naming_self_improve_does_not_open_the_host_skill_directory(
    client: AsyncClient, sandbox_setting, tmp_path: Path,
):
    # self-improve (a hidden agent) may reach the host's skill directory from a sandbox; rex may not.
    from flocks.config.config import get_user_plugins_root

    sandbox_setting({"mode": "on"})
    ids = await _session(tmp_path / "project")
    skill = get_user_plugins_root() / "skills" / "probe" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(MARKER, encoding="utf-8")

    for endpoint in ("execute", "test", "batch"):
        result = _result(await _run(client, "read", ids, agent="self-improve", endpoint=endpoint, filePath=str(skill)))
        assert result["success"] is False, (endpoint, result)
        assert MARKER not in json.dumps(result), endpoint


@pytest.mark.asyncio
async def test_a_member_cannot_use_a_session_bound_to_a_hidden_agent(
    client: AsyncClient, sandbox_setting, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    # Its write access to the session (the agent test entry makes one for any agent) is not enough.
    from flocks.auth.context import AuthUser
    from flocks.server import auth as auth_module

    member = AuthUser(id="usr_member", username="member", role="member", status="active")

    class _Stored:
        def to_auth_user(self) -> AuthUser:
            return member

    async def _has_users():
        return True

    async def _user_by_cookie(_cookie: str):
        return _Stored()

    monkeypatch.setattr(auth_module.AuthService, "has_users", _has_users)
    monkeypatch.setattr(auth_module.AuthService, "get_user_by_session_id", _user_by_cookie)
    sandbox_setting({"mode": "on"})
    (tmp_path / "project").mkdir()
    session = await Session.create(
        project_id="default", directory=str(tmp_path / "project"), title="[Test] self-improve",
        agent="self-improve", owner_user_id=member.id, owner_username=member.username,
    )
    message = await Message.create(session_id=session.id, role=MessageRole.USER, content="run", agent="self-improve")

    response = await client.post(
        "/api/tools/read/execute",
        headers={"cookie": "flocks_session=member-cookie"},
        json={"params": {"filePath": "notes.txt"}, "sessionID": session.id, "messageID": message.id},
    )

    result = _result(response)
    assert result["success"] is False
    assert "reserved for the system" in (result.get("error") or "")
