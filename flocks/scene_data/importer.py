"""
Copy a scene's existing SQLite file into the scene data service.

``python -m flocks.scene_data import <scene> <file.db> [--table T ...]`` reads
the file read-only and makes each table a collection of the same name: one
record per row, the row's columns as its fields.  A column named ``id``
becomes the record's id (integers as text: 7 -> "7"); without one the service
gives each record a new id.  Records arrive in the order of the rows, so the
service's default order (oldest first) is the file's.  The file is left as it
was.

Nothing is written when a collection to fill already has records, or when a
value cannot be stored (binary data, NaN or infinity, the NUL character, a
column named with a leading '_').  Each call of the service is all or nothing;
the whole import is not: when a call fails midway, what the calls before it
wrote stays, and the error says how much and how to clear it.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote

from .protocol import (
    MAX_RECORDS,
    SceneDataError,
    _record,
    check_collection,
    check_scene,
    now_ms,
    parse_path,
)

#: Bytes of records one call sends (the service takes up to 16 MiB).
BATCH_BYTES = 8 << 20


class ImportRefused(RuntimeError):
    """Nothing was imported: the file cannot be read, or something in it cannot be stored."""


class ImportFailed(RuntimeError):
    """A call failed midway; ``result`` says what the calls before it wrote."""

    def __init__(self, message: str, result: "ImportResult") -> None:
        super().__init__(message)
        self.result = result


@dataclass
class ImportResult:
    collections: dict[str, int] = field(default_factory=dict)  # collection -> records written
    notes: list[str] = field(default_factory=list)  # what was left out or needs care, with why


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _open_source(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise ImportRefused(f"{path} is not a file")
    uri = "file:" + quote(str(path.resolve())) + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
        con.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as exc:
        raise ImportRefused(f"{path} cannot be read as a SQLite database: {exc}") from exc
    return con


def _source_tables(source: sqlite3.Connection, notes: list[str]) -> list[str]:
    shadow: set[str] = set()
    try:
        shadow = {row[1] for row in source.execute("PRAGMA table_list") if row[2] == "shadow"}
    except sqlite3.Error:
        pass  # before SQLite 3.37; a full-text index's own tables then look like tables
    tables = []
    for kind, name, sql in source.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY rowid"
    ):
        if kind == "table" and (sql or "").lstrip().upper().startswith("CREATE VIRTUAL"):
            notes.append(f"virtual table {name}: not imported (a full-text or other module's table)")
        elif kind == "table" and name not in shadow:
            tables.append(name)
        elif kind in ("view", "trigger"):
            notes.append(f"{kind} {name}: not imported; do its work in the scene's code")
    return tables


def _columns(source: sqlite3.Connection, table: str) -> list[str]:
    # hidden 1: a virtual table's hidden column; 2 and 3 are generated columns, whose values are kept
    return [row[1] for row in source.execute(f"PRAGMA table_xinfo({_quote(table)})") if row[6] != 1]


def _rows(source: sqlite3.Connection, table: str, columns: list[str]) -> Iterator[tuple[int, dict, int]]:
    """Each row of *table* as (row number, record, its size as stored); ImportRefused at the first that cannot be."""
    has_id = "id" in columns
    seen: set[str] = set()
    now = now_ms()
    cursor = source.execute(f"SELECT {', '.join(_quote(c) for c in columns)} FROM {_quote(table)}")
    for number, row in enumerate(cursor, 1):
        where = f"{table}, row {number}"
        record: dict[str, Any] = {}
        for column, value in zip(columns, row):
            if isinstance(value, bytes):
                raise ImportRefused(
                    f"{where}: column {column!r} holds binary data (BLOB), which the scene data service does not "
                    "keep; turn it into text (base64, say) in a copy of the file, or leave the table out with --table"
                )
            if isinstance(value, float) and not math.isfinite(value):
                raise ImportRefused(f"{where}: column {column!r} holds {value}, which is not a JSON number")
            record[column] = value
        if has_id:
            if record["id"] is None:
                raise ImportRefused(f"{where}: id is empty; every record needs one")
            if isinstance(record["id"], (int, float)):
                record["id"] = str(record["id"])
            if record["id"] in seen:
                raise ImportRefused(f"{where}: id {record['id']!r} appears twice in {table}")
            seen.add(record["id"])
        try:
            _entry, size = _record(record, now, where)
        except SceneDataError as exc:
            raise ImportRefused(str(exc.message)) from None
        yield number, record, size


def _plan(source: sqlite3.Connection, tables: list[str], notes: list[str]) -> list[tuple[str, str, list[str]]]:
    plan = []
    for table in tables:  # SQLite's names ignore case: two tables never lower-case to one name
        try:
            collection = check_collection(table.lower())
        except SceneDataError:
            raise ImportRefused(
                f"table {table!r} cannot name a collection (letters, digits, '_' and '-'); "
                "rename it in a copy of the file"
            ) from None
        if collection != table:
            notes.append(f"table {table}: imported as collection {collection}")
        columns = _columns(source, table)
        private = [c for c in columns if c.startswith("_")]
        if private:
            raise ImportRefused(
                f"{table}: columns starting with '_' ({', '.join(private)}) are the service's own; "
                "rename them in a copy of the file"
            )
        for column in columns:
            if column == "id":
                continue
            try:
                addressable = len(parse_path(column, column)) == 1
            except SceneDataError:
                addressable = False
            if not addressable:
                notes.append(
                    f"{table}.{column}: kept, but a where or order_by cannot name it "
                    "(it has '.', a quote, a bracket, '$' or '*')"
                )
        plan.append((table, collection, columns))
    return plan


def import_sqlite(
    scene: str,
    source_path: Path,
    *,
    tables: Optional[list[str]] = None,
    client: Any = None,
    progress: Optional[Callable[[str], None]] = None,
) -> ImportResult:
    """Copy the tables of *source_path* (a SQLite file) into *scene*'s collections of the same names."""
    from .client import scene_data

    scene = check_scene(scene)
    say = progress or (lambda _message: None)
    db = (client if client is not None else scene_data).scene(scene)
    result = ImportResult()
    source = _open_source(Path(source_path))
    try:
        source.execute("BEGIN")  # every table from one snapshot of the file
        left_out: list[str] = []
        names = _source_tables(source, left_out)
        if tables:
            missing = sorted(set(tables) - set(names))
            if missing:
                raise ImportRefused(f"no such table in {source_path}: {', '.join(missing)}")
            names = [name for name in names if name in set(tables)]
        else:
            result.notes.extend(left_out)
        if not names:
            raise ImportRefused(f"{source_path} has no tables to import")
        plan = _plan(source, names, result.notes)
        held = {item["name"]: item["count"] for item in db.collections()}
        taken = [collection for _table, collection, _columns in plan if held.get(collection)]
        if taken:
            raise ImportRefused(
                f"scene {scene} already has records in {', '.join(taken)}; nothing was imported "
                "(import other tables with --table, or clear those collections first)"
            )
        for table, _collection, columns in plan:  # everything is checked before anything is written
            for _row in _rows(source, table, columns):
                pass
        for table, collection, columns in plan:
            result.collections[collection] = 0
            batch: list[dict] = []
            size = 0
            for _number, record, record_size in _rows(source, table, columns):
                if batch and (len(batch) >= MAX_RECORDS or size + record_size > BATCH_BYTES):
                    _send(db, scene, table, collection, batch, result)
                    batch, size = [], 0
                batch.append(record)
                size += record_size
            if batch:
                _send(db, scene, table, collection, batch, result)
            say(f"{table} -> {collection}: {result.collections[collection]} records")
        return result
    finally:
        source.close()


def _send(db: Any, scene: str, table: str, collection: str, batch: list[dict], result: ImportResult) -> None:
    try:
        db.insert(collection, batch)
    except SceneDataError as exc:
        written = ", ".join(f"{name} {count}" for name, count in result.collections.items() if count) or "nothing"
        clear = json.dumps({"scene": scene, "collection": collection, "where": {}})
        raise ImportFailed(
            f"{table} -> {collection}: {exc}. Written before this and kept: {written}. "
            f"To start that collection over, if nothing else has written to it since this import began: "
            f"python -m flocks.scene_data call delete_many '{clear}'",
            result,
        ) from None
    result.collections[collection] += len(batch)


__all__ = ["BATCH_BYTES", "ImportFailed", "ImportRefused", "ImportResult", "import_sqlite"]
