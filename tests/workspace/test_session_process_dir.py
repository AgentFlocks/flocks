"""Intermediate files go to a per-session process directory, not to outputs/."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from flocks.session.prompt import SystemPrompt
from flocks.tool import truncation
from flocks.workspace.manager import WorkspaceManager


@pytest.fixture
def manager(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FLOCKS_WORKSPACE_DIR", str(tmp_path / "workspace"))
    WorkspaceManager._instance = None
    monkeypatch.setattr(truncation, "_OUTPUT_DIR", None)
    yield WorkspaceManager.get_instance()
    WorkspaceManager._instance = None


def test_process_dir_sits_beside_outputs_by_date_and_session(manager, tmp_path):
    day = dt.date(2026, 11, 18)

    path = manager.session_process_dir("ses_abc", today=day)

    assert path == tmp_path / "workspace" / "process" / "2026-11-18" / "ses_abc"
    # Nothing is created until something is written there.
    assert not path.exists()
    # Not an output: the session file panel and outputs/ stay deliverables only.
    path.mkdir(parents=True)
    (path / "notes.md").write_text("x", encoding="utf-8")
    assert manager.resolve_output_scope(path / "notes.md") is None


def test_process_dir_of_a_user_session_is_inside_that_user_scope(manager, tmp_path):
    path = manager.session_process_dir("ses_abc", username="alice", today=dt.date(2026, 11, 18))

    assert path == tmp_path / "workspace" / "users" / "alice" / "process" / "2026-11-18" / "ses_abc"


def test_process_dir_name_cannot_leave_the_scope(manager, tmp_path):
    path = manager.session_process_dir("../../etc", today=dt.date(2026, 11, 18))

    assert path.parent == tmp_path / "workspace" / "process" / "2026-11-18"
    assert ".." not in path.name


def test_truncated_tool_output_copies_go_to_process_not_outputs(manager, tmp_path):
    out = truncation._ensure_output_dir()

    assert out == tmp_path / "workspace" / "process" / "tool-output"
    assert "outputs" not in out.parts


def test_runtime_metadata_names_the_process_dir():
    block = SystemPrompt.runtime_metadata(process_dir="/ws/process/2026-11-18/ses_abc")[0]

    assert "use a filename-only path" in block
    assert "/ws/process/2026-11-18/ses_abc/" in block
    assert "name the deliverable files" in block


def test_runtime_metadata_without_process_dir_keeps_the_old_guidance():
    block = SystemPrompt.runtime_metadata()[0]

    assert "use a filename-only path" in block
    assert "Process files" not in block
