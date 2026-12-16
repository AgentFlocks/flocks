"""A signed-in browser user cannot attach a file by its path on the server.

Parts carrying ``file://`` or a local ``/api/file/download?path=`` URL are
read for the model when the prompt runs, possibly much later from the prompt
queue; without a check a signed-in user could attach any file the server can
read, and a path checked when sent can name another file when read.
``uploadID`` and ``data:`` attachments (what the WebUI sends) and the
API-token clients (TUI, CLI, ACP) keep working.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import pytest
from httpx import AsyncClient

from flocks.auth.context import AuthUser
from flocks.session.session import Session

_MEMBER = AuthUser(
    id="usr_attach_member", username="attach-member", role="member", status="active", must_reset_password=False,
)
_ADMIN = AuthUser(
    id="usr_attach_admin", username="attach-admin", role="admin", status="active", must_reset_password=False,
)


def _patch_cookie_users(monkeypatch: pytest.MonkeyPatch) -> None:
    from flocks.server import auth as auth_module

    users = {"member-cookie": _MEMBER, "admin-cookie": _ADMIN}

    class _Stored:
        def __init__(self, user: AuthUser) -> None:
            self._user = user

        def to_auth_user(self) -> AuthUser:
            return self._user

    async def _has_users():
        return True

    async def _by_cookie(value: str):
        user = users.get(value)
        return _Stored(user) if user else None

    monkeypatch.setattr(auth_module.AuthService, "has_users", _has_users)
    monkeypatch.setattr(auth_module.AuthService, "get_user_by_session_id", _by_cookie)


async def _owned_session(owner: AuthUser) -> str:
    session = await Session.create(
        project_id="default",
        directory=str(Path.cwd()),
        title="attachment-paths",
        agent="rex",
        owner_user_id=owner.id,
        owner_username=owner.username,
    )
    return session.id


def _file_part(url: str) -> dict:
    return {"type": "file", "url": url, "mime": "text/plain", "filename": "note.txt"}


def _outside_file(tmp_path: Path) -> Path:
    target = tmp_path / "outside" / "secret.txt"
    target.parent.mkdir(parents=True)
    target.write_text("top secret", encoding="utf-8")
    return target


async def _post(client: AsyncClient, session_id: str, cookie: str, parts: list[dict], route: str = "message"):
    headers = {"cookie": f"flocks_session={cookie}"}
    body = {"parts": [{"type": "text", "text": "see attachment"}, *parts], "noReply": True}
    return await client.post(f"/api/session/{session_id}/{route}", headers=headers, json=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("cookie,owner", [("member-cookie", _MEMBER), ("admin-cookie", _ADMIN)])
@pytest.mark.parametrize("route", ["message", "prompt_async", "prompt_queue"])
async def test_browser_user_cannot_attach_a_host_file_outside_the_allowed_roots(
    client: AsyncClient, monkeypatch, tmp_path, cookie, owner, route,
) -> None:
    _patch_cookie_users(monkeypatch)
    session_id = await _owned_session(owner)
    secret = _outside_file(tmp_path)

    for url in (secret.as_uri(), f"/api/file/download?path={quote(str(secret))}"):
        response = await _post(client, session_id, cookie, [_file_part(url)], route=route)
        assert response.status_code == 403, (url, response.text)
        assert "Attach files by uploading them" in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "prompt_queue"])
async def test_a_path_inside_the_allowed_roots_is_refused_too(client: AsyncClient, monkeypatch, route) -> None:
    """Checked when sent is not enough: the file is read when the prompt runs,
    and by then the name can lead somewhere else (a link swapped in)."""
    from flocks.config.config import Config

    _patch_cookie_users(monkeypatch)
    session_id = await _owned_session(_MEMBER)
    allowed = Config.get_data_path() / "attachment-paths" / "ok.txt"
    allowed.parent.mkdir(parents=True, exist_ok=True)
    allowed.write_text("fine", encoding="utf-8")

    for url in (allowed.as_uri(), f"/api/file/download?path={quote(str(allowed))}"):
        response = await _post(client, session_id, "member-cookie", [_file_part(url)], route=route)
        assert response.status_code == 403, (url, response.text)


@pytest.mark.asyncio
async def test_api_token_clients_keep_attaching_local_files(client: AsyncClient, tmp_path) -> None:
    # The default test client authenticates with the server API token, as the
    # TUI/CLI do; they attach files of this machine by path.
    session = await Session.create(
        project_id="default", directory=str(Path.cwd()), title="tui-attach", agent="rex",
    )
    local = _outside_file(tmp_path)
    response = await client.post(
        f"/api/session/{session.id}/message",
        json={"parts": [{"type": "text", "text": "read"}, _file_part(local.as_uri())], "noReply": True},
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_data_url_attachments_are_not_path_checked(client: AsyncClient, monkeypatch) -> None:
    _patch_cookie_users(monkeypatch)
    session_id = await _owned_session(_MEMBER)
    data_url = "data:text/plain;base64,aGVsbG8="
    response = await _post(client, session_id, "member-cookie", [_file_part(data_url)])
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_unparsable_attachment_url_is_a_client_error(client: AsyncClient, monkeypatch) -> None:
    _patch_cookie_users(monkeypatch)
    session_id = await _owned_session(_MEMBER)
    response = await _post(client, session_id, "member-cookie", [_file_part("file://[::1/x")])
    assert response.status_code == 400, response.text


@pytest.mark.asyncio
async def test_queued_data_url_image_still_works(client: AsyncClient, monkeypatch) -> None:
    """The queue writes a data: image to the uploads directory as a file: URL
    after the check; the WebUI's own images are not taken for host paths."""
    _patch_cookie_users(monkeypatch)
    session_id = await _owned_session(_MEMBER)
    image = {"type": "file", "url": "data:image/png;base64,iVBORw0KGgo=", "mime": "image/png", "filename": "a.png"}
    response = await _post(client, session_id, "member-cookie", [image], route="prompt_queue")
    assert response.status_code == 202 and response.json()["status"] == "queued", response.text


@pytest.mark.asyncio
async def test_a_slash_command_cannot_carry_a_host_file_either(client: AsyncClient, monkeypatch, tmp_path) -> None:
    """``/command`` hands its extra parts to the same prompt pipeline (``/init`` takes attachments)."""
    _patch_cookie_users(monkeypatch)
    session_id = await _owned_session(_MEMBER)
    secret = _outside_file(tmp_path)

    for url in (secret.as_uri(), f"/api/file/download?path={quote(str(secret))}"):
        response = await client.post(
            f"/api/session/{session_id}/command",
            headers={"cookie": "flocks_session=member-cookie"},
            json={"command": "init", "arguments": "", "parts": [_file_part(url)]},
        )
        assert response.status_code == 403, (url, response.text)
        assert "Attach files by uploading them" in response.text
