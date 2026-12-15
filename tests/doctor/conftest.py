"""Fixtures for ``flocks doctor``: a home, runtime root, temp directory and
source tree of their own, so no test reads or changes the developer's."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from flocks.doctor.model import Context, ServiceState

_CLEARED = (
    "FLOCKS_CONFIG_DIR",
    "FLOCKS_DATA_DIR",
    "FLOCKS_LOG_DIR",
    "XDG_STATE_HOME",
    "FLOCKS_DEPLOY_MODE",
    "FLOCKS_OFFLINE_INSTALL",
    "FLOCKS_REPO_ROOT",
    "FLOCKS_WEBUI_DIST_DIR",
    "FLOCKS_CONTROL_PORT",
    "FLOCKS_UV_DEFAULT_INDEX",
    "FLOCKS_DOCTOR_WINDOWS_HANDOFF",
)


@pytest.fixture(autouse=True)
def _no_managed_install_of_this_machine(monkeypatch):
    """The doctor hands over to one, through sudo: the developer's own must not be found."""
    from flocks.doctor import environment

    load = environment._deploy_module

    def isolated():
        module = load()
        module.MACHINE_DECLARATION = Path(os.devnull) / "managed-install.json"
        module._registry_declaration = lambda: None
        return module

    monkeypatch.setattr(environment, "_deploy_module", isolated)


@pytest.fixture
def layout(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in _CLEARED:
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "root"
    monkeypatch.setenv("FLOCKS_ROOT", str(root))
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    install = tmp_path / "install"
    (install / "flocks" / "cli").mkdir(parents=True)
    (install / "flocks" / "server").mkdir(parents=True)
    (install / "pyproject.toml").write_text('[project]\nname = "flocks"\nversion = "2026.11.18"\n', encoding="utf-8")
    (install / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (install / "flocks" / "cli" / "main.py").write_text("", encoding="utf-8")
    (install / "flocks" / "server" / "app.py").write_text("", encoding="utf-8")
    return SimpleNamespace(home=home, root=root, temp=temp, install=install, tmp_path=tmp_path)


def make_context(layout: SimpleNamespace, **overrides) -> Context:
    root = layout.root
    values = dict(
        install_root=layout.install,
        flocks_root=root,
        config_dir=root / "config",
        data_dir=root / "data",
        log_dir=root / "logs",
        run_dir=root / "run",
        deploy_mode="source",
        python=Path(sys.executable),
        service=ServiceState(running=False, summary="没有运行"),
    )
    values.update(overrides)
    return Context(**values)


@pytest.fixture
def make_ctx(layout: SimpleNamespace):
    """A :class:`Context` over the test layout; keyword arguments replace its fields."""
    return lambda **overrides: make_context(layout, **overrides)
