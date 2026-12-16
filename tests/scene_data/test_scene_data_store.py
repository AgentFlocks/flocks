"""The SQLite store answers every conformance case (flocks.scene_data.conformance)."""

from __future__ import annotations

import pytest

from flocks.scene_data.client import LocalTransport, SceneData, SceneDataClient
from flocks.scene_data.conformance import CASES
from flocks.scene_data.sqlite_store import SQLiteStore


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    store = SQLiteStore(tmp_path_factory.mktemp("scene-data") / "scene_data.db")
    yield SceneDataClient(LocalTransport(store))
    store.close()


@pytest.mark.parametrize("case", CASES, ids=[case.__name__ for case in CASES])
def test_conformance(service, case):
    case(SceneData("t-" + case.__name__.replace("_", "-"), client=service))


def test_an_answer_past_the_limit_is_refused_on_any_store(service, monkeypatch):
    from flocks.scene_data import protocol
    from flocks.scene_data.protocol import TooLarge

    db = SceneData("t-answer-limit", client=service)
    db.insert("r", [{"text": "x" * 1000} for _ in range(10)])
    monkeypatch.setattr(protocol, "MAX_RESPONSE_BYTES", 5000)
    with pytest.raises(TooLarge, match="fewer records"):
        db.find("r")
    assert len(db.find("r", fields=["id"])) == 10
    with pytest.raises(TooLarge):
        db.batch([{"method": "find", "collection": "r"}])
