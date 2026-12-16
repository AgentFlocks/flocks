"""
Scene data: where a scene keeps its records, on whichever database the installation uses.

Scene code never opens a database.  It calls the scene data service, which
keeps records (JSON objects) in collections, per scene::

    from flocks.scene_data import SceneData

    db = SceneData("phishing-drill")
    db.insert("records", {"user": "alice", "score": 80, "status": "open"})
    rows = db.find("records", {"status": "open", "score": {"gte": 60}}, order_by="-score", limit=20)
    db.update("records", rows[0]["id"], set={"status": "done"})

The same calls, scene first, are ``ctx.services.scene_data`` in a page's API
handlers and ``scene_data`` in a workflow's python nodes.  A script started by
the server (a skill's script) reaches it over the server's local endpoint;
other languages call that endpoint directly (``client.py``).  On SQLite the
records live in ``<data dir>/scene_data.db``; on PostgreSQL the enterprise
edition keeps them in one table of the main database.  The calls behave the
same on both (``protocol.py``).

Scenes' records are kept apart by scene id; that is not a security boundary.
"""

from __future__ import annotations

from .client import SceneData, SceneDataClient, scene_data
from .protocol import (
    Conflict,
    Forbidden,
    InternalError,
    InvalidArgument,
    SceneDataError,
    TooLarge,
    Unauthenticated,
    Unavailable,
)

__all__ = [
    "Conflict",
    "Forbidden",
    "InternalError",
    "InvalidArgument",
    "SceneData",
    "SceneDataClient",
    "SceneDataError",
    "TooLarge",
    "Unauthenticated",
    "Unavailable",
    "scene_data",
]
