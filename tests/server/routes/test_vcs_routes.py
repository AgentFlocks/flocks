"""``GET /vcs`` must never hang on a stuck ``git``."""

from __future__ import annotations

import subprocess

import pytest

from flocks.server.routes import vcs as vcs_routes


@pytest.mark.asyncio
async def test_vcs_git_subprocess_has_timeout_and_falls_back(monkeypatch, tmp_path):
    seen: list[dict] = []

    def fake_run(cmd, **kwargs):
        seen.append(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(vcs_routes.subprocess, "run", fake_run)
    response = await vcs_routes.get_vcs(directory=str(tmp_path))

    assert response.type is None and response.branch is None and response.dirty is False
    assert seen and all(k.get("timeout") == vcs_routes._GIT_TIMEOUT_SECONDS for k in seen)


@pytest.mark.asyncio
async def test_vcs_git_runs_without_the_repository_fsmonitor(monkeypatch, tmp_path):
    """A planted ``core.fsmonitor`` in the repository config is never executed."""
    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        commands.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="true\n", stderr="")

    monkeypatch.setattr(vcs_routes.subprocess, "run", fake_run)
    await vcs_routes.get_vcs(directory=str(tmp_path))

    assert commands and all(cmd[:3] == ["git", "-c", "core.fsmonitor=false"] for cmd in commands)
    status = next(cmd for cmd in commands if "status" in cmd)
    assert "--no-optional-locks" in status


@pytest.mark.asyncio
async def test_vcs_planted_fsmonitor_does_not_run(tmp_path):
    """Real git: a repository whose config names an fsmonitor hook."""
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "fsmonitor-ran"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "f.txt").write_text("x")
    subprocess.run(["git", "-C", str(repo), "config", "core.fsmonitor", f"touch {marker}; false"], check=True)

    response = await vcs_routes.get_vcs(directory=str(repo))

    assert response.type == "git"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_vcs_directory_is_for_administrators(tmp_path):
    from types import SimpleNamespace

    from fastapi import HTTPException

    def request_as(role):
        return SimpleNamespace(state=SimpleNamespace(auth_user=SimpleNamespace(id=f"usr_{role}", role=role)))

    with pytest.raises(HTTPException) as exc:
        await vcs_routes.get_vcs(directory=str(tmp_path), request=request_as("member"))
    assert exc.value.status_code == 403
    # Without a directory a member gets the server's own project, as before.
    response = await vcs_routes.get_vcs(directory=None, request=request_as("member"))
    assert response is not None
    response = await vcs_routes.get_vcs(directory=str(tmp_path), request=request_as("admin"))
    assert response.type is None
