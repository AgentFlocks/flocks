"""
Which store keeps scene data here: SQLite's own file, or what the database backend provides.
"""

from __future__ import annotations

from typing import Any

from .protocol import Store, Unavailable


class _NoStore:
    """A backend that keeps no scene data."""

    def __init__(self, backend: str) -> None:
        self.backend = backend

    def call(self, method: str, request: dict) -> dict:
        raise Unavailable(f"the {self.backend!r} database backend keeps no scene data")


def _backend_choice() -> Any:
    from flocks import db_backend

    state = db_backend.installed()
    return state.choice if state is not None else db_backend.backend_choice()


def on_sqlite() -> bool:
    """Whether this installation keeps its data (and scene data with it) in SQLite."""
    return bool(_backend_choice().is_sqlite)


def default_store() -> Store:
    """The store this installation keeps scene data in."""
    if on_sqlite():
        from flocks.db_backend import data_dir

        from .sqlite_store import SQLiteStore

        return SQLiteStore(data_dir() / "scene_data.db")
    from flocks import coordination

    provider = getattr(coordination, "scene_data_store", None)
    if provider is None:
        return _NoStore(str(_backend_choice().backend))
    return provider()


__all__ = ["default_store", "on_sqlite"]
