"""Copying an existing SQLite file into the scene data service."""

from __future__ import annotations

import json
import sqlite3

import pytest

from flocks.scene_data import client as client_module
from flocks.scene_data.__main__ import main
from flocks.scene_data.client import LocalTransport, SceneDataClient
from flocks.scene_data.importer import ImportFailed, ImportRefused, import_sqlite
from flocks.scene_data.protocol import Unavailable
from flocks.scene_data.sqlite_store import SQLiteStore


@pytest.fixture
def store(tmp_path):
    return SQLiteStore(tmp_path / "data" / "scene_data.db")


@pytest.fixture
def service(store):
    return SceneDataClient(LocalTransport(store))


def _file(tmp_path, script: str, name: str = "old.db"):
    path = tmp_path / name
    con = sqlite3.connect(path)
    con.executescript(script)
    con.commit()
    con.close()
    return path


OLD = """
CREATE TABLE records(id INTEGER PRIMARY KEY, user TEXT, score REAL, done INTEGER, note TEXT);
INSERT INTO records VALUES (7, 'alice', 80.5, 0, NULL), (3, 'bob', 60, 1, '多语言 ok');
CREATE TABLE Logs(at TEXT, "event.kind" TEXT);
INSERT INTO Logs VALUES ('2026-12-01', 'login'), ('2026-12-02', 'logout');
CREATE INDEX records_user ON records(user);
CREATE VIEW open_records AS SELECT * FROM records WHERE done = 0;
CREATE TRIGGER stamp AFTER INSERT ON records BEGIN SELECT 1; END;
"""


def test_tables_become_collections_and_rows_records(tmp_path, service):
    result = import_sqlite("drill", _file(tmp_path, OLD), client=service)
    assert result.collections == {"records": 2, "logs": 2}
    rows = service.find("drill", "records")
    # A column named id is the record's id, as text; rows arrive in the file's order.
    assert [(r["id"], r["user"], r["score"], r["done"], r["note"]) for r in rows] == [
        ("3", "bob", 60.0, 1, "多语言 ok"),
        ("7", "alice", 80.5, 0, None),
    ]
    assert service.get("drill", "records", "7")["user"] == "alice"
    logs = service.find("drill", "logs")
    assert [(r["at"], r["event.kind"]) for r in logs] == [("2026-12-01", "login"), ("2026-12-02", "logout")]
    assert all(len(r["id"]) == 26 for r in logs)  # no id column: the service gives each one
    assert any("Logs: imported as collection logs" in note for note in result.notes)
    assert any("event.kind" in note and "cannot name it" in note for note in result.notes)
    assert any(note.startswith("view open_records") for note in result.notes)
    assert any(note.startswith("trigger stamp") for note in result.notes)


def test_nothing_is_written_when_a_value_cannot_be_kept(tmp_path, service):
    path = _file(tmp_path, "CREATE TABLE a(x); INSERT INTO a VALUES (1); CREATE TABLE b(x); INSERT INTO b VALUES (x'00ff');")
    with pytest.raises(ImportRefused, match="binary data"):
        import_sqlite("drill", path, client=service)
    assert service.collections("drill") == []


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("CREATE TABLE a(_secret TEXT); INSERT INTO a VALUES ('x');", "starting with '_'"),
        ("CREATE TABLE a(id TEXT); INSERT INTO a VALUES (NULL);", "id is empty"),
        ("CREATE TABLE a(id TEXT); INSERT INTO a VALUES ('k'), ('k');", "appears twice"),
        ("CREATE TABLE a(x REAL); INSERT INTO a VALUES (1e999);", "not a JSON number"),
        ("CREATE TABLE a(x TEXT); INSERT INTO a VALUES ('a' || char(0) || 'b');", "NUL"),
        ('CREATE TABLE "a b"(x); INSERT INTO "a b" VALUES (1);', "cannot name a collection"),
    ],
)
def test_refusals_say_why(tmp_path, service, script, message):
    with pytest.raises(ImportRefused, match=message):
        import_sqlite("drill", _file(tmp_path, script), client=service)
    assert service.collections("drill") == []


def test_a_collection_that_already_has_records_is_not_added_to(tmp_path, service):
    service.insert("drill", "records", {"user": "earlier"})
    with pytest.raises(ImportRefused, match="already has records in records"):
        import_sqlite("drill", _file(tmp_path, OLD), client=service)
    assert service.count("drill", "records") == 1
    assert [c["name"] for c in service.collections("drill")] == ["records"]
    # Another scene's collection of that name is its own.
    assert import_sqlite("other", _file(tmp_path, OLD, "again.db"), client=service).collections["records"] == 2


def test_only_the_tables_asked_for(tmp_path, service):
    path = _file(tmp_path, OLD)
    result = import_sqlite("drill", path, tables=["Logs"], client=service)
    assert result.collections == {"logs": 2}
    assert not any(note.startswith(("view", "trigger")) for note in result.notes)
    with pytest.raises(ImportRefused, match="no such table"):
        import_sqlite("drill", path, tables=["missing"], client=service)


def test_large_tables_go_in_several_calls_and_a_failure_says_what_stays(tmp_path, store):
    path = tmp_path / "big.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE events(n INTEGER)")
    con.executemany("INSERT INTO events VALUES (?)", [(i,) for i in range(2500)])
    con.commit()
    con.close()
    calls = []

    class Flaky(LocalTransport):
        def call(self, method, params):
            if method == "insert":
                calls.append(len(params["records"]))
                if len(calls) == 3:
                    raise Unavailable("the database went away")
            return super().call(method, params)

    with pytest.raises(ImportFailed) as caught:
        import_sqlite("drill", path, client=SceneDataClient(Flaky(store)))
    assert calls == [1000, 1000, 500]
    assert caught.value.result.collections == {"events": 2000}
    message = str(caught.value)
    assert "unavailable: the database went away" in message and "delete_many" in message
    service = SceneDataClient(LocalTransport(store))
    assert service.count("drill", "events") == 2000
    first = service.find("drill", "events", limit=3)
    assert [r["n"] for r in first] == [0, 1, 2]


def test_the_command_line(tmp_path, store, capsys, monkeypatch):
    monkeypatch.setattr(client_module, "_local_store", store)
    path = _file(tmp_path, OLD)
    assert main(["import", "drill", str(path)]) == 0
    out = capsys.readouterr().out
    assert "records -> records: 2 records" in out and "imported 2 table(s), 4 record(s)" in out
    assert main(["import", "drill", str(path)]) == 1
    assert "import refused" in capsys.readouterr().err
    params = json.dumps({"scene": "drill", "collection": "records", "where": {"score": {"gte": 70}}})
    assert main(["call", "find", params]) == 0
    found = json.loads(capsys.readouterr().out)
    assert [r["user"] for r in found] == ["alice"]
    assert main(["call", "find", '{"scene": "drill"}']) == 1
    assert capsys.readouterr().err.startswith("invalid_argument: find: 'collection' is required")
    assert main(["call", "find", "{not json"]) == 2
