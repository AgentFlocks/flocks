"""Static checks: SQLite files kept by scene code where the main database is not SQLite."""

from __future__ import annotations

import json
from pathlib import Path

from flocks.scene_data import lint, sqltext
from flocks.scene_data.__main__ import main


def test_statements_split_on_semicolons_outside_strings_and_triggers():
    sql = "CREATE TABLE a(x); INSERT INTO a VALUES(';'); CREATE TRIGGER t AFTER INSERT ON a BEGIN SELECT 1; END;"
    assert len(sqltext.split_statements(sql)) == 3


PY = '''
import sqlite3
import sqlite3 as lite
from sqlite3 import connect as open_db
import aiosqlite
from sqlalchemy import create_engine

DB = "data/drill.db"

def keeps():
    a = sqlite3.connect(DB)
    b = lite.connect("x.sqlite")
    c = open_db(path)
    d = aiosqlite.connect("y.db")
    e = create_engine("sqlite:///z.db")

def fine():
    sqlite3.connect(":memory:")
    sqlite3.connect("file:evidence.db?mode=ro", uri=True)
    create_engine("postgresql://h/db")

def sql(con):
    con.execute("SELECT printf('%d', 1)")
    con.execute(f"SELECT * FROM {table} ORDER BY rowid")
    con.executescript("CREATE TABLE t(a TEXT COLLATE NOCASE);" + "SELECT 1")
'''


def test_python_files_opening_sqlite_files_are_errors():
    findings = lint.check_python(PY, "handler.py")
    storage = [f for f in findings if f.code == lint.SQLITE_STORAGE]
    assert [f.line for f in storage] == [11, 12, 13, 14, 15]
    assert all(f.severity == lint.ERROR for f in storage)
    assert "drill.db" in storage[0].message
    assert "from flocks.scene_data import SceneData" in storage[0].message
    # The SQL a connection runs is its own business: only opening a file counts.
    assert findings == storage


def test_a_file_marked_standalone_keeps_its_sqlite_file_with_a_warning():
    marked = "#!/usr/bin/env python3\n# scene-data: standalone\n" + PY
    findings = lint.check_python(marked, "deploy/runtime.py")
    assert {(f.code, f.severity) for f in findings} == {(lint.SQLITE_STANDALONE, lint.WARNING)}
    assert len(findings) == 5  # one per open
    shell = "#!/bin/sh\n# scene-data: standalone\nsqlite3 data.db \"INSERT INTO t VALUES(1)\"\n"
    assert [f.code for f in lint.check_shell(shell, "run.sh")] == [lint.SQLITE_STANDALONE]
    # Only in the first lines, and only as a comment.
    late = "\n" * lint.STANDALONE_MARK_LINES + "# scene-data: standalone\n" + PY
    assert any(f.code == lint.SQLITE_STORAGE for f in lint.check_python(late, "x.py"))
    quoted = 'NOTE = "# scene-data: standalone"\n' + PY
    assert any(f.code == lint.SQLITE_STORAGE for f in lint.check_python(quoted, "x.py"))


SAFE_OPENS = '''
import sqlite3, apsw
from sqlalchemy import create_engine

RO = "file:catalog.db?mode=ro"
MEM = ":memory:"
SHARED = "file::memory:?cache=shared"
LITE_MEM = "sqlite://"
DB_URL = "postgresql://flocks@db/flocks"
CATALOG = "file:catalog.db?mode=ro"

def reads(path):
    sqlite3.connect(RO, uri=True)
    sqlite3.connect(MEM)
    sqlite3.connect(SHARED, uri=True)
    sqlite3.connect("file::memory:?cache=shared", uri=True)
    sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    create_engine(LITE_MEM)
    create_engine("sqlite:///:memory:")
    create_engine("sqlite+pysqlite://")
    create_engine("sqlite:///file:catalog.db?mode=ro&uri=true")
    apsw.Connection(":memory:")
    apsw.Connection("catalog.db", flags=apsw.SQLITE_OPEN_READONLY)
    sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    create_engine(DB_URL)
    create_engine(f"sqlite:///file:{path}?mode=ro&uri=true")
    sqlite3.connect(CATALOG, uri=True)

def switch():
    global CATALOG
    CATALOG = "file:other.db?mode=ro"

def elsewhere():
    DB_URL = "sqlite:///elsewhere.db"  # this function's own name
    return DB_URL
'''

KEEPS = '''
import sqlite3, apsw
from sqlalchemy import create_engine

DB_URL = "sqlite:///notes.db"
DB = ":memory:"
SCRATCH = ":memory:"

def setup():
    global DB
    DB = "notes.db"

def keeps(path):
    create_engine(DB_URL)
    sqlite3.connect(DB)
    sqlite3.connect(path, uri=True)
    apsw.Connection("notes.db")
    sqlite3.connect("notes.db?mode=ro", uri=True)

def maybe_writes(read_only):
    mode = "rw"
    if read_only:
        mode = "ro"
    sqlite3.connect("file:catalog.db?mode=" + mode, uri=True)

def own_url():
    DB_URL = "postgresql://flocks@db/flocks"
    create_engine(DB_URL)

def own_file():
    SCRATCH = "local.db"
    con = sqlite3.connect(SCRATCH)
    return con

def reset():
    global DB_URL
    DB_URL = "sqlite:///other.db"
    create_engine(DB_URL)

def outer():
    url = "sqlite:///a.db"
    def inner():
        nonlocal url
        url = "sqlite:///b.db"
        return create_engine(url)
    return inner

def with_default(engine=create_engine(DB_URL)):
    DB_URL = "postgresql://flocks@db/flocks"
    return engine
'''


def test_read_only_and_in_memory_opens_are_fine_however_written():
    assert lint.check_python(SAFE_OPENS, "reads.py") == []


def test_a_name_that_may_hold_a_file_still_counts():
    findings = lint.check_python(KEEPS, "keeps.py")
    assert [(f.code, f.line) for f in findings] == [(lint.SQLITE_STORAGE, line) for line in (14, 15, 16, 17, 18, 24, 32, 38, 45, 48)]
    assert "notes.db" in findings[0].message


def test_python_that_does_not_parse_has_no_findings():
    assert lint.check_python("def broken(:\n", "x.py") == []


def test_shell_writing_with_the_sqlite3_cli_is_an_error_and_reading_a_warning():
    findings = lint.check_shell(
        "#!/bin/sh\n# sqlite3 x.db 'INSERT'\nsqlite3 data.db \"INSERT INTO t VALUES(1)\"\nsqlite3 data.db .dump\n",
        "run.sh",
    )
    assert [(f.code, f.severity, f.line) for f in findings] == [
        (lint.SQLITE_STORAGE, lint.ERROR, 3),
        (lint.SQLITE_CLI, lint.WARNING, 4),
    ]


SHELL = """#!/bin/sh
sqlite3 "$DB" <<'SQL'
CREATE TABLE t(a);
INSERT INTO t VALUES (1);
SQL
sqlite3 -readonly evidence.db "SELECT 'last update' FROM t"
sqlite3 evidence.db "SELECT 'last update' FROM t"
echo "INSERT INTO t VALUES (2);" | sqlite3 data.db
sqlite3 data.db ".import rows.csv t"
sqlite3 data.db "
UPDATE t SET a = 3;
"
echo "Delete old rows"; sqlite3 data.db .tables
n=$(sqlite3 data.db "SELECT count(*) FROM t")
cat <<EOF | sqlite3 -bail data.db
DELETE FROM t;
EOF
sqlite3 -cmd "PRAGMA busy_timeout=500" data.db "REPLACE INTO t VALUES (4)"
"""


def test_shell_reads_the_sql_sqlite3_is_given():
    findings = lint.check_shell(SHELL, "run.sh")
    assert [(f.code, f.line) for f in findings] == [
        (lint.SQLITE_STORAGE, 2),
        (lint.SQLITE_CLI, 6),
        (lint.SQLITE_CLI, 7),
        (lint.SQLITE_STORAGE, 8),
        (lint.SQLITE_STORAGE, 9),
        (lint.SQLITE_STORAGE, 10),
        (lint.SQLITE_CLI, 13),
        (lint.SQLITE_CLI, 14),
        (lint.SQLITE_STORAGE, 15),
        (lint.SQLITE_STORAGE, 18),
    ]
    assert all(f.severity == (lint.ERROR if f.code == lint.SQLITE_STORAGE else lint.WARNING) for f in findings)
    # Run from PowerShell on Windows as well as from sh.
    assert "$env:FLOCKS_PYTHON" in findings[0].message and '"$FLOCKS_PYTHON"' in findings[0].message


QUOTING = """#!/bin/bash
sqlite3 -separator '|' notes.db 'CREATE TABLE notes(id)'
sqlite3 notes.db $'INSERT INTO notes VALUES (1)'
sqlite3 notes.db <<- EOF
\tSELECT count(*) FROM notes;
\tEOF
sqlite3 notes.db "DELETE FROM notes"
sqlite3 -readonly notes.db "SELECT 'last update' FROM notes"
"""


def test_shell_quoting_does_not_hide_writes():
    findings = lint.check_shell(QUOTING, "run.sh")
    assert [(f.code, f.line) for f in findings] == [
        (lint.SQLITE_STORAGE, 2),
        (lint.SQLITE_STORAGE, 3),
        (lint.SQLITE_CLI, 4),
        (lint.SQLITE_STORAGE, 7),
        (lint.SQLITE_CLI, 8),
    ]


EXTERNAL_SQL = """#!/bin/sh
sqlite3 scene.db < schema.sql
cat schema.sql | sqlite3 scene.db
sqlite3 scene.db ".read schema.sql"
sqlite3 -init schema.sql scene.db .quit
sqlite3 -readonly scene.db < report.sql
/usr/bin/sqlite3 scene.db "CREATE TABLE t(a)"
sqlite3 :memory: < schema.sql
"""


def test_shell_sql_the_check_cannot_read_needs_the_file_opened_read_only():
    findings = lint.check_shell(EXTERNAL_SQL, "init.sh")
    assert [(f.code, f.line) for f in findings] == [
        (lint.SQLITE_STORAGE, 2),
        (lint.SQLITE_STORAGE, 3),
        (lint.SQLITE_STORAGE, 4),
        (lint.SQLITE_STORAGE, 5),
        (lint.SQLITE_CLI, 6),
        (lint.SQLITE_STORAGE, 7),
        (lint.SQLITE_CLI, 8),
    ]


PS1 = """$db = Join-Path $PSScriptRoot 'scene.db'
sqlite3.exe $db "CREATE TABLE IF NOT EXISTS t(a)"
& 'C:\\Tools\\sqlite3.exe' scene.db "INSERT INTO t VALUES (1)"
Get-Content schema.sql | sqlite3 scene.db
sqlite3.exe -readonly scene.db "SELECT count(*) FROM t"
"""


def test_powershell_scripts_are_read_too(tmp_path):
    (tmp_path / "init.ps1").write_text(PS1, encoding="utf-8")
    findings = lint.check_tree(tmp_path)
    assert [(f.path, f.code, f.line) for f in findings] == [
        ("init.ps1", lint.SQLITE_STORAGE, 2),
        ("init.ps1", lint.SQLITE_STORAGE, 3),
        ("init.ps1", lint.SQLITE_STORAGE, 4),
        ("init.ps1", lint.SQLITE_CLI, 5),
    ]


HANDED_OFF = """
import asyncio, functools, sqlite3
import aiosqlite
from sqlalchemy.ext.asyncio import create_async_engine
import sqlalchemy.ext.asyncio as sa_async

async def keeps(loop):
    a = create_async_engine("sqlite+aiosqlite:///scene.db")
    b = await asyncio.to_thread(sqlite3.connect, "scene.db")
    c = await loop.run_in_executor(None, sqlite3.connect, "scene.db")
    d = functools.partial(aiosqlite.connect, "scene.db")
    e = sa_async.create_async_engine("sqlite+aiosqlite:///other.db")

async def fine():
    await asyncio.to_thread(sqlite3.connect, ":memory:")
    create_async_engine("postgresql+asyncpg://h/db")
"""


def test_async_engines_and_connects_handed_to_other_threads_are_errors():
    findings = lint.check_python(HANDED_OFF, "pages/x/api/handlers.py")
    assert sorted((f.code, f.line) for f in findings) == [(lint.SQLITE_STORAGE, line) for line in (8, 9, 10, 11, 12)]


def test_files_with_a_bom_and_crlf_lines_are_read_too(tmp_path):
    # PowerShell scripts are kept as UTF-8 with a BOM and CRLF lines; Windows editors write Python that way too.
    (tmp_path / "init.ps1").write_bytes(b"\xef\xbb\xbf" + b'sqlite3.exe .\\scene.db "CREATE TABLE t(n)"\r\n')
    (tmp_path / "store.py").write_bytes(b"\xef\xbb\xbfimport sqlite3\r\ncon = sqlite3.connect('scene.db')\r\n")
    findings = lint.check_tree(tmp_path)
    assert [(f.path, f.code, f.line) for f in findings] == [
        ("init.ps1", lint.SQLITE_STORAGE, 1),
        ("store.py", lint.SQLITE_STORAGE, 2),
    ]
    assert main(["check", str(tmp_path)]) == 1


NOT_RUN = """#!/bin/sh
grep -q -e sqlite3 -e psql < requirements.txt
if ! command -v sqlite3 >/dev/null; then echo "sqlite3 is needed" >&2; fi
"""

RUN = """#!/bin/bash
if sqlite3 scene.db "CREATE TABLE t(a)"; then :; fi
out=`sqlite3 scene.db "INSERT INTO t VALUES (1)"`
sudo -u flocks sqlite3 scene.db "DELETE FROM t"
env LANG=C sqlite3 scene.db < schema.sql
cat < schema.sql | sqlite3 scene.db
flock -x scene.lock sqlite3 scene.db "CREATE TABLE t(a)"
init() { local result=`sqlite3 scene.db "CREATE TABLE t(a)"`; }
"""

PS1_RUN = """$out = sqlite3.exe scene.db "CREATE TABLE t(a)"
try { sqlite3.exe scene.db "INSERT INTO t VALUES (1)" } catch { }
$result += sqlite3.exe scene.db "CREATE TABLE u(a)"
"""

LOGGED = """
import logging, sqlite3
logging.debug("driver %s version %s", sqlite3.connect, sqlite3.sqlite_version)
print(sqlite3.connect, "scene.db")

def keeps(pool):
    anyio.to_thread.run_sync(sqlite3.connect, "scene.db")
    return pool.submit(sqlite3.connect, "scene.db")
"""

ALIASED = """
import sqlite3, aiosqlite
from asyncio import to_thread as offload
from functools import partial as bind

async def keeps():
    await offload(sqlite3.connect, "scene.db")
    return bind(aiosqlite.connect, "scene.db")
"""


def test_sqlite3_counts_where_it_is_run_not_where_it_is_named():
    assert lint.check_shell(NOT_RUN, "install.sh") == []
    assert [(f.code, f.line) for f in lint.check_shell(RUN, "init.sh")] == [
        (lint.SQLITE_STORAGE, line) for line in (2, 3, 4, 5, 6, 7, 8)]
    assert [(f.code, f.line) for f in lint.check_shell(PS1_RUN, "init.ps1")] == [
        (lint.SQLITE_STORAGE, 1), (lint.SQLITE_STORAGE, 2), (lint.SQLITE_STORAGE, 3)]
    # A connect passed to a call that does not run it (logging, print) opens nothing.
    assert [(f.code, f.line) for f in lint.check_python(LOGGED, "tools/x.py")] == [
        (lint.SQLITE_STORAGE, 7), (lint.SQLITE_STORAGE, 8)]
    # Imported under another name, a call that runs the connect still does.
    assert [(f.code, f.line) for f in lint.check_python(ALIASED, "tools/y.py")] == [
        (lint.SQLITE_STORAGE, 7), (lint.SQLITE_STORAGE, 8)]


def test_workflow_nodes_are_read_as_python(tmp_path):
    flow = tmp_path / "pkg" / "plugins" / "workflows" / "drill"
    flow.mkdir(parents=True)
    nodes = [
        {"id": "save", "type": "python", "code": "import sqlite3\ncon = sqlite3.connect('notes.db')\n"},
        {"id": "plain", "code": "import sqlite3\nsqlite3.connect('more.db')"},
        {"id": "think", "type": "logic", "code": "import sqlite3\nsqlite3.connect(':memory:')"},
        {"id": "call", "type": "tool", "code": "import sqlite3\nsqlite3.connect('unused.db')"},
        {"id": "empty", "type": "logic", "code": None},
        {"id": "odd", "type": {"kind": "python"}, "code": "import sqlite3\nsqlite3.connect('odd.db')"},
    ]
    (flow / "workflow.json").write_text(json.dumps({"name": "drill", "nodes": nodes}), encoding="utf-8")
    (flow / "broken").mkdir()
    (flow / "broken" / "workflow.json").write_text("{not json", encoding="utf-8")
    findings = lint.check_tree(tmp_path / "pkg")
    assert [(f.path, f.line, f.code) for f in findings] == [
        ("plugins/workflows/drill/workflow.json#save", 2, lint.SQLITE_STORAGE),
        ("plugins/workflows/drill/workflow.json#plain", 2, lint.SQLITE_STORAGE),
    ]


def test_on_sqlite_every_finding_is_a_warning():
    findings = lint.check_python(PY, "handler.py")
    assert {f.severity for f in lint.on_backend(findings, sqlite=True)} == {lint.WARNING}
    assert lint.on_backend(findings, sqlite=False) == findings


def _package(tmp_path: Path) -> Path:
    tool = tmp_path / "pkg" / "plugins" / "tools" / "python" / "drill"
    tool.mkdir(parents=True)
    (tool / "drill.handler.py").write_text("import sqlite3\ncon = sqlite3.connect('drill.db')\n", encoding="utf-8")
    skill = tmp_path / "pkg" / "plugins" / "skills" / "ops" / "scripts"
    skill.mkdir(parents=True)
    (skill / "ok.py").write_text("from flocks.scene_data import SceneData\ndb = SceneData('drill')\n", encoding="utf-8")
    cache = tmp_path / "pkg" / "node_modules" / "x"
    cache.mkdir(parents=True)
    (cache / "skip.py").write_text("import sqlite3\nsqlite3.connect('n.db')\n", encoding="utf-8")
    return tmp_path / "pkg"


def test_check_tree_reads_python_and_shell_files_outside_skipped_dirs(tmp_path):
    findings = lint.check_tree(_package(tmp_path))
    assert [(f.path, f.line) for f in findings] == [("plugins/tools/python/drill/drill.handler.py", 2)]


def test_check_command_exits_1_on_errors_and_0_when_judged_for_sqlite(tmp_path, capsys):
    root = _package(tmp_path)
    assert main(["check", str(root)]) == 1
    out = capsys.readouterr().out
    assert "plugins/tools/python/drill/drill.handler.py:2: error: [sqlite_storage]" in out
    assert main(["check", str(root), "--backend", "sqlite"]) == 0
    capsys.readouterr()
    assert main(["check", str(root), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["errors"] == 1 and report["findings"][0]["code"] == "sqlite_storage"
    assert main(["check", str(tmp_path / "missing")]) == 2
