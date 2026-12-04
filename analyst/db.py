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


def _strip_comments(sql: str) -> str:
    """Remove -- and /* */ comments, keeping quoted text intact."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i : j + 1])
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment")
            out.append(" ")
            i = j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _has_inner_semicolon(sql: str) -> bool:
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
        elif c == ";":
            return True
        else:
            i += 1
    return False


def validate_select(sql: str) -> str:
    """Return the comment-free statement or raise ValueError."""
    cleaned = _strip_comments(sql).strip()
    while cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if not cleaned:
        raise ValueError("empty statement")
    if _has_inner_semicolon(cleaned):
        raise ValueError("only a single statement is allowed")
    m = re.match(r"(?is)(explain\s+)?(select|with)\b", cleaned)
    if not m:
        raise ValueError("only SELECT or WITH statements are allowed")
    return cleaned


_NAMED = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


def _bind_named(sql: str) -> str:
    """Convert ``:name`` markers (outside quotes) to psycopg ``%(name)s``."""
    parts = re.split(r"('(?:[^']|'')*'|\"(?:[^\"]|\"\")*\")", sql)
    for k in range(0, len(parts), 2):
        parts[k] = _NAMED.sub(r"%(\1)s", parts[k].replace("%", "%%"))
    for k in range(1, len(parts), 2):
        parts[k] = parts[k].replace("%", "%%")
    return "".join(parts)


def run_select(sql: str, params: dict | None = None, row_cap: int = 200) -> QueryResult:
    """Run one SELECT/WITH statement in a read-only transaction."""
    cleaned = validate_select(sql)
    if "url" not in _state:
        raise RuntimeError("analyst.db.configure() has not been called")
    statement = _bind_named(cleaned)
    with psycopg.connect(_state["url"]) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute(
                pgsql.SQL("SET LOCAL search_path = {}").format(
                    pgsql.Identifier(_state["schema"])
                )
            )
            cur.execute(statement, params or {})
            columns = [d.name for d in cur.description or []]
            fetched = cur.fetchmany(row_cap + 1)
        conn.rollback()
    truncated = len(fetched) > row_cap
    return QueryResult(columns, [tuple(r) for r in fetched[:row_cap]], truncated)


def dict_rows(result: QueryResult) -> list[dict[str, Any]]:
    return [dict(zip(result.columns, row)) for row in result.rows]
