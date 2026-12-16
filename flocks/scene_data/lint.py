"""
What in a scene's code keeps data in SQLite files instead of the scene data service.

Read from the files without running anything:

``sqlite_storage`` (an error)
    The code opens a SQLite file of its own (``sqlite3.connect('x.db')``, also
    handed to another thread as ``asyncio.to_thread(sqlite3.connect, 'x.db')``;
    ``aiosqlite``; a ``sqlite:`` SQLAlchemy URL, async engines included;
    ``apsw``; the ``sqlite3`` command line writing a file, or running SQL this
    check cannot read -- a file, another program's output -- on a file not
    opened ``-readonly``).  Where the main database is not SQLite that
    data would live outside the database: a scene package doing it is refused
    there, and keeps working on SQLite with a warning.  ``:memory:`` and
    read-only opens (``mode=ro``, ``immutable=1``) are fine everywhere.
``sqlite_cli`` (a warning)
    A shell script runs the ``sqlite3`` command line without writing a file.
``sqlite_standalone`` (a warning)
    A file whose first lines say ``# scene-data: standalone`` runs outside
    Flocks with a file of its own (a program shipped to another host).

``python -m flocks.scene_data check <dir>`` prints them for a scene package or
a plugin directory: its Python files, shell and PowerShell scripts and the code
nodes of its workflows (``workflow.json``).  A file name is read where the code spells it
out; one built at run time from what the file does not show counts as a file.
"""

from __future__ import annotations

import ast
import json
import re
import shlex
import warnings
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

from flocks.scene_data import sqltext

ERROR = "error"
WARNING = "warning"

SQLITE_STORAGE = "sqlite_storage"
SQLITE_CLI = "sqlite_cli"
SQLITE_STANDALONE = "sqlite_standalone"
STANDALONE_MARK = re.compile(r"^[ \t]*#[ \t]*scene-data:[ \t]*standalone\b", re.M)
STANDALONE_MARK_LINES = 20

_SKIP_DIRS = frozenset({".git", ".svn", ".hg", "node_modules", "dist", "__pycache__", ".venv", "venv"})
_PY_SUFFIXES = frozenset({".py"})
_SHELL_SUFFIXES = frozenset({".sh", ".bash", ".ps1"})
_WORKFLOW = "workflow.json"
_CODE_NODES = frozenset({"python", "logic"})  # workflow node types that run their code
_MAX_FILE_BYTES = 2 * 1024 * 1024
_READ_ONLY_URI = re.compile(r"(?:^|[?&])(?:mode=(?:ro|memory)|immutable=1)(?:&|$)")
_DB_NAME = re.compile(r"[\w.-]+\.(?:db|sqlite3?|db3)$")
_SHELL_SQLITE = re.compile(r"""(?:^|[;&|(`'"\s/\\])sqlite3(?:\.exe)?['"]?\s+(?!-(?:version|help)\b)\S""", re.I)
_SHELL_WRITE = re.compile(r"\b(?:INSERT|UPDATE|DELETE|CREATE|REPLACE|DROP|ALTER)\b", re.I)
_SQLITE_URL = re.compile(r"sqlite(?:\+\w+)?://(.*)$", re.I | re.S)
_URI_ON = re.compile(r"(?:^|&)uri=true(?:&|$)", re.I)
_NAME_DEPTH = 8  # names read through other names, at most
_CONNECTS = frozenset({"sqlite3.connect", "aiosqlite.connect"})
_ENGINES = frozenset({"create_engine", "create_async_engine"})  # SQLAlchemy's, read the same way
_MAX_TEXTS = 64  # texts one argument can be, at most
# Calls that run the callable at this position of their arguments, with the arguments after it.
_HANDOFFS = {"to_thread": 0, "run_in_executor": 1, "partial": 0, "submit": 0, "run_sync": 0, "run_in_threadpool": 0}


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # what it is where the main database is not SQLite
    path: str
    line: int
    message: str

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------- Python


class _PythonFile:
    def __init__(self, rel: str, tree: ast.AST) -> None:
        self.rel = rel
        self.tree = tree
        self.modules: dict[str, str] = {}  # local name -> sqlite3 | aiosqlite | sqlalchemy | apsw
        self.functions: dict[str, str] = {}  # local name -> module.function
        self.handoffs: dict[str, str] = {}  # local name -> a call in _HANDOFFS (from asyncio import to_thread as t)
        # (scope, name) -> each binding of the name in that scope: (value, scopes it is read in), None when unknown
        self.bindings: dict[tuple[int, str], list[Optional[tuple[ast.AST, tuple[int, ...]]]]] = {}
        self.declared: dict[int, dict[str, int]] = {}  # scope -> {name: the scope its global/nonlocal binds in}
        self.scopes: dict[int, tuple[int, ...]] = {}  # id of a call -> the scopes it reads names from, innermost first
        self.findings: list[Finding] = []

    def scan(self) -> list[Finding]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in {"sqlite3", "aiosqlite", "sqlalchemy", "apsw"}:
                        self.modules[alias.asname or root] = root
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                root = node.module.split(".")[0]
                for alias in node.names:
                    if root in {"sqlite3", "aiosqlite"} and alias.name == "connect":
                        self.functions[alias.asname or alias.name] = f"{root}.connect"
                    elif root == "sqlalchemy" and alias.name in _ENGINES:
                        self.functions[alias.asname or alias.name] = "sqlalchemy.create_engine"
                    elif alias.name in _HANDOFFS:
                        self.handoffs[alias.asname or alias.name] = alias.name
        self._bind(self.tree, (id(self.tree),))
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                self._call(node)
        return self.findings

    def _add(self, scopes: tuple[int, ...], name: str, binding: Optional[tuple[ast.AST, tuple[int, ...]]]) -> None:
        scope = self.declared.get(scopes[0], {}).get(name, scopes[0])  # global x / nonlocal x bind outside
        self.bindings.setdefault((scope, name), []).append(binding)

    def _bind(self, node: ast.AST, scopes: tuple[int, ...]) -> None:
        """Record the bindings of names in and under *node*, by the function (or module) they belong to."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            if not isinstance(node, ast.Lambda):
                self._add(scopes, node.name, None)
            inner = (id(node), *scopes)
            # Defaults and decorators run where the function is defined; arguments and body inside it.
            for part in [*node.args.defaults, *node.args.kw_defaults, *getattr(node, "decorator_list", [])]:
                if part is not None:
                    self._bind(part, scopes)
            for arg in ast.walk(node.args):
                if isinstance(arg, ast.arg):
                    self._add(inner, arg.arg, None)
            for child in node.body if isinstance(node.body, list) else [node.body]:
                self._bind(child, inner)
            return
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            outer = scopes[-1] if isinstance(node, ast.Global) else (scopes[1] if len(scopes) > 1 else scopes[-1])
            self.declared.setdefault(scopes[0], {}).update(dict.fromkeys(node.names, outer))
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            self._add(scopes, node.id, None)
        elif isinstance(node, ast.alias):
            self._add(scopes, node.asname or node.name.split(".")[0], None)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    self._add(scopes, target.id, (node.value, scopes))
                else:
                    self._bind(target, scopes)
            self._bind(node.value, scopes)
            return
        elif isinstance(node, ast.Call):
            self.scopes[id(node)] = scopes
        for child in ast.iter_child_nodes(node):
            self._bind(child, scopes)

    def _texts(self, node: ast.AST, scopes: tuple[int, ...], depth: int = 0) -> list[str]:
        """Every text *node* can be, as far as this file shows, with `` x `` for what it does not spell out.

        A name reads the bindings of the function (or module) it belongs to, as
        Python does: a parameter, a loop variable or a computed value can hold anything.
        """
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if depth > _NAME_DEPTH:
            return [" x "]
        if isinstance(node, ast.Name):
            bindings = next(
                (self.bindings[(scope, node.id)] for scope in scopes if (scope, node.id) in self.bindings), None)
            texts: list[str] = []
            for binding in bindings or [None]:
                texts += self._texts(binding[0], binding[1], depth + 1) if binding is not None else [" x "]
            return list(dict.fromkeys(texts))[:_MAX_TEXTS]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "as_uri":
            return ["file:/// x "]  # pathlib's file: URI of a path
        if isinstance(node, ast.JoinedStr):
            parts = [[v.value] if isinstance(v, ast.Constant) else self._texts(v.value, scopes, depth + 1)
                     for v in node.values if isinstance(v, (ast.Constant, ast.FormattedValue))]
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = [self._texts(node.left, scopes, depth + 1), self._texts(node.right, scopes, depth + 1)]
        else:
            return [" x "]
        texts = [""]
        for options in parts:
            texts = [text + option for text in texts for option in options][:_MAX_TEXTS]
        return texts

    def _target(self, func: ast.AST) -> Optional[str]:
        if isinstance(func, ast.Attribute):
            root = func.value
            while isinstance(root, ast.Attribute):  # sqlalchemy.ext.asyncio.create_async_engine
                root = root.value
            module = self.modules.get(root.id) if isinstance(root, ast.Name) else None
            if module is not None:
                name = "create_engine" if module == "sqlalchemy" and func.attr in _ENGINES else func.attr
                return f"{module}.{name}"
        if isinstance(func, ast.Name):
            return self.functions.get(func.id)
        return None

    def _call(self, node: ast.Call) -> None:
        target = self._target(node.func)
        scopes = self.scopes.get(id(node), (id(self.tree),))
        # A connect handed to a call that runs it (asyncio.to_thread, loop.run_in_executor, functools.partial,
        # an executor's submit, anyio's to_thread.run_sync, starlette's run_in_threadpool): the database is the
        # argument after it.
        if isinstance(node.func, ast.Attribute):
            called = node.func.attr
        else:
            called = self.handoffs.get(getattr(node.func, "id", None), getattr(node.func, "id", None))
        at = _HANDOFFS.get(called)
        handed = node.args[at] if at is not None and len(node.args) > at else None
        if isinstance(handed, (ast.Name, ast.Attribute)) and self._target(handed) in _CONNECTS:
            database = node.args[at + 1] if len(node.args) > at + 1 else _keyword(node, "database")
            self._connect(node, self._target(handed), database, scopes)
        elif target in _CONNECTS:
            self._connect(node, target, node.args[0] if node.args else _keyword(node, "database"), scopes)
        elif target == "sqlalchemy.create_engine":
            url = node.args[0] if node.args else _keyword(node, "url")
            texts = self._texts(url, scopes) if url is not None else []
            if url is not None and all(text == " x " for text in texts):
                texts = _constants(url)  # nothing of it spelled out here: look at the strings in it
            if any(_sqlite_file_url(text) for text in texts):
                self._storage(node, target, url)
        elif target is not None and target.startswith("apsw.") and target.endswith("Connection"):
            filename = node.args[0] if node.args else _keyword(node, "filename")
            flags = node.args[1] if len(node.args) > 1 else _keyword(node, "flags")
            words = {n.attr for n in ast.walk(flags) if isinstance(n, ast.Attribute)} if flags is not None else set()
            read_only = "SQLITE_OPEN_READONLY" in words and "SQLITE_OPEN_READWRITE" not in words
            uri_on = "SQLITE_OPEN_URI" in words
            if not (read_only or (filename is not None and all(
                    _harmless_name(text, uri_on) for text in self._texts(filename, scopes)))):
                self._storage(node, target, filename)

    def _connect(self, node: ast.Call, target: str, database: Optional[ast.AST], scopes: tuple[int, ...]) -> None:
        uri = _keyword(node, "uri")
        uri_on = isinstance(uri, ast.Constant) and uri.value is True
        if database is not None and not all(_harmless_name(text, uri_on) for text in self._texts(database, scopes)):
            self._storage(node, target, database)

    def _storage(self, node: ast.Call, target: str, database: Optional[ast.AST]) -> None:
        texts: list[str] = []
        if database is not None:
            texts = self._texts(database, self.scopes.get(id(node), (id(self.tree),))) + _constants(database)
        names = [text for text in texts if _DB_NAME.search(text)]
        what = f"SQLite 文件 {_DB_NAME.search(names[0]).group(0).split('/')[-1]} " if names else "SQLite 文件"
        self.findings.append(Finding(
            SQLITE_STORAGE, ERROR, self.rel, node.lineno,
            f"{target}() 直接打开 {what}保存数据；改用场景数据服务：from flocks.scene_data import SceneData，db = SceneData('<场景 ID>')；页面后端用 ctx.services.scene_data，工作流节点用 scene_data",
        ))


def _keyword(node: ast.Call, name: str) -> Optional[ast.AST]:
    return next((kw.value for kw in node.keywords if kw.arg == name), None)


def _constants(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _harmless_name(text: str, uri: bool) -> bool:
    """Whether SQLite opening *text* keeps nothing in a file: in memory, or read-only.

    *uri*: names are read as URIs (``uri=True``), where ``file:...?mode=ro``,
    ``immutable=1`` and ``file::memory:`` say so.
    """
    if text in (":memory:", ""):
        return True
    if not (uri and text.startswith("file:")):
        return False
    path, _, query = text[len("file:"):].partition("?")
    return path == ":memory:" or bool(_READ_ONLY_URI.search(query))


def _sqlite_file_url(text: str) -> bool:
    """Whether *text* is a SQLAlchemy URL of a SQLite file that can be written."""
    found = _SQLITE_URL.match(text.strip())
    if found is None:
        return False
    database, _, query = found.group(1).partition("?")
    database = database[1:] if database.startswith("/") else database
    if database in ("", ":memory:"):
        return False
    return not (_URI_ON.search(query) and _harmless_name(f"{database}?{query}", True))


def standalone(text: str) -> bool:
    """Whether the file says, in its first lines, that it runs outside Flocks (``# scene-data: standalone``)."""
    head = "\n".join(text.splitlines()[:STANDALONE_MARK_LINES])
    return bool(STANDALONE_MARK.search(head))


def _as_standalone(findings: list[Finding]) -> list[Finding]:
    """A standalone file keeps its own SQLite file: said once per open."""
    return [
        Finding(
            SQLITE_STANDALONE, WARNING, f.path, f.line,
            "标了 scene-data: standalone，按在 Flocks 之外运行的程序处理，用自己的 SQLite 文件；"
            "在 Flocks 里（工具、页面后端）调用它打开 SQLite 文件，主数据库不是 SQLite 时仍会被拦下",
        )
        for f in findings if f.code in (SQLITE_STORAGE, SQLITE_CLI)
    ]


def check_python(text: str, rel: str) -> list[Finding]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the scene's invalid escapes are not ours to report
            tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    findings = sorted(_PythonFile(rel, tree).scan(), key=lambda finding: finding.line)  # in the file's order
    return _as_standalone(findings) if standalone(text) else findings


def check_shell(text: str, rel: str) -> list[Finding]:
    findings = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        number, line = index + 1, lines[index]
        index += 1
        if line.strip().startswith("#") or not _SHELL_SQLITE.search(line):
            continue
        command, index = _shell_command(line, lines, index)
        writes, index = _shell_writes(command, lines, index)
        if writes is None:  # the line names sqlite3 without running it (a message, a check for the program)
            continue
        findings.append(Finding(
            SQLITE_STORAGE if writes else SQLITE_CLI,
            ERROR if writes else WARNING,
            rel, number,
            "脚本用 sqlite3 命令行写 SQLite 文件；改成 Python 脚本调场景数据服务"
            "（sh 里用 \"$FLOCKS_PYTHON\" 运行，Windows PowerShell 里用 & $env:FLOCKS_PYTHON 运行），"
            "或者用 curl 调 $FLOCKS_SCENE_DATA_URL"
            if writes else "脚本调用 sqlite3 命令行；只读取已有文件可以，用它保存场景数据请改用场景数据服务",
        ))
    return _as_standalone(findings) if standalone(text) else findings


_SHELL_COMMAND_LINES = 200  # a quoted argument of sqlite3 runs over at most this many lines
_SHELL_PUNCTUATION = "();<>|&"
_SQLITE_OPTION_VALUES = {"-A": 1, "-cmd": 1, "-init": 1, "-maxsize": 1, "-mmap": 1, "-newline": 1, "-nonce": 1,
                         "-nullvalue": 1, "-separator": 1, "-vfs": 1, "-escape": 1, "-lookaside": 2, "-pagecache": 2}
_SQL_WRITE_LEADS = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER"})
_SQL_CTE_WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE"})
_DOT_WRITES = frozenset({".import", ".restore", ".read"})  # .read: SQL from a file this check cannot read


_QUOTED_OPERATOR = re.compile(r"""(?<!\S)(['"])[();<>|&]+\1(?!\S)""")  # '|' as an argument, not a pipe
_ANSI_QUOTE = re.compile(r"(?<!\S)\$'")  # bash's $'...': read as '...'


def _shell_tokens(command: str) -> Optional[list[str]]:
    command = _ANSI_QUOTE.sub("'", _QUOTED_OPERATOR.sub(" _ ", command))
    lexer = shlex.shlex(command, posix=True, punctuation_chars=_SHELL_PUNCTUATION)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:  # a quote still open
        return None


def _shell_command(line: str, lines: list[str], index: int) -> tuple[str, int]:
    """The command starting at *line*: joined with the lines a trailing ``\\`` or an open quote carries it into."""
    command, taken = line, 0
    while index < len(lines) and taken < _SHELL_COMMAND_LINES:
        if command.rstrip().endswith("\\"):
            command = command.rstrip()[:-1] + " " + lines[index]
        elif _shell_tokens(command) is None:
            command += "\n" + lines[index]
        else:
            break
        index += 1
        taken += 1
    return command, index


def _shell_writes(command: str, lines: list[str], index: int) -> tuple[Optional[bool], int]:
    """Whether a sqlite3 call in *command* writes a file it opens (None: *command* does not run sqlite3);
    and the line after its here-documents."""
    tokens = _shell_tokens(command)
    if tokens is None:
        return bool(_SHELL_WRITE.search(command)) and "-readonly" not in command, index
    # Simple commands, with the separator before each and their redirections.
    commands: list[tuple[str, list[str], list[tuple[str, str]]]] = []
    words: list[str] = []
    redirects: list[tuple[str, str]] = []
    before = ""
    pending: Optional[str] = None
    for token in tokens:
        if pending == "<<" and token == "-":
            pending = "<<-"  # "<<- EOF": the delimiter is the next word
        elif pending is not None:
            redirects.append((pending, token))
            pending = None
        elif token and all(char in _SHELL_PUNCTUATION for char in token):
            if "<" in token or ">" in token:
                pending = token
            else:
                commands.append((before, words, redirects))
                words, redirects, before = [], [], token
        else:
            words.append(token)
    commands.append((before, words, redirects))
    # Here-documents follow the command, in the order they were opened.
    bodies: dict[int, list[str]] = {}
    for position, (_before, _words, redirects) in enumerate(commands):
        for operator, target in redirects:
            if operator in ("<<", "<<-"):
                strip = operator == "<<-" or target.startswith("-")
                delimiter = target[1:] if operator == "<<" and strip else target
                body = []
                while index < len(lines):
                    line = lines[index]
                    index += 1
                    if (line.lstrip("\t") if strip else line) == delimiter:
                        break
                    body.append(line)
                bodies.setdefault(position, []).append("\n".join(body))
            elif operator == "<<<":
                bodies.setdefault(position, []).append(target)
    runs = False
    for position, (before, words, redirects) in enumerate(commands):
        at = _sqlite3_at(words)
        if at is None:
            continue
        runs = True
        database, read_only, sql, external = _sqlite_arguments(words[at + 1:])
        if read_only or database is None or _harmless_name(database, True):
            continue
        # SQL this check cannot read (a file, another program's output) may write: the file needs -readonly.
        external = external or any(operator == "<" for operator, _target in redirects)
        sql += bodies.get(position, [])
        if before in ("|", "|&") and position:
            _, fed, fed_redirects = commands[position - 1]
            sql += bodies.get(position - 1, [])
            if fed and fed[0] in ("echo", "printf"):
                sql += [word for word in fed[1:] if not word.startswith("-")]
            elif fed != ["cat"] or any(operator == "<" for operator, _target in fed_redirects):
                external = True  # cat alone passes on its here-document, read above; cat < file a file
        if external or any(_sql_writes(text) for text in sql):
            return True, index
    return (False if runs else None), index


_SHELL_LEADS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "try", "catch", "finally"})
_DECLARES = frozenset({"local", "export", "declare", "typeset", "readonly"})  # assignments follow, after options
_LAUNCHERS = frozenset({"sudo", "doas", "env", "exec", "command", "nohup", "nice", "ionice", "time", "timeout", "xargs",
                        "stdbuf", "flock", "setsid", "chronic", "unbuffer", "caffeinate"})
_PS_ASSIGN = re.compile(r"(?:[-+*/%]|\?\?)?=")  # PowerShell: $x = ..., $x += ...
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _sqlite3_at(words: list[str]) -> Optional[int]:
    """Where the simple command *words* runs the sqlite3 command line, if it does: as the command (after
    words like ``if`` and variable assignments, sh's -- ``local`` ones too -- or PowerShell's), or as what
    a launcher (``sudo``, ``env``, ``flock``, ``xargs`` ...) runs.  Named anywhere else -- ``grep -e sqlite3``, ``command -v sqlite3`` -- it
    does not run."""
    k = 0
    while k < len(words):
        word = words[k]
        if _is_sqlite3(word):  # also out=`sqlite3 ...`
            return k
        if word in _SHELL_LEADS or _ASSIGNMENT.match(word):
            k += 1
        elif word in _DECLARES:
            k += 1
            while k < len(words) and words[k].startswith("-"):
                k += 1
        elif word.startswith("$") and k + 1 < len(words) and _PS_ASSIGN.fullmatch(words[k + 1]):
            k += 2  # PowerShell: $out = sqlite3.exe ..., $rows += sqlite3.exe ...
        elif word in _LAUNCHERS and not (word == "command" and words[k + 1:k + 2] in (["-v"], ["-V"])):
            return next((j for j in range(k + 1, len(words)) if _is_sqlite3(words[j])), None)
        else:
            return None
    return None


def _is_sqlite3(word: str) -> bool:
    """Whether *word* runs the sqlite3 command line (any directory; ``sqlite3.exe`` on Windows)."""
    name = word.rsplit("`", 1)[-1].replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("sqlite3", "sqlite3.exe")


def _sqlite_arguments(args: list[str]) -> tuple[Optional[str], bool, list[str], bool]:
    """The database file, whether it is opened read-only, the SQL of a sqlite3 command line, and whether
    it also runs SQL from a file (``-init``)."""
    database: Optional[str] = None
    read_only = external = False
    sql: list[str] = []
    k = 0
    while k < len(args):
        arg = args[k]
        k += 1
        if arg.startswith("-") and len(arg) > 1:
            option = "-" + arg.lstrip("-")
            if option == "-readonly":
                read_only = True
            elif option == "-cmd" and k < len(args):
                sql.append(args[k])
            elif option == "-init":
                external = True
            k += _SQLITE_OPTION_VALUES.get(option, 0)
        elif database is None:
            database = arg
        else:
            sql.append(arg)
    return database, read_only, sql, external


def _sql_writes(sql: str) -> bool:
    """Whether *sql*, as the sqlite3 command line runs it, changes the database."""
    kept = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("."):
            if stripped.split()[0].lower() in _DOT_WRITES:
                return True
            continue
        kept.append(line)
    for statement in sqltext.split_statements("\n".join(kept)):
        tokens = sqltext.significant(sqltext.tokenize(statement))
        if not tokens or tokens[0].kind != sqltext.WORD:
            continue
        if tokens[0].upper in _SQL_WRITE_LEADS:
            return True
        if tokens[0].upper == "WITH":
            depth = 0
            for token in tokens:
                if token.text == "(":
                    depth += 1
                elif token.text == ")":
                    depth -= 1
                elif depth == 0 and token.kind == sqltext.WORD and token.upper in _SQL_CTE_WRITES:
                    return True
    return False


# --------------------------------------------------------------------- files


def iter_files(root: Path) -> Iterator[Path]:
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in _SKIP_DIRS:
                    stack.append(entry)
            elif entry.suffix.lower() in _PY_SUFFIXES | _SHELL_SUFFIXES or entry.name == _WORKFLOW:
                yield entry


def check_file(path: Path, rel: str) -> list[Finding]:
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return []
        text = path.read_text(encoding="utf-8-sig", errors="replace")  # a BOM (PowerShell, Windows editors) is not code
    except OSError:
        return []
    if path.name == _WORKFLOW:
        return check_workflow(text, rel)
    suffix = path.suffix.lower()
    if suffix in _PY_SUFFIXES:
        return check_python(text, rel)
    if suffix == ".ps1":
        return check_shell(text.replace("\\", "/"), rel)  # in PowerShell a backslash only separates paths
    if suffix in _SHELL_SUFFIXES:
        return check_shell(text, rel)
    return []


def check_workflow(text: str, rel: str) -> list[Finding]:
    """The code of a workflow's Python and logic nodes, read as Python: paths ``<rel>#<node id>``."""
    try:
        data = json.loads(text.removeprefix("\ufeff"))
    except ValueError:
        return []
    nodes = data.get("nodes") if isinstance(data, dict) else None
    findings: list[Finding] = []
    for node in nodes if isinstance(nodes, list) else ():
        kind = node.get("type", "python") if isinstance(node, dict) else None
        if not isinstance(kind, str) or kind not in _CODE_NODES:
            continue
        code = node.get("code")
        if isinstance(code, str) and code.strip():
            findings.extend(check_python(code, f"{rel}#{node.get('id')}"))
    return findings


def check_tree(root: Path) -> list[Finding]:
    """Every finding under *root*, paths relative to it, in file order."""
    root = Path(root)
    findings: list[Finding] = []
    for path in iter_files(root):
        findings.extend(check_file(path, path.relative_to(root).as_posix()))
    return findings


def keeps_sqlite_files(findings: Iterable[Finding]) -> bool:
    return any(f.code == SQLITE_STORAGE for f in findings)


def on_backend(findings: Iterable[Finding], *, sqlite: bool) -> list[Finding]:
    """*findings* as they stand on this backend: on SQLite nothing stops a scene, so all are warnings."""
    if not sqlite:
        return list(findings)
    return [Finding(f.code, WARNING, f.path, f.line, f.message) for f in findings]


__all__ = [
    "ERROR",
    "SQLITE_CLI",
    "SQLITE_STANDALONE",
    "SQLITE_STORAGE",
    "STANDALONE_MARK",
    "WARNING",
    "Finding",
    "check_file",
    "check_python",
    "check_shell",
    "check_tree",
    "check_workflow",
    "iter_files",
    "keeps_sqlite_files",
    "on_backend",
    "standalone",
]
