"""
The scene data service on SQLite: one table in ``<data dir>/scene_data.db``.

Each call runs in one transaction; writes take the file's write lock first
(``BEGIN IMMEDIATE``), so a read-modify-write (``update``, ``inc``) is whole.
Filters and sort keys read the records' JSON with ``json_type`` and
``json_extract``; their meaning is the protocol's (``protocol.py``), which the
PostgreSQL backend implements the same way.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional

from .protocol import (
    BATCH_ANSWER_TOO_LARGE,
    INT_MAX,
    INT_MIN,
    MAX_GROUPS,
    MAX_RECORD_BYTES,
    MAX_RESPONSE_BYTES,
    READ_METHODS,
    Conflict,
    InternalError,
    InvalidArgument,
    TooLarge,
    Unavailable,
    ascii_lower,
    encode,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS scene_records (
    scene TEXT NOT NULL,
    collection TEXT NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (scene, collection, id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS scene_records_created ON scene_records (scene, collection, created_at, id);
"""
_CHUNK = 500
_NUMBER = "('integer','real')"


def _path(segments: list[str]) -> str:
    # Segments hold no quote or backslash (protocol.parse_path): quoting each
    # one names an object member, never an array index.
    return "$" + "".join(f'."{segment}"' for segment in segments)


def _sql_lower(value: Any) -> Any:
    return ascii_lower(value) if isinstance(value, str) else value


class _Query:
    """SQL text and its parameters, built together."""

    def __init__(self) -> None:
        self.params: list[Any] = []

    def type(self, path: str) -> str:
        self.params.append(path)
        return "json_type(data, ?)"

    def value(self, path: str) -> str:
        self.params.append(path)
        return "json_extract(data, ?)"

    def bind(self, value: Any) -> str:
        self.params.append(value)
        return "?"

    # A condition is 1 or 0, never NULL, so NOT / AND / OR keep two values.
    def where(self, node: dict) -> str:
        if "and" in node:
            return "(" + " AND ".join(self.where(item) for item in node["and"]) + ")"
        if "or" in node:
            return "(" + " OR ".join(self.where(item) for item in node["or"]) + ")"
        return f"COALESCE({self._condition(node)}, 0)"

    def _eq(self, path: str, value: Any) -> str:
        if value is None:
            return f"({self.type(path)} IS NULL OR {self.type(path)} = 'null')"
        if value is True or value is False:
            return f"{self.type(path)} = '{'true' if value else 'false'}'"
        if isinstance(value, str):
            return f"({self.type(path)} = 'text' AND {self.value(path)} = {self.bind(value)})"
        return f"({self.type(path)} IN {_NUMBER} AND {self.value(path)} = {self.bind(value)})"

    def _in(self, path: str, values: list[Any]) -> str:
        branches = []
        if any(value is None for value in values):
            branches.append(self._eq(path, None))
        for flag in (True, False):
            if any(value is flag for value in values):
                branches.append(self._eq(path, flag))
        texts = [value for value in values if isinstance(value, str)]
        numbers = [value for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)]
        if texts:
            # Parameters go in the order their marks appear in the text.
            head = f"({self.type(path)} = 'text' AND {self.value(path)} IN ("
            branches.append(head + ",".join(self.bind(value) for value in texts) + "))")
        if numbers:
            branches.append(
                f"({self.type(path)} IN {_NUMBER} AND {self.value(path)} IN "
                f"({','.join(self.bind(value) for value in numbers)}))"
            )
        return "(" + " OR ".join(branches) + ")" if branches else "0"

    def _condition(self, node: dict) -> str:
        path, op, value = _path(node["path"]), node["op"], node["value"]
        if op == "eq":
            return self._eq(path, value)
        if op == "ne":
            return f"NOT COALESCE({self._eq(path, value)}, 0)"
        if op in ("gt", "gte", "lt", "lte"):
            sign = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            kind = "= 'text'" if isinstance(value, str) else f"IN {_NUMBER}"
            return f"({self.type(path)} {kind} AND {self.value(path)} {sign} {self.bind(value)})"
        if op == "in":
            return self._in(path, value)
        if op == "nin":
            return f"NOT COALESCE({self._in(path, value)}, 0)"
        if op == "contains":
            return f"({self.type(path)} = 'text' AND instr({self.value(path)}, {self.bind(value)}) > 0)"
        if op == "icontains":
            return (f"({self.type(path)} = 'text' AND "
                    f"instr(scene_data_lower({self.value(path)}), {self.bind(ascii_lower(value))}) > 0)")
        if op == "starts_with":
            return (f"({self.type(path)} = 'text' AND "
                    f"substr({self.value(path)}, 1, {self.bind(len(value))}) = {self.bind(value)})")
        if op == "has":
            # Parameters go in the order their marks appear in the text.
            array = self.type(path)
            self.params.append(path)
            if value is None or value is True or value is False:
                element = f"e.type = '{'null' if value is None else 'true' if value else 'false'}'"
            elif isinstance(value, str):
                element = f"e.type = 'text' AND e.atom = {self.bind(value)}"
            else:
                element = f"e.type IN {_NUMBER} AND e.atom = {self.bind(value)}"
            return (f"({array} = 'array' AND EXISTS "
                    f"(SELECT 1 FROM json_each(scene_records.data, ?) AS e WHERE {element}))")
        if op == "exists":
            return f"{self.type(path)} IS {'NOT NULL' if value else 'NULL'}"
        raise InvalidArgument(f"unknown operator {op!r}")

    def sort_key(self, path_segments: list[str], desc: bool) -> str:
        direction = "DESC" if desc else "ASC"
        if path_segments == ["_created_at"]:
            return f"created_at {direction}"
        if path_segments == ["_updated_at"]:
            return f"updated_at {direction}"
        if path_segments == ["id"]:
            return f"id {direction}"
        path = _path(path_segments)
        # Numbers, then strings, then booleans, then objects and lists;
        # missing and null last in either direction.
        rank = (f"CASE {self.type(path)} WHEN 'integer' THEN 0 WHEN 'real' THEN 0 WHEN 'text' THEN 1 "
                "WHEN 'true' THEN 2 WHEN 'false' THEN 2 WHEN 'object' THEN 3 WHEN 'array' THEN 3 ELSE 4 END")
        number = f"CASE WHEN {self.type(path)} IN {_NUMBER} THEN {self.value(path)} END {direction}"
        text = f"CASE WHEN {self.type(path)} = 'text' THEN {self.value(path)} END {direction}"
        flag = f"CASE {self.type(path)} WHEN 'false' THEN 0 WHEN 'true' THEN 1 END {direction}"
        return f"{rank}, {number}, {text}, {flag}"


def _filtered(query: _Query, request: dict, columns: str) -> str:
    query.params.extend([request["scene"], request["collection"]])
    sql = f"SELECT {columns} FROM scene_records WHERE scene = ? AND collection = ?"
    if request.get("where"):
        sql += " AND " + query.where(request["where"])
    return sql


def _apply(data: dict, request: dict) -> dict:
    """*data* with *request*'s set / unset / inc applied and ``_updated_at`` moved on."""
    out = dict(data)
    out.update(request["set"])
    for name in request["unset"]:
        out.pop(name, None)
    for name, amount in request["inc"].items():
        current = out.get(name)
        if current is None:
            current = 0
        elif type(current) is not int:
            raise InvalidArgument(f"inc: {name!r} holds {_kind(current)}, not an integer")
        total = current + amount
        if not INT_MIN <= total <= INT_MAX:
            raise InvalidArgument(f"inc: {name!r} would leave the 64-bit integer range")
        out[name] = total
    out["_updated_at"] = request["now"]
    return out


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, float):
        return "a fractional number"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list):
        return "a list"
    return "an object"


def _encoded(data: dict) -> str:
    text = encode(data)
    size = len(text.encode("utf-8"))
    if size > MAX_RECORD_BYTES:
        raise TooLarge(f"record {data.get('id')!r} would be {size} bytes, over the {MAX_RECORD_BYTES} byte limit")
    return text


def _project(record: dict, fields: Optional[list[str]]) -> dict:
    return record if fields is None else {name: record[name] for name in fields if name in record}


def _group_value(kind: str, value: Any) -> Any:
    if kind == "number":
        return value
    if kind == "text":
        return value
    if kind == "json":
        return json.loads(value)
    return {"true": True, "false": False}.get(kind)


class SQLiteStore:
    """Scene data kept in a SQLite file; safe to share between threads of one process."""

    def __init__(self, path: Path, *, timeout: float = 30.0) -> None:
        self.path = Path(path)
        self._timeout = timeout
        self._lock = threading.RLock()
        self._con: Optional[sqlite3.Connection] = None
        self._pid: Optional[int] = None

    def _connection(self) -> sqlite3.Connection:
        if self._con is not None and self._pid == os.getpid():
            return self._con
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=self._timeout, isolation_level=None, check_same_thread=False)
        try:
            con.create_function("scene_data_lower", 1, _sql_lower, deterministic=True)
            try:
                con.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            con.executescript(SCHEMA)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except BaseException:
            con.close()
            raise
        self._con, self._pid = con, os.getpid()
        return con

    def close(self) -> None:
        with self._lock:
            if self._con is not None and self._pid == os.getpid():
                self._con.close()
            self._con = self._pid = None

    def call(self, method: str, request: dict) -> dict:
        operation = getattr(self, f"_op_{method}", None)
        if operation is None:
            raise InvalidArgument(f"unknown method {method!r}")
        with self._lock:
            try:
                con = self._connection()
                write = method not in READ_METHODS
                con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    result = operation(con, request)
                    con.execute("COMMIT")
                    return result
                except BaseException:
                    if con.in_transaction:
                        con.execute("ROLLBACK")
                    raise
            except sqlite3.IntegrityError as exc:
                raise Conflict(f"a record with that id already exists ({exc})") from None
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if "locked" in message or "busy" in message:
                    raise Unavailable(f"the scene data file is busy: {exc}") from None
                raise InternalError(f"scene data: {exc}") from None
            except sqlite3.Error as exc:
                raise InternalError(f"scene data: {exc}") from None

    # -- operations (each inside the transaction ``call`` opened) --------

    def _op_insert(self, con: sqlite3.Connection, request: dict) -> dict:
        ids = [entry["id"] for entry in request["records"]]
        present: set[str] = set()
        for start in range(0, len(ids), _CHUNK):
            chunk = ids[start:start + _CHUNK]
            rows = con.execute(
                f"SELECT id FROM scene_records WHERE scene = ? AND collection = ? AND id IN ({','.join('?' * len(chunk))})",
                [request["scene"], request["collection"], *chunk],
            ).fetchall()
            present.update(row[0] for row in rows)
        for record_id in ids:
            if record_id in present:
                raise Conflict(f"id {record_id!r} already exists in {request['collection']!r}")
        now = request["now"]
        con.executemany(
            "INSERT INTO scene_records (scene, collection, id, data, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            [(request["scene"], request["collection"], entry["id"], encode(entry["data"]), now, now)
             for entry in request["records"]],
        )
        return {"inserted": len(ids)}

    def _op_get(self, con: sqlite3.Connection, request: dict) -> dict:
        row = con.execute(
            "SELECT data FROM scene_records WHERE scene = ? AND collection = ? AND id = ?",
            (request["scene"], request["collection"], request["id"]),
        ).fetchone()
        return {"record": json.loads(row[0]) if row else None}

    def _op_find(self, con: sqlite3.Connection, request: dict) -> dict:
        query = _Query()
        sql = _filtered(query, request, "data")
        keys = [query.sort_key(item["path"], item["desc"]) for item in request["order"]] or ["created_at ASC"]
        if not request["order"] or request["order"][-1]["path"] != ["id"]:
            keys.append("id ASC")
        sql += " ORDER BY " + ", ".join(keys) + " LIMIT ? OFFSET ?"
        query.params.extend([request["limit"], request["offset"]])
        rows = con.execute(sql, query.params).fetchall()
        return {"items": [_project(json.loads(row[0]), request["fields"]) for row in rows]}

    def _op_count(self, con: sqlite3.Connection, request: dict) -> dict:
        if request["group_by"] is None:
            query = _Query()
            sql = _filtered(query, request, "count(*)")
            return {"count": con.execute(sql, query.params).fetchone()[0]}
        path = _path(request["group_by"])
        query = _Query()
        kind = (f"CASE {query.type(path)} WHEN 'integer' THEN 'number' WHEN 'real' THEN 'number' "
                "WHEN 'text' THEN 'text' WHEN 'true' THEN 'true' WHEN 'false' THEN 'false' "
                "WHEN 'object' THEN 'json' WHEN 'array' THEN 'json' ELSE 'null' END")
        value = f"CASE WHEN {query.type(path)} IN ('integer','real','text','object','array') THEN {query.value(path)} END"
        sql = _filtered(query, request, f"{kind} AS kind, {value} AS value, count(*) AS n")
        sql += (" GROUP BY kind, value ORDER BY n DESC, "
                "CASE kind WHEN 'number' THEN 0 WHEN 'text' THEN 1 WHEN 'false' THEN 2 WHEN 'true' THEN 3 "
                "WHEN 'json' THEN 4 ELSE 5 END, value LIMIT ?")
        query.params.append(MAX_GROUPS + 1)
        rows = con.execute(sql, query.params).fetchall()
        groups = [{"value": _group_value(kind_, value_), "count": n} for kind_, value_, n in rows[:MAX_GROUPS]]
        return {"groups": groups, "truncated": len(rows) > MAX_GROUPS}

    def _op_update(self, con: sqlite3.Connection, request: dict) -> dict:
        query = _Query()
        sql = _filtered(query, request, "data") + " AND id = ?"
        query.params.append(request["id"])
        row = con.execute(sql, query.params).fetchone()
        if row is None:
            return {"record": None}
        data = _apply(json.loads(row[0]), request)
        con.execute(
            "UPDATE scene_records SET data = ?, updated_at = ? WHERE scene = ? AND collection = ? AND id = ?",
            (_encoded(data), request["now"], request["scene"], request["collection"], request["id"]),
        )
        return {"record": data}

    def _op_update_many(self, con: sqlite3.Connection, request: dict) -> dict:
        updated, last = 0, ""
        while True:
            query = _Query()
            sql = _filtered(query, request, "id, data") + " AND id > ? ORDER BY id LIMIT ?"
            query.params.extend([last, _CHUNK])
            rows = con.execute(sql, query.params).fetchall()
            if not rows:
                return {"updated": updated}
            con.executemany(
                "UPDATE scene_records SET data = ?, updated_at = ? WHERE scene = ? AND collection = ? AND id = ?",
                [(_encoded(_apply(json.loads(data), request)), request["now"], request["scene"],
                  request["collection"], record_id) for record_id, data in rows],
            )
            updated += len(rows)
            last = rows[-1][0]

    def _op_upsert(self, con: sqlite3.Connection, request: dict) -> dict:
        entry = request["record"]
        key = (request["scene"], request["collection"], entry["id"])
        row = con.execute(
            "SELECT data, created_at FROM scene_records WHERE scene = ? AND collection = ? AND id = ?", key
        ).fetchone()
        data = dict(entry["data"])
        if row is None:
            con.execute(
                "INSERT INTO scene_records (scene, collection, id, data, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (*key, encode(data), request["now"], request["now"]),
            )
            return {"record": data, "created": True}
        data["_created_at"] = row[1]
        con.execute(
            "UPDATE scene_records SET data = ?, updated_at = ? WHERE scene = ? AND collection = ? AND id = ?",
            (_encoded(data), request["now"], *key),
        )
        return {"record": data, "created": False}

    def _op_delete(self, con: sqlite3.Connection, request: dict) -> dict:
        cursor = con.execute(
            "DELETE FROM scene_records WHERE scene = ? AND collection = ? AND id = ?",
            (request["scene"], request["collection"], request["id"]),
        )
        return {"deleted": cursor.rowcount > 0}

    def _op_delete_many(self, con: sqlite3.Connection, request: dict) -> dict:
        query = _Query()
        query.params.extend([request["scene"], request["collection"]])
        sql = "DELETE FROM scene_records WHERE scene = ? AND collection = ?"
        if request["where"]:
            sql += " AND " + query.where(request["where"])
        return {"deleted": con.execute(sql, query.params).rowcount}

    def _op_collections(self, con: sqlite3.Connection, request: dict) -> dict:
        rows = con.execute(
            "SELECT collection, count(*) FROM scene_records WHERE scene = ? GROUP BY collection ORDER BY collection",
            (request["scene"],),
        ).fetchall()
        return {"collections": [{"name": name, "count": count} for name, count in rows]}

    def _op_batch(self, con: sqlite3.Connection, request: dict) -> dict:
        results = []
        for index, op in enumerate(request["ops"]):
            try:
                results.append(getattr(self, f"_op_{op['method']}")(con, op["request"]))
            except (InvalidArgument, Conflict, TooLarge) as exc:
                raise type(exc)(f"batch: ops[{index}]: {exc.message}") from None
        answer = {"results": results}
        if len(encode(answer).encode("utf-8")) > request.get("answer_limit", MAX_RESPONSE_BYTES):
            raise TooLarge(BATCH_ANSWER_TOO_LARGE)  # raised inside the transaction: nothing is committed
        return answer

    def _op_drop_scene(self, con: sqlite3.Connection, request: dict) -> dict:
        return {"deleted": con.execute("DELETE FROM scene_records WHERE scene = ?", (request["scene"],)).rowcount}


__all__ = ["SCHEMA", "SQLiteStore"]
