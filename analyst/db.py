"""Read-only SQL access to the product database."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal

import psycopg
from psycopg import sql as pgsql

_state: dict[str, str] = {}

CONCISE_ROWS = 20


def configure(database_url: str, schema: str) -> None:
    """Set the database URL and the schema placed on the search path."""
    _state["url"] = database_url
    _state["schema"] = schema


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False

    def to_text(self, fmt: Literal["concise", "detailed"] = "concise") -> str:
        shown = self.rows[:CONCISE_ROWS] if fmt == "concise" else self.rows
        lines = [" | ".join(self.columns)]
        lines += [" | ".join("" if v is None else str(v) for v in row) for row in shown]
        total = f"{len(self.rows)} rows"
        if self.truncated:
            total += " (truncated at the row cap)"
        if len(shown) < len(self.rows):
            total += f", showing first {len(shown)}"
        return "\n".join(lines + [total])


_DOLLAR = re.compile(r"\$([A-Za-z_]\w*)?\$")
_IDENT_CHAR = re.compile(r"\w")


def _tokenize(sql: str) -> list[tuple[str, str]]:
    """Split SQL into ("code" | "string" | "comment", text) tokens.

    Understands '' and E'' (backslash escapes) strings, "" identifiers,
    dollar-quoting, -- comments and nested /* */ comments.
    """
    tokens: list[tuple[str, str]] = []
    code_start = i = 0
    n = len(sql)

    def flush(end: int) -> None:
        if end > code_start:
            tokens.append(("code", sql[code_start:end]))

    while i < n:
        c = sql[i]
        if c == "'" or c == '"':
            escapes = (
                c == "'"
                and i > 0
                and sql[i - 1] in "eE"
                and (i < 2 or not _IDENT_CHAR.match(sql[i - 2]))
            )
            j = i + 1
            while True:
                if j >= n:
                    raise ValueError("unterminated quoted text")
                if escapes and sql[j] == "\\":
                    j += 2
                elif sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                    else:
                        break
                else:
                    j += 1
            flush(i)
            tokens.append(("string", sql[i : j + 1]))
            i = code_start = j + 1
        elif c == "$" and (m := _DOLLAR.match(sql, i)) and not (
            i > 0 and _IDENT_CHAR.match(sql[i - 1])
        ):
            j = sql.find(m.group(0), m.end())
            if j < 0:
                raise ValueError("unterminated dollar-quoted text")
            flush(i)
            tokens.append(("string", sql[i : j + len(m.group(0))]))
            i = code_start = j + len(m.group(0))
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            flush(i)
            tokens.append(("comment", sql[i:j]))
            i = code_start = j
        elif sql.startswith("/*", i):
            depth, j = 1, i + 2
            while depth:
                if j >= n:
                    raise ValueError("unterminated comment")
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            flush(i)
            tokens.append(("comment", sql[i:j]))
            i = code_start = j
        else:
            i += 1
    flush(n)
    return tokens


def validate_select(sql: str) -> list[tuple[str, str]]:
    """Return comment-free tokens of a single SELECT/WITH or raise ValueError."""
    tokens = [(k, t if k != "comment" else " ") for k, t in _tokenize(sql)]
    while tokens and (
        (tokens[-1][0] == "code" and not tokens[-1][1].strip(" \t\r\n;"))
        or tokens[-1][0] == "comment"
    ):
        tokens.pop()
    if tokens and tokens[-1][0] == "code":
        tokens[-1] = ("code", tokens[-1][1].rstrip(" \t\r\n;"))
    tokens = [(k, t) for k, t in tokens if t]
    code = "".join(t for k, t in tokens if k == "code")
    if not code.strip() and not any(k == "string" for k, _ in tokens):
        raise ValueError("empty statement")
    if ";" in code:
        raise ValueError("only a single statement is allowed")
    if not re.match(r"(?is)\s*(explain\s+)?(select|with)\b", code):
        raise ValueError("only SELECT or WITH statements are allowed")
    return tokens


_NAMED = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


def _bind_named(tokens: list[tuple[str, str]]) -> str:
    """Convert ``:name`` markers in code to psycopg ``%(name)s``; escape ``%``."""
    out = []
    for kind, text in tokens:
        text = text.replace("%", "%%")
        out.append(_NAMED.sub(r"%(\1)s", text) if kind == "code" else text)
    return "".join(out)


def run_select(sql: str, params: dict | None = None, row_cap: int = 200) -> QueryResult:
    """Run one SELECT/WITH statement in a read-only transaction."""
    tokens = validate_select(sql)
    if "url" not in _state:
        raise RuntimeError("analyst.db.configure() has not been called")
    statement = _bind_named(tokens)
    # Read-only and timeout are also set at connection level so they survive a
    # COMMIT; the server rejects multiple statements because the call is prepared.
    options = "-c default_transaction_read_only=on -c statement_timeout=30000"
    with psycopg.connect(_state["url"], options=options, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute(
                pgsql.SQL("SET LOCAL search_path = {}").format(
                    pgsql.Identifier(_state["schema"])
                )
            )
            cur.execute(statement, params or {}, prepare=True)
            columns = [d.name for d in cur.description or []]
            fetched = cur.fetchmany(row_cap + 1)
        conn.rollback()
    truncated = len(fetched) > row_cap
    return QueryResult(columns, [tuple(r) for r in fetched[:row_cap]], truncated)


def dict_rows(result: QueryResult) -> list[dict[str, Any]]:
    return [dict(zip(result.columns, row)) for row in result.rows]
