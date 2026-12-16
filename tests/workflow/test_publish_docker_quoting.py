"""Docker publishing quotes the workflow values it puts into ``sh -lc``."""

from __future__ import annotations

import json
import shlex
from typing import Any

import pytest

from flocks.workflow import center


@pytest.mark.asyncio
async def test_docker_service_command_keeps_workflow_id_one_argument(monkeypatch, tmp_path) -> None:
    # A shell metacharacter is allowed in a workflow id (only path characters
    # are refused); in the service command it must stay part of the argument.
    workflow_id = "wf;touch${IFS}pwned"
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(
        json.dumps(
            {
                "id": "wf",
                "start": "n1",
                "nodes": [{"id": "n1", "type": "python", "code": "outputs['ok'] = True"}],
                "edges": [],
            }
        ),
        encoding="utf-8",
    )
    release_snapshot = tmp_path / "release" / "workflow.json"
    release_snapshot.parent.mkdir()
    store: dict[str, Any] = {
        f"workflow_registry/{workflow_id}": {
            "workflowId": workflow_id,
            "workflowPath": str(workflow_path),
            "publishStatus": "inactive",
        },
    }
    docker_commands: list[list[str]] = []

    async def fake_read(key):
        return store.get(str(key))

    async def fake_write(key, value):
        store[str(key)] = value

    async def fake_remove(key):
        store.pop(str(key), None)
        return True

    async def fake_snapshot(*_args, **_kwargs):
        return release_snapshot

    async def no_requirements(*_args, **_kwargs):
        return False

    async def fixed_port(*_args, **_kwargs):
        return 26001

    async def fake_exec_docker(cmd, *args, **kwargs):
        docker_commands.append(list(cmd))
        raise RuntimeError("stop after building the command")

    async def fake_stop_container(_name):
        return True

    monkeypatch.setenv("FLOCKS_WORKFLOW_SERVICE_RUNTIME_INSTALL", "1")
    monkeypatch.setattr(center.WorkflowStore, "kv_get", fake_read)
    monkeypatch.setattr(center.WorkflowStore, "kv_put", fake_write)
    monkeypatch.setattr(center.WorkflowStore, "kv_remove", fake_remove)
    monkeypatch.setattr(center, "_write_release_snapshot", fake_snapshot)
    monkeypatch.setattr(center, "_write_requirements_snapshot", no_requirements)
    monkeypatch.setattr(center, "_service_cache_dir", lambda _name: tmp_path)
    monkeypatch.setattr(center.Config, "get_config_path", lambda: tmp_path / "missing-config")
    monkeypatch.setattr(center, "resolve_python_package_index_url", lambda: None)
    monkeypatch.setattr(center, "_allocate_port", fixed_port)
    monkeypatch.setattr(center, "exec_docker", fake_exec_docker)
    monkeypatch.setattr(center, "_stop_and_remove_container", fake_stop_container)

    with pytest.raises(Exception):
        await center._publish_workflow_docker(workflow_id, port=26001)

    assert docker_commands, "docker run was not reached"
    cmd = docker_commands[0]
    assert cmd[-3:-1] == ["sh", "-lc"]
    # Tokenise as the shell does: ``;`` outside quotes ends a command.
    lexer = shlex.shlex(cmd[-1], posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    argv = list(lexer)
    # The id is exactly one argument after --workflow-id: no second command.
    assert argv[argv.index("--workflow-id") + 1] == workflow_id
    assert argv[argv.index("--workflow") + 1] == f"/runtime/{release_snapshot.name}"
    assert ";" not in argv
