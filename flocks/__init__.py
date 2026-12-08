"""
Flocks - Flocks Python Implementation

AI-Native SecOps Platform
"""

import os as _os
import sys as _sys


def _no_bytecode_under_sudo_in_another_accounts_tree() -> None:
    """``sudo`` running another account's install as root writes no ``__pycache__`` into its tree.

    That account cannot remove root's cache directories: its next ``uv sync`` (``flocks update``)
    that replaces such a package stops at "Permission denied" with the package half removed
    (measured on Debian 12, 2026-12-04, after ``sudo ~/.local/bin/flocks restart --help``).
    """
    if not hasattr(_os, "geteuid") or _os.geteuid() != 0:
        return
    if _os.environ.get("SUDO_USER", "root") in ("", "root"):
        return
    try:
        if _os.stat(__file__).st_uid != 0:
            _sys.dont_write_bytecode = True
    except OSError:
        pass


# First, before any import below can write a cache file.
_no_bytecode_under_sudo_in_another_accounts_tree()

# The process's .env first (flocks/startup_env.py): what it sets decides, among
# other things, the database backend.  A backend other than SQLite can replace
# runtime modules, which has to be in place before the first of them is
# imported (flocks/db_backend.py).
from flocks import startup_env as _startup_env
from flocks import ca_certs as _ca_certs
from flocks import db_backend as _db_backend

_startup_env.load()
# `flocks doctor` runs here and ends the process, before anything below can
# fail: it has to work on an environment an upgrade left half done
# (flocks/doctor/bootstrap.py).  Every other process returns at once.
try:
    from flocks.doctor import bootstrap as _doctor_bootstrap

    _doctor_bootstrap.run_if_invoked()
except Exception:  # never a reason for flocks not to import
    pass
# Root certificates where OpenSSL's defaults find none (RHEL 8 and its kin,
# flocks/ca_certs.py); after the .env, which may name its own.
_ca_certs.ensure()
_db_backend.install()

from importlib.metadata import version, PackageNotFoundError

try:
    _from_metadata = version("flocks")
except PackageNotFoundError:
    _from_metadata = None
# Partial/corrupt installs can yield missing Version metadata (None); treat as unknown.
if not _from_metadata:
    # Not installed as a package (e.g. running directly from source tree),
    # or metadata is incomplete — read pyproject.toml in the project root.
    try:
        import tomllib
        from pathlib import Path

        _pyproject = Path(__file__).parent.parent / "pyproject.toml"
        with open(_pyproject, "rb") as _f:
            __version__ = tomllib.load(_f).get("project", {}).get("version") or "unknown"
    except Exception:
        __version__ = "unknown"
else:
    __version__ = _from_metadata

# Strip a leading "v" so callers always get a bare version string.
__version__ = str(__version__).lstrip("v")

__author__ = "Flocks Team"

from flocks.utils.log import Log
from flocks.config.config import Config

__all__ = ["Log", "Config", "__version__"]
