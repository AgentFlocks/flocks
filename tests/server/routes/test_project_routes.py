import asyncio
import os
from pathlib import Path

import pytest
from fastapi import HTTPException, status
from httpx import AsyncClient

from flocks.auth.context import AuthUser
from flocks.project.project import Project
from flocks.session.session import Session
from flocks.storage.storage import Storage


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_sessions", [False, True])
async def test_extension_delete_guard_runs_before_archiving_or_hiding_project(client, tmp_path, monkeypatch, keep_sessions):
    from flocks.project import lifecycle
    from flocks.project.project import ProjectDeletionError
    from unittest.mock import AsyncMock

    monkeypatch.setattr(lifecycle, "_deletion_guards", {})
    created = await client.post("/api/project", json={"name": "Active extension", "worktree": str(tmp_path / "extension")})
    assert created.status_code == 200

    async def deny(project, owner_id):
        raise ProjectDeletionError("active extension task")

    lifecycle.register_project_deletion_guard("test", deny)
    list_sessions = AsyncMock(side_effect=AssertionError("must refuse before session changes"))
    monkeypatch.setattr(Session, "list_all_unfiltered", list_sessions)
    response = await client.delete(f"/api/project/{created.json()['id']}", params={"keepSessions": keep_sessions})
    assert response.status_code == 409
    list_sessions.assert_not_awaited()


@pytest.mark.asyncio
async def test_audit_workspace_does_not_adopt_session_manager_projects(
    client: AsyncClient,
    tmp_path: Path,
):
    session_projects = []
    for index in range(4):
        response = await client.post(
            "/api/project",
            json={"name": f"Chat project {index}", "worktree": str(tmp_path / f"chat-{index}")},
        )
        assert response.status_code == status.HTTP_200_OK
        session_projects.append(response.json())

    session_response = await client.post(
        "/api/session",
        json={"title": "Existing conversation", "projectID": session_projects[0]["id"]},
    )
    assert session_response.status_code == status.HTTP_200_OK
    session = session_response.json()
    workbench_response = await client.get("/api/project")
    assert workbench_response.status_code == status.HTTP_200_OK
    before = {item["id"]: item for item in workbench_response.json()}
    assert set(before) == {item["id"] for item in session_projects}
    assert before[session_projects[0]["id"]]["sessionCount"] == 1

    empty_audit = await client.get("/api/project", params={"scope": "code-security"})
    assert empty_audit.status_code == status.HTTP_200_OK
    assert empty_audit.json() == []

    audit_response = await client.post(
        "/api/project",
        json={"name": "Audit source", "worktree": str(tmp_path / "audit"), "scope": "code-security"},
    )
    assert audit_response.status_code == status.HTTP_200_OK
    audit_project = audit_response.json()
    other_response = await client.post(
        "/api/project",
        json={"name": "Other workspace", "worktree": str(tmp_path / "other"), "scope": "extension-b"},
    )
    assert other_response.status_code == status.HTTP_200_OK

    audit_list = await client.get("/api/project/", params={"scope": "code-security"})
    assert audit_list.status_code == status.HTTP_200_OK
    assert [item["id"] for item in audit_list.json()] == [audit_project["id"]]
    assert audit_list.json()[0]["sessionCount"] == 0
    workbench_after = await client.get("/api/project", params={"scope": "workbench"})
    assert workbench_after.status_code == status.HTTP_200_OK
    assert {item["id"]: item for item in workbench_after.json()} == before
    session_after = await client.get(f"/api/session/{session['id']}")
    assert session_after.status_code == status.HTTP_200_OK
    assert session_after.json()["projectID"] == session_projects[0]["id"]


@pytest.mark.asyncio
async def test_project_crud_uses_registry_without_project_database_rows(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "labs"
    worktree.mkdir()

    create_response = await client.post(
        "/api/project",
        json={"name": "Labs", "worktree": str(worktree)},
    )
    assert create_response.status_code == status.HTTP_200_OK
    project = create_response.json()
    assert project["id"].startswith("prj_")
    assert await Storage.list_keys(prefix="project/") == []

    list_response = await client.get("/api/project")
    assert list_response.status_code == status.HTTP_200_OK
    projects = list_response.json()
    assert [item["id"] for item in projects] == [project["id"]]
    assert all(item["isDefault"] is False for item in projects)

    rename_response = await client.patch(
        f"/api/project/{project['id']}",
        json={"name": "Security Labs"},
    )
    assert rename_response.status_code == status.HTTP_200_OK
    assert rename_response.json()["name"] == "Security Labs"

    retained_file = worktree / "keep.txt"
    retained_file.write_text("project files stay", encoding="utf-8")
    session_response = await client.post(
        "/api/session",
        json={"title": "Delete with project", "projectID": project["id"]},
    )
    assert session_response.status_code == status.HTTP_200_OK
    session_id = session_response.json()["id"]
    other_session_response = await client.post(
        "/api/session",
        json={"title": "Keep archived", "projectID": project["id"]},
    )
    assert other_session_response.status_code == status.HTTP_200_OK
    other_session_id = other_session_response.json()["id"]

    delete_response = await client.delete(f"/api/project/{project['id']}")
    assert delete_response.status_code == status.HTTP_200_OK
    assert worktree.exists()
    assert retained_file.read_text(encoding="utf-8") == "project files stay"
    assert (await client.get("/api/project")).json() == []
    assert (await client.get(f"/api/session/{session_id}")).status_code == status.HTTP_404_NOT_FOUND
    archived = (
        await client.get(
            "/api/session",
            params={"status": "archived", "view": "list", "manager": "true", "roots": "true"},
        )
    ).json()
    archived_by_id = {item["id"]: item for item in archived}
    assert archived_by_id[session_id]["projectName"] == "Security Labs"
    assert other_session_id in archived_by_id
    assert (await Session.get(project["id"], session_id)).status == "archived"

    restore_response = await client.post(f"/api/session/{session_id}/restore")
    assert restore_response.status_code == status.HTTP_200_OK
    assert restore_response.json()["status"] == "active"
    restored_projects = (await client.get("/api/project")).json()
    assert [item["id"] for item in restored_projects] == [project["id"]]
    assert restored_projects[0]["name"] == "Security Labs"
    assert (await Session.get(project["id"], session_id)).status == "active"
    assert (await Session.get(project["id"], other_session_id)).status == "archived"


@pytest.mark.asyncio
async def test_create_project_creates_missing_directory(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "workspace" / "created-by-project"

    response = await client.post(
        "/api/project",
        json={"name": "Created Project", "worktree": str(worktree)},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["worktree"] == str(worktree.resolve())
    assert worktree.is_dir()


@pytest.mark.asyncio
async def test_move_regular_task_into_project(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "move-target"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Move Target", "worktree": str(worktree)},
        )
    ).json()
    session = (
        await client.post(
            "/api/session",
            json={"title": "Move me"},
        )
    ).json()

    response = await client.patch(
        f"/api/session/{session['id']}/project",
        json={"projectID": project["id"]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["projectID"] == project["id"]
    assert response.json()["effectiveProjectID"] == project["id"]
    assert response.json()["directory"] == str(worktree.resolve())
    assert await Session.get(session["projectID"], session["id"]) is None
    moved = await Session.get(project["id"], session["id"])
    assert moved is not None and moved.directory == str(worktree.resolve())


@pytest.mark.asyncio
async def test_move_rejects_active_prompt_chain(
    client: AsyncClient,
    tmp_path: Path,
):
    from flocks.server.routes import session as session_routes

    worktree = tmp_path / "busy-move-target"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Busy Move Target", "worktree": str(worktree)},
        )
    ).json()
    session = (await client.post("/api/session", json={"title": "Busy"})).json()

    session_routes._set_prompt_chain_active(session["id"], True)
    try:
        response = await client.patch(
            f"/api/session/{session['id']}/project",
            json={"projectID": project["id"]},
        )
    finally:
        session_routes._set_prompt_chain_active(session["id"], False)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert await Session.get(session["projectID"], session["id"]) is not None


@pytest.mark.asyncio
async def test_move_blocks_replay_of_messages_from_previous_project(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "history-move-target"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "History Move Target", "worktree": str(worktree)},
        )
    ).json()
    session = (await client.post("/api/session", json={"title": "History"})).json()
    assert (
        await client.post(
            f"/api/session/{session['id']}/message",
            json={
                "parts": [{"type": "text", "text": "Before moving"}],
                "noReply": True,
                "mockReply": "Old project reply",
            },
        )
    ).status_code == status.HTTP_200_OK
    messages = (await client.get(f"/api/session/{session['id']}/message")).json()
    user_message = next(item for item in messages if item["info"]["role"] == "user")
    text_part = next(part for part in user_message["parts"] if part["type"] == "text")
    assert (
        await client.patch(
            f"/api/session/{session['id']}/project",
            json={"projectID": project["id"]},
        )
    ).status_code == status.HTTP_200_OK

    response = await client.post(
        f"/api/session/{session['id']}/message/{user_message['info']['id']}/resend",
        json={"text": "Do not replay", "partID": text_part["id"]},
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    assert "移动项目前" in response.text
    revert_response = await client.post(
        f"/api/session/{session['id']}/revert",
        json={"messageID": user_message["info"]["id"]},
    )
    assert revert_response.status_code == status.HTTP_409_CONFLICT


@pytest.mark.asyncio
async def test_clear_resets_move_boundary_for_new_message_replay(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from flocks.server.routes import session as session_routes

    worktree = tmp_path / "clear-move-target"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Clear Move Target", "worktree": str(worktree)},
        )
    ).json()
    session = (await client.post("/api/session", json={"title": "Clear History"})).json()
    assert (
        await client.post(
            f"/api/session/{session['id']}/message",
            json={"parts": [{"type": "text", "text": "Before moving"}], "noReply": True},
        )
    ).status_code == status.HTTP_200_OK
    assert (
        await client.patch(
            f"/api/session/{session['id']}/project",
            json={"projectID": project["id"]},
        )
    ).status_code == status.HTTP_200_OK
    assert (
        await client.post(f"/api/session/{session['id']}/clear")
    ).status_code == status.HTTP_200_OK

    moved = await Session.get(project["id"], session["id"])
    assert moved is not None
    assert "projectMove" not in moved.metadata

    assert (
        await client.post(
            f"/api/session/{session['id']}/message",
            json={"parts": [{"type": "text", "text": "After clearing"}], "noReply": True},
        )
    ).status_code == status.HTTP_200_OK
    messages = (await client.get(f"/api/session/{session['id']}/message")).json()
    user_message = next(item for item in messages if item["info"]["role"] == "user")
    text_part = next(part for part in user_message["parts"] if part["type"] == "text")
    scheduled_coroutines = []

    def close_scheduled_coro(coro, **_kwargs):
        scheduled_coroutines.append(coro)
        coro.close()

    monkeypatch.setattr(session_routes, "_schedule_background_coro", close_scheduled_coro)

    replay_response = await client.post(
        f"/api/session/{session['id']}/message/{user_message['info']['id']}/resend",
        json={"text": "Replay after clearing", "partID": text_part["id"]},
    )

    assert replay_response.status_code == status.HTTP_202_ACCEPTED
    assert len(scheduled_coroutines) == 1


@pytest.mark.asyncio
async def test_restore_archived_task_keeps_project_removed_when_directory_is_missing(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "missing-after-remove"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Missing Project", "worktree": str(worktree)},
        )
    ).json()
    session = (
        await client.post(
            "/api/session",
            json={"title": "Still Archived", "projectID": project["id"]},
        )
    ).json()
    assert (await client.delete(f"/api/project/{project['id']}")).status_code == status.HTTP_200_OK
    worktree.rmdir()

    restore_response = await client.post(f"/api/session/{session['id']}/restore")

    assert restore_response.status_code == status.HTTP_409_CONFLICT
    assert "directory is unavailable" in restore_response.text
    assert (await client.get("/api/project")).json() == []
    stored = await Session.get(project["id"], session["id"])
    assert stored is not None and stored.status == "archived"


@pytest.mark.asyncio
async def test_project_removal_waits_for_inflight_session_creation(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    worktree = tmp_path / "concurrent-remove"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Concurrent", "worktree": str(worktree)},
        )
    ).json()
    create_started = asyncio.Event()
    allow_create = asyncio.Event()
    original_set = Storage.set

    async def blocked_set(key, value, *args, **kwargs):
        if key.startswith(f"session:{project['id']}:"):
            create_started.set()
            await allow_create.wait()
        return await original_set(key, value, *args, **kwargs)

    monkeypatch.setattr(Storage, "set", blocked_set)
    create_task = asyncio.create_task(
        client.post(
            "/api/session",
            json={"title": "Concurrent task", "projectID": project["id"]},
        )
    )
    await create_started.wait()
    delete_task = asyncio.create_task(client.delete(f"/api/project/{project['id']}"))

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(delete_task), timeout=0.05)

    allow_create.set()
    create_response, delete_response = await asyncio.gather(create_task, delete_task)

    assert create_response.status_code == status.HTTP_200_OK
    assert delete_response.status_code == status.HTTP_200_OK
    created = await Session.get(project["id"], create_response.json()["id"])
    assert created is not None and created.status == "archived"


@pytest.mark.asyncio
async def test_project_delete_restores_earlier_tasks_when_later_archive_fails(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from flocks.server.routes import session as session_routes

    worktree = tmp_path / "archive-rollback"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Archive rollback", "worktree": str(worktree)},
        )
    ).json()
    session_ids = [
        (
            await client.post(
                "/api/session",
                json={"title": title, "projectID": project["id"]},
            )
        ).json()["id"]
        for title in ("First", "Second")
    ]
    original_archive = session_routes.archive_session_for_user
    calls = 0

    async def fail_second_archive(session_id, user):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise HTTPException(status_code=409, detail="archive failed")
        return await original_archive(session_id, user)

    monkeypatch.setattr(
        session_routes,
        "archive_session_for_user",
        fail_second_archive,
    )

    response = await client.delete(f"/api/project/{project['id']}")

    assert response.status_code == status.HTTP_409_CONFLICT
    assert [item["id"] for item in (await client.get("/api/project")).json()] == [
        project["id"]
    ]
    stored = [await Session.get(project["id"], session_id) for session_id in session_ids]
    assert all(session is not None and session.status == "active" for session in stored)


@pytest.mark.asyncio
async def test_duplicate_project_directory_returns_existing_project(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "same"
    worktree.mkdir()

    first = await client.post(
        "/api/project",
        json={"name": "First", "worktree": str(worktree)},
    )
    second = await client.post(
        "/api/project",
        json={"name": "Second", "worktree": str(worktree / ".")},
    )

    assert first.status_code == status.HTTP_200_OK
    assert second.status_code == status.HTTP_200_OK
    assert second.json()["id"] == first.json()["id"]
    assert len((await client.get("/api/project")).json()) == 1


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory search permission enforced for this account",
)
@pytest.mark.asyncio
async def test_project_list_reports_unreachable_worktree_as_unreadable(
    client: AsyncClient,
    tmp_path: Path,
):
    """Issue #805: a parent without x permission must not turn the list into a 500."""

    old_home = tmp_path / "svc-old"
    worktree = old_home / "project-a"
    (worktree / ".git").mkdir(parents=True)
    created = await client.post(
        "/api/project",
        json={"name": "Moved", "worktree": str(worktree)},
    )
    assert created.status_code == status.HTTP_200_OK, created.text
    assert created.json()["vcs"] == "git"

    old_home.chmod(0o600)
    try:
        listed = await client.get("/api/project")
        fetched = await client.get(f"/api/project/{created.json()['id']}")
    finally:
        old_home.chmod(0o700)

    assert listed.status_code == status.HTTP_200_OK, listed.text
    assert [(item["id"], item["pathStatus"], item["vcs"]) for item in listed.json()] == [
        (created.json()["id"], "unreadable", None),
    ]
    assert fetched.status_code == status.HTTP_200_OK, fetched.text
    assert fetched.json()["pathStatus"] == "unreadable"


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory search permission enforced for this account",
)
@pytest.mark.asyncio
async def test_create_project_reports_unreachable_directory_as_not_readable(
    client: AsyncClient,
    tmp_path: Path,
):
    """INC-61BE1F94: a folder the service account cannot reach is a permission to
    grant, not a missing directory, and never a 500 carrying the server's path."""

    parent = tmp_path / "svc-denied"
    worktree = parent / "repo"
    worktree.mkdir(parents=True)
    parent.chmod(0o600)
    try:
        response = await client.post(
            "/api/project",
            json={"name": "Denied", "worktree": str(worktree)},
        )
    finally:
        parent.chmod(0o700)

    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.text
    assert response.json()["message"] == "Project directory is not readable"


@pytest.mark.asyncio
async def test_folder_browser_starts_at_home_when_path_is_omitted(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    home = Path.home().resolve()
    monkeypatch.setenv("FLOCKS_PROJECT_ROOTS", str(home))

    response = await client.get("/api/project/folders")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["path"] == str(home)


@pytest.mark.asyncio
async def test_folder_browser_lists_directories_and_blocks_outside_root(
    client: AsyncClient,
    tmp_path: Path,
):
    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)

    response = await client.get("/api/project/folders", params={"path": str(parent)})

    assert response.status_code == status.HTTP_200_OK
    payload = response.json()
    assert payload["path"] == str(parent.resolve())
    assert {entry["name"] for entry in payload["entries"]} == {"child"}

    outside = await client.get("/api/project/folders", params={"path": str(Path.home())})
    assert outside.status_code == status.HTTP_403_FORBIDDEN

    escape_link = parent / "escape"
    escape_link.symlink_to(Path.home(), target_is_directory=True)
    escaped_listing = await client.get(
        "/api/project/folders",
        params={"path": str(escape_link)},
    )
    assert escaped_listing.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_folder_browser_opens_on_nearest_existing_ancestor_of_a_directory_not_created_yet(
    client: AsyncClient,
    tmp_path: Path,
):
    # INC-14B4A77C: the folder dialog fills in "<root>/<name>", which is only
    # created on save, and its Browse button asks for that directory.
    parent = tmp_path / "parent"
    (parent / "child").mkdir(parents=True)
    not_created = parent / "new-folder" / "src"

    strict = await client.get("/api/project/folders", params={"path": str(not_created)})
    assert strict.status_code == status.HTTP_400_BAD_REQUEST

    response = await client.get(
        "/api/project/folders",
        params={"path": str(not_created), "nearest": "true"},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    payload = response.json()
    assert payload["missing"] is True
    assert payload["path"] == str(parent.resolve())
    assert payload["parent"] == str(tmp_path.resolve())
    assert {entry["name"] for entry in payload["entries"]} == {"child"}
    assert not not_created.exists() and not not_created.parent.exists()

    existing = await client.get(
        "/api/project/folders",
        params={"path": str(parent), "nearest": "true"},
    )
    assert existing.status_code == status.HTTP_200_OK, existing.text
    assert existing.json()["missing"] is False
    assert existing.json()["path"] == str(parent.resolve())

    default = await client.get("/api/project/folders", params={"nearest": "true"})
    assert default.status_code == status.HTTP_200_OK, default.text
    assert default.json()["missing"] is False


@pytest.mark.asyncio
async def test_folder_browser_nearest_ancestor_stays_inside_the_allowed_roots(
    client: AsyncClient,
    tmp_path: Path,
):
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "notes.txt").write_text("a file")
    escape_link = parent / "escape"
    escape_link.symlink_to(Path.home(), target_is_directory=True)

    async def browse(path: str):
        return await client.get("/api/project/folders", params={"path": path, "nearest": "true"})

    # Nothing outside the roots is listed, whether or not the directory exists.
    outside = await browse(str(Path.home() / "inc-14b4a77c-not-created" / "src"))
    assert outside.status_code == status.HTTP_403_FORBIDDEN
    through_link = await browse(str(escape_link / "inc-14b4a77c-not-created"))
    assert through_link.status_code == status.HTTP_403_FORBIDDEN
    # A file cannot become a project directory, and neither can a path below one.
    assert (await browse(str(parent / "notes.txt"))).status_code == status.HTTP_400_BAD_REQUEST
    assert (await browse(str(parent / "notes.txt" / "below"))).status_code == status.HTTP_400_BAD_REQUEST
    # Only an absolute path has ancestors worth offering.
    assert (await browse("inc-14b4a77c-relative/new")).status_code == status.HTTP_400_BAD_REQUEST
    # The climb is bounded: a directory far below anything that exists is not looked for.
    from flocks.server.routes.project import _NEAREST_ANCESTOR_LEVELS

    within_reach = parent.joinpath(*["new"] * _NEAREST_ANCESTOR_LEVELS)
    reached = await browse(str(within_reach))
    assert reached.status_code == status.HTTP_200_OK, reached.text
    assert reached.json()["path"] == str(parent.resolve())
    assert (await browse(str(within_reach / "new"))).status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.asyncio
@pytest.mark.parametrize("nearest", ["false", "true"])
async def test_folder_browser_rejects_a_path_with_a_nul_byte(
    client: AsyncClient,
    tmp_path: Path,
    nearest: str,
):
    response = await client.get(
        "/api/project/folders",
        params={"path": f"{tmp_path}/a\x00b", "nearest": nearest},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.asyncio
async def test_project_local_sharing_includes_existing_and_future_sessions(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from flocks.server.routes import project as project_routes
    from flocks.server.routes import session as session_routes

    owner = AuthUser(id="usr_owner", username="owner", role="member", status="active")
    viewer = AuthUser(id="usr_viewer", username="viewer", role="member", status="active")
    worktree = tmp_path / "shared-project"
    worktree.mkdir()
    project = await Project.create(
        owner_id=owner.id,
        name="Shared Project",
        worktree=str(worktree),
    )
    existing = await Session.create(
        project_id=project.id,
        directory=str(worktree),
        title="Existing session",
        owner_user_id=owner.id,
        owner_username=owner.username,
    )

    monkeypatch.setattr(project_routes, "require_user", lambda _request: owner)
    share_response = await client.post(f"/api/project/{project.id}/share-local")

    assert share_response.status_code == status.HTTP_200_OK
    assert share_response.json()["isShared"] is True

    future = await Session.create(
        project_id=project.id,
        directory=str(worktree),
        title="Future session",
        owner_user_id=owner.id,
        owner_username=owner.username,
    )

    monkeypatch.setattr(project_routes, "require_user", lambda _request: viewer)
    project_list = (await client.get("/api/project")).json()
    shared_project = next(item for item in project_list if item["id"] == project.id)
    assert shared_project["isShared"] is True
    assert shared_project["canWrite"] is False
    assert shared_project["canDelete"] is False

    non_owner_share = await client.post(f"/api/project/{project.id}/share-local")
    assert non_owner_share.status_code == status.HTTP_404_NOT_FOUND

    monkeypatch.setattr(session_routes, "require_user", lambda _request: viewer)
    session_list = (
        await client.get(
            "/api/session",
            params={"view": "list", "manager": True, "projectID": project.id},
        )
    ).json()
    assert {item["id"] for item in session_list} == {existing.id, future.id}
    assert all(item["effectiveProjectID"] == project.id for item in session_list)
    assert all(item["isShared"] is True for item in session_list)
    assert all(item["canWrite"] is False for item in session_list)

    monkeypatch.setattr(project_routes, "require_user", lambda _request: owner)
    unshare_response = await client.post(f"/api/project/{project.id}/unshare-local")
    assert unshare_response.status_code == status.HTTP_200_OK
    assert unshare_response.json()["isShared"] is False

    monkeypatch.setattr(project_routes, "require_user", lambda _request: viewer)
    assert project.id not in {item["id"] for item in (await client.get("/api/project")).json()}
    monkeypatch.setattr(session_routes, "require_user", lambda _request: viewer)
    assert (
        await client.get(
            "/api/session",
            params={"view": "list", "manager": True, "projectID": project.id},
        )
    ).json() == []


@pytest.mark.asyncio
async def test_project_counts_and_session_lists_are_user_scoped(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    from flocks.server.routes import project as project_routes
    from flocks.server.routes import session as session_routes

    alice = AuthUser(id="usr_alice", username="alice", role="member", status="active")
    bob = AuthUser(id="usr_bob", username="bob", role="member", status="active")

    alice_worktree = tmp_path / "alice-project"
    alice_worktree.mkdir()
    monkeypatch.setattr(project_routes, "require_user", lambda _request: alice)
    project_response = await client.post(
        "/api/project",
        json={"name": "Alice Project", "worktree": str(alice_worktree)},
    )
    alice_project = project_response.json()

    monkeypatch.setattr(session_routes, "require_user", lambda _request: alice)
    alice_session = await client.post(
        "/api/session",
        json={"title": "Alice session", "projectID": alice_project["id"]},
    )
    assert alice_session.status_code == status.HTTP_200_OK

    monkeypatch.setattr(session_routes, "require_user", lambda _request: bob)
    bob_session = await client.post("/api/session", json={"title": "Bob session"})
    assert bob_session.status_code == status.HTTP_200_OK

    monkeypatch.setattr(session_routes, "require_user", lambda _request: alice)
    projects = (await client.get("/api/project")).json()
    assert projects[0]["id"] == alice_project["id"]
    assert projects[0]["sessionCount"] == 1

    second_alice_session = await client.post(
        "/api/session",
        json={"title": "Second Alice session", "projectID": alice_project["id"]},
    )
    assert second_alice_session.status_code == status.HTTP_200_OK
    refreshed_projects = (await client.get("/api/project")).json()
    assert refreshed_projects[0]["sessionCount"] == 2

    sessions = (
        await client.get(
            "/api/session",
            params={"view": "list", "manager": "true", "roots": "true"},
        )
    ).json()
    assert {item["title"] for item in sessions} == {
        "Alice session",
        "Second Alice session",
    }

    archive_response = await client.post(
        f"/api/session/{alice_session.json()['id']}/archive",
    )
    assert archive_response.status_code == status.HTTP_200_OK
    after_archive = (await client.get("/api/project")).json()
    assert after_archive[0]["sessionCount"] == 1


@pytest.mark.asyncio
async def test_session_title_update_invalidates_project_search_stats(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "search-project"
    worktree.mkdir()
    project = (
        await client.post(
            "/api/project",
            json={"name": "Search Project", "worktree": str(worktree)},
        )
    ).json()
    created = await client.post(
        "/api/session",
        json={"title": "Initial title", "projectID": project["id"]},
    )
    assert created.status_code == status.HTTP_200_OK

    initial = await client.get("/api/project", params={"search": "triage"})
    assert initial.status_code == status.HTTP_200_OK
    assert initial.json()[0]["matchedSessionCount"] == 0

    updated = await client.patch(
        f"/api/session/{created.json()['id']}",
        json={"title": "Triage findings"},
    )
    assert updated.status_code == status.HTTP_200_OK

    refreshed = await client.get("/api/project", params={"search": "triage"})
    assert refreshed.status_code == status.HTTP_200_OK
    assert refreshed.json()[0]["matchedSessionCount"] == 1


@pytest.mark.asyncio
async def test_project_removal_can_keep_its_tasks_as_ungrouped(
    client: AsyncClient,
    tmp_path: Path,
):
    worktree = tmp_path / "keep-tasks"
    project = (await client.post("/api/project", json={"name": "Keep", "worktree": str(worktree)})).json()
    session_id = (
        await client.post("/api/session", json={"title": "Still here", "projectID": project["id"]})
    ).json()["id"]

    response = await client.delete(f"/api/project/{project['id']}", params={"keepSessions": "true"})

    assert response.status_code == status.HTTP_200_OK
    assert [item["id"] for item in (await client.get("/api/project")).json()] == []
    session = (await client.get(f"/api/session/{session_id}")).json()
    assert session["status"] == "active"
    ungrouped = (await client.get("/api/session", params={"view": "list", "manager": "true", "projectID": "tasks"})).json()
    assert session_id in [item["id"] for item in ungrouped]
    assert worktree.is_dir()

    # Adding the folder again brings the task back under it.
    restored = (await client.post("/api/project", json={"name": "Keep", "worktree": str(worktree)})).json()
    assert restored["id"] == project["id"]
    grouped = (await client.get("/api/session", params={"view": "list", "manager": "true", "projectID": project["id"]})).json()
    assert session_id in [item["id"] for item in grouped]


@pytest.mark.asyncio
async def test_project_context_round_trip(client, tmp_path):
    worktree = tmp_path / "new"
    payload = {
        "name": "Rex project",
        "worktree": str(worktree),
        "description": "Review operational requirements",
        "references": [
            {"kind": "file", "path": str(tmp_path / "notes.txt")},
            {"kind": "folder", "path": str(tmp_path / "references")},
        ],
    }
    result = await client.post("/api/project", json=payload)
    assert result.status_code == 200
    project = result.json()
    assert project["scope"] == "workbench"
    persisted = (await client.get("/api/project/current", params={"projectID": project["id"]})).json()
    assert persisted["description"] == payload["description"]
    assert persisted["references"] == payload["references"]
    assert list(worktree.iterdir()) == []
    duplicate = await client.post("/api/project", json={**payload, "description": "different"})
    assert duplicate.status_code == 409
    invalid = await client.post("/api/project", json={**payload, "references": [{"kind": "file", "path": "relative.txt"}]})
    assert invalid.status_code == 400

    url = "/api/project/" + project["id"]
    assert (await client.patch(url, json={"name": "Renamed"})).json()["references"] == payload["references"]
    assert (await client.patch(url, json={"name": "Bad", "references": [{"kind": "file", "path": "relative"}]})).status_code == 400
    saved = await client.patch(url, json={"name": "Renamed", "description": "Updated", "references": []})
    assert saved.status_code == 200
    reopened = (await client.get(url)).json()
    assert (reopened["id"], reopened["worktree"], reopened["description"], reopened["references"]) == (
        project["id"], str(worktree), "Updated", []
    )


@pytest.mark.asyncio
async def test_remote_client_cannot_open_desktop_picker(client):
    result = await client.post("/api/project/choose-path", json={"kind": "folder"})
    assert result.status_code == 403


@pytest.mark.asyncio
async def test_default_project_parent_outside_workspace(client, tmp_path, monkeypatch):
    from flocks.workspace.manager import WorkspaceManager

    workspace = tmp_path / "workspace"
    allowed = tmp_path / "approved"
    allowed.mkdir()
    monkeypatch.setenv("FLOCKS_PROJECT_ROOTS", str(allowed))
    monkeypatch.setattr(WorkspaceManager.get_instance(), "get_workspace_dir", lambda: workspace)
    result = await client.get("/api/project/workspace-root")
    assert result.json() == {"path": str(workspace.resolve()), "projectParent": str(allowed.resolve())}
    response = await client.post("/api/project", json={"name": "Sample", "worktree": str(allowed / "Sample")})
    assert response.status_code == 200
    assert (allowed / "Sample").is_dir()
