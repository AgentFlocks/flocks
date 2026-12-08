"""The user a sandbox container runs as: the service's own account unless configured."""

import os

import pytest

from flocks.sandbox import shared
from flocks.sandbox.config_hash import compute_sandbox_config_hash
from flocks.sandbox.docker import build_sandbox_create_args
from flocks.sandbox.shared import resolve_container_user
from flocks.sandbox.types import SandboxDockerConfig

pytestmark = pytest.mark.skipif(not hasattr(os, "getuid"), reason="no uid on this platform")


def _user_of(args):
    return args[args.index("--user") + 1] if "--user" in args else None


def test_container_runs_as_the_service_account_by_default(monkeypatch):
    """Root in the container, with every capability dropped, cannot write a workspace
    mounted from the service's account (`Permission denied` on a real Linux install)."""
    monkeypatch.setattr(shared.os, "getuid", lambda: 995)
    monkeypatch.setattr(shared.os, "getgid", lambda: 993)

    assert resolve_container_user(None) == "995:993"
    assert resolve_container_user("  ") == "995:993"
    args = build_sandbox_create_args("flocks-sbx-x", SandboxDockerConfig(), scope_key="agent:rex")
    assert _user_of(args) == "995:993"
    # Still without privileges: the user is not instead of the other restrictions.
    assert "--read-only" in args and args[args.index("--cap-drop") + 1] == "ALL"


def test_configured_user_is_kept(monkeypatch):
    monkeypatch.setattr(shared.os, "getuid", lambda: 995)
    monkeypatch.setattr(shared.os, "getgid", lambda: 993)

    assert resolve_container_user("sandbox") == "sandbox"
    args = build_sandbox_create_args("flocks-sbx-x", SandboxDockerConfig(user="0:0"), scope_key="agent:rex")
    assert _user_of(args) == "0:0"


def test_no_user_is_passed_where_there_is_no_uid(monkeypatch):
    monkeypatch.delattr(shared.os, "getuid")

    assert resolve_container_user(None) is None
    args = build_sandbox_create_args("flocks-sbx-x", SandboxDockerConfig(), scope_key="agent:rex")
    assert "--user" not in args


def test_a_container_of_another_account_is_rebuilt(monkeypatch):
    """The hash covers the user in effect, so containers made as root before this are replaced."""

    def config_hash():
        return compute_sandbox_config_hash(
            docker=SandboxDockerConfig(),
            workspace_access="rw",
            workspace_dir="/srv/ws",
            agent_workspace_dir="/srv/ws",
        )

    monkeypatch.setattr(shared.os, "getuid", lambda: 995)
    monkeypatch.setattr(shared.os, "getgid", lambda: 993)
    as_service = config_hash()
    assert config_hash() == as_service

    monkeypatch.setattr(shared.os, "getuid", lambda: 0)
    monkeypatch.setattr(shared.os, "getgid", lambda: 0)
    assert config_hash() != as_service


async def test_the_daemon_decides_between_the_service_account_and_no_user(monkeypatch):
    """A rootless Docker maps the container's root to the account running the daemon: there the
    service account's uid would land on a subordinate uid that cannot write the workspace."""
    from flocks.sandbox import docker as sandbox_docker

    monkeypatch.setattr(shared.os, "getuid", lambda: 995)
    monkeypatch.setattr(shared.os, "getgid", lambda: 993)
    answers = {"rootless": False}

    async def fake_is_rootless():
        return answers["rootless"]

    monkeypatch.setattr(sandbox_docker, "docker_is_rootless", fake_is_rootless)

    assert await sandbox_docker.sandbox_container_user(SandboxDockerConfig()) == "995:993"
    answers["rootless"] = True
    assert await sandbox_docker.sandbox_container_user(SandboxDockerConfig()) is None
    # What the configuration says wins either way.
    assert await sandbox_docker.sandbox_container_user(SandboxDockerConfig(user="0:0")) == "0:0"


def test_the_user_decided_for_the_daemon_goes_into_the_arguments_and_the_hash(monkeypatch):
    monkeypatch.setattr(shared.os, "getuid", lambda: 995)
    monkeypatch.setattr(shared.os, "getgid", lambda: 993)

    assert "--user" not in build_sandbox_create_args("flocks-sbx-x", SandboxDockerConfig(), scope_key="s", user=None)
    assert _user_of(build_sandbox_create_args("flocks-sbx-x", SandboxDockerConfig(), scope_key="s", user="7:7")) == "7:7"

    def config_hash(**kwargs):
        return compute_sandbox_config_hash(
            docker=SandboxDockerConfig(), workspace_access="rw", workspace_dir="/srv/ws", agent_workspace_dir="/srv/ws", **kwargs
        )

    assert config_hash(user="995:993") == config_hash()
    assert config_hash(user=None) != config_hash()


# ---- the umask of what runs in the container ----

def test_commands_in_the_container_set_their_own_umask():
    """`docker exec` gives a process the daemon's umask, and a daemon's can be 0: files made in the
    sandbox came out 0666 in the mounted workspace (Docker 29.9.3 static, 2026-11-25)."""
    from flocks.sandbox.docker import SANDBOX_UMASK_ARGV, build_docker_exec_args
    from flocks.workflow.requirements import SandboxRequirementsInstaller

    args = build_docker_exec_args("flocks-sbx-x", "echo hi > f.txt", workdir="/workspace")
    assert args[-3:-1] == ["sh", "-lc"]
    assert args[-1] == "umask 0022; echo hi > f.txt"

    # Before the PATH the caller asked for, which is part of the same shell line.
    with_path = build_docker_exec_args("flocks-sbx-x", "tool", env={"PATH": "/custom/bin"})
    assert with_path[-1].startswith('umask 0022; export PATH="${FLOCKS_PREPEND_PATH}:$PATH"; ')
    assert with_path[-1].endswith("tool")

    # Commands that go without a shell (python -c ..., pip install ...) get it too.
    base = SandboxRequirementsInstaller()._docker_base_cmd({"container_name": "flocks-sbx-x"})
    assert base[-len(SANDBOX_UMASK_ARGV) - 1:] == ["flocks-sbx-x", "sh", "-c", 'umask 0022; exec "$@"', "sh"]
    assert base[1:5] == ["exec", "-i", "-w", "/workspace"]


def test_the_workflow_runtime_and_the_setup_command_set_the_umask_too():
    from pathlib import Path

    import flocks.sandbox.docker as sandbox_docker
    import flocks.workflow.repl_runtime as repl_runtime

    source = Path(repl_runtime.__file__).read_text(encoding="utf-8")
    assert 'cmd.extend([container_name, "sh", "-lc", SANDBOX_UMASK_PREFIX + python_cmd])' in source
    source = Path(sandbox_docker.__file__).read_text(encoding="utf-8")
    assert '"sh", "-lc", SANDBOX_UMASK_PREFIX + cfg.setup_command]' in source
