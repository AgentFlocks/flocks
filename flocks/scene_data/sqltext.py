"""SQL text as SQLite reads it: tokens and statements.

``flocks.scene_data.lint`` reads the SQL a shell script hands the ``sqlite3``
command line, to tell whether it writes the file; it needs to know what in a
statement is a string, a comment, an identifier or a keyword.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

SPACE = "space"
COMMENT = "comment"
STRING = "string"  # '...'
QUOTED = "quoted"  # "...", `...` or [...]: an identifier
WORD = "word"  # a keyword or a bare identifier
NUMBER = "number"
PARAM = "param"  # ?, ?NNN, :name, @name, $name
PUNCT = "punct"

_OPERATORS = ("||", "==", "!=", "<>", "<=", ">=", "<<", ">>")


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    start: int

    @property
    def upper(self) -> str:
        return self.text.upper()

    @property
    def significant(self) -> bool:
        return self.kind not in (SPACE, COMMENT)


def _word_char(char: str, first: bool) -> bool:
    if char == "_" or char.isalpha():
        return True
    return not first and (char.isdigit() or char == "$")


def tokenize(sql: str) -> list[Token]:
    """Split *sql* into tokens.  An unterminated string, comment or quoted name runs to the end."""
    tokens: list[Token] = []
    i, n = 0, len(sql)
    while i < n:
        char = sql[i]
        start = i
        if char.isspace():
            while i < n and sql[i].isspace():
                i += 1
            tokens.append(Token(SPACE, sql[start:i], start))
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
            tokens.append(Token(COMMENT, sql[start:i], start))
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            tokens.append(Token(COMMENT, sql[start:i], start))
        elif char in "'\"`":
            i += 1
            while i < n:
                if sql[i] == char:
                    if i + 1 < n and sql[i + 1] == char:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            tokens.append(Token(STRING if char == "'" else QUOTED, sql[start:i], start))
        elif char == "[":
            end = sql.find("]", i + 1)
            i = n if end < 0 else end + 1
            tokens.append(Token(QUOTED, sql[start:i], start))
        elif char == "?":
            i += 1
            while i < n and sql[i].isdigit():
                i += 1
            tokens.append(Token(PARAM, sql[start:i], start))
        elif char in ":@$" and i + 1 < n and _word_char(sql[i + 1], True):
            i += 1
            while i < n and _word_char(sql[i], False):
                i += 1
            tokens.append(Token(PARAM, sql[start:i], start))
        elif char.isdigit() or (char == "." and i + 1 < n and sql[i + 1].isdigit()):
            if sql.startswith(("0x", "0X"), i):
                i += 2
                while i < n and (sql[i].isdigit() or sql[i].lower() in "abcdef"):
                    i += 1
            else:
                while i < n and (sql[i].isdigit() or sql[i] == "."):
                    i += 1
                if i < n and sql[i] in "eE" and (i + 1 < n and (sql[i + 1].isdigit() or sql[i + 1] in "+-")):
                    i += 2
                    while i < n and sql[i].isdigit():
                        i += 1
            tokens.append(Token(NUMBER, sql[start:i], start))
        elif _word_char(char, True):
            while i < n and _word_char(sql[i], False):
                i += 1
            tokens.append(Token(WORD, sql[start:i], start))
        else:
            operator = next((op for op in _OPERATORS if sql.startswith(op, i)), char)
            i += len(operator)
            tokens.append(Token(PUNCT, operator, start))
    return tokens


def significant(tokens: list[Token]) -> list[Token]:
    return [token for token in tokens if token.significant]


def split_statements(sql: str) -> list[str]:
    """The statements in *sql*, without their terminating ``;``; empty ones dropped.

    A trigger body (``BEGIN ... END``) is not split.
    """
    statements: list[str] = []
    begin = 0
    depth = 0  # CREATE TRIGGER ... BEGIN ... END
    previous: Optional[str] = None
    for token in tokenize(sql):
        if token.kind == WORD:
            word = token.upper
            if word == "BEGIN" and previous not in (None, ";") and depth == 0 and _trigger_open(sql[begin:token.start]):
                depth = 1
            elif word == "END" and depth:
                depth = 0
        if token.kind == PUNCT and token.text == ";" and depth == 0:
            text = sql[begin:token.start]
            if any(t.significant for t in tokenize(text)):
                statements.append(text.strip())
            begin = token.start + 1
        if token.significant:
            previous = token.text if token.kind == PUNCT else token.upper
    tail = sql[begin:]
    if any(t.significant for t in tokenize(tail)):
        statements.append(tail.strip())
    return statements


def _trigger_open(head: str) -> bool:
    words = [t.upper for t in tokenize(head) if t.kind == WORD]
    return len(words) >= 2 and words[0] == "CREATE" and "TRIGGER" in words[1:4]


__all__ = [
    "COMMENT",
    "NUMBER",
    "PARAM",
    "PUNCT",
    "QUOTED",
    "SPACE",
    "STRING",
    "WORD",
    "Token",
    "significant",
    "split_statements",
    "tokenize",
]
