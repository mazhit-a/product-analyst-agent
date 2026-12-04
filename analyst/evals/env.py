"""Disposable schema copies so each eval task runs on its own data.

``task_schema`` copies every table and view of the profile schema into a new
schema ``eval_<random>`` (tables with their defaults, constraints, indexes,
identity and generated columns but without foreign keys; views materialised as
tables), applies the task's ``setup_sql`` there, grants read access to the
agent's read-only role, yields the schema name and drops it afterwards, also
when setup or the run fails.

Creating the schema needs write access, which the agent's read-only role does
not have: it uses a separate admin connection string, passed as ``--admin-url``
or ``ANALYST_EVAL_ADMIN_DATABASE_URL`` (see ``analyst eval run --help``). Point
it at a staging or test copy of the database, never at production. The agent's
read connection (``ANALYST_DATABASE_URL``) must reach the same database on the
same server, or it would not see the copy; ``check_same_database`` enforces it.

``setup_sql`` runs with the session ``search_path`` set to the copy. The checks
in ``check_setup_sql`` are best-effort guards against mistakes, not a sandbox:
task files are trusted operator configuration, run with the admin role. They
refuse transaction control (BEGIN, COMMIT, ROLLBACK, ...), SET/RESET, DO blocks,
EXECUTE, ``set_config`` and schema-qualified relation or function names.
"""

import logging
import re
import secrets
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg import sql

from analyst.db import _tokenize
from analyst.evals.schema import EvalError

logger = logging.getLogger("analyst.evals")

_FORBIDDEN_START = re.compile(
    r"(?is)^\s*(begin|commit|rollback|start\s+transaction|end|abort|savepoint|release"
    r"|prepare\s+transaction|set|reset|discard|do)\b"
)
_IDENT = r"[A-Za-z_][\w$]*"
# schema.table after a relation keyword, or schema.function( anywhere.
_QUALIFIED = re.compile(
    r"(?i)\b(?:from|join|into|update|table|truncate|only|references|on\s+conflict\s+on\s+constraint)"
    r"\s+(" + _IDENT + r")\s*\.\s*" + _IDENT
    + r"|(?<![\w$.])(" + _IDENT + r")\s*\.\s*" + _IDENT + r"\s*\("
)


def check_setup_sql(setup_sql: str, source_schema: str, label: str = "setup_sql") -> None:
    """Raise EvalError if ``setup_sql`` looks like it could leave its schema copy.

    Best-effort: task files are trusted operator configuration; this catches
    mistakes (a COMMIT, a qualified name pointing at the real schema), not attacks.
    """
    try:
        tokens = _tokenize(setup_sql)
    except ValueError as exc:
        raise EvalError(f"{label}: {exc}") from None
    # Keep code and quoted identifiers (unquoted, so "set_config" reads as set_config);
    # blank out comments and string literals.
    code = "".join(
        t if k == "code" else (t[1:-1].replace('""', '"') if k == "string" and t.startswith('"')
                               else (" " if k == "comment" else "''"))
        for k, t in tokens
    )
    for statement in code.split(";"):
        m = _FORBIDDEN_START.match(statement)
        if m:
            raise EvalError(
                f"{label}: {m.group(1).split()[0].upper()} statements are not allowed; setup_sql runs "
                "in one transaction inside the task's schema copy"
            )
    if re.search(r"(?i)\bexecute\b", code):
        raise EvalError(f"{label}: EXECUTE is not allowed in setup_sql")
    if re.search(r"(?i)\bset_config\s*\(", code):
        raise EvalError(f"{label}: set_config() is not allowed in setup_sql")
    m = _QUALIFIED.search(code)
    if m:
        raise EvalError(
            f"{label}: schema-qualified names are not allowed ({m.group(0).strip()!r}); setup_sql "
            f"runs inside the task's copy of {source_schema!r}, use unqualified names"
        )


def _server_identity(url: str) -> tuple:
    """(database, server address, port, cluster system identifier or None)."""
    with psycopg.connect(url, autocommit=True) as conn:
        name, host, port = conn.execute(
            "SELECT current_database(), host(inet_server_addr()), inet_server_port()"
        ).fetchone()
        try:
            system_id = conn.execute(
                "SELECT system_identifier FROM pg_control_system()").fetchone()[0]
        except psycopg.Error:  # not permitted for this role
            system_id = None
    return name, host, port, system_id


def check_same_database(admin_url: str, read_url: str | None) -> None:
    """The agent's read connection must reach the database where the copies are made."""
    if not read_url or read_url == admin_url:
        return
    admin, reader = _server_identity(admin_url), _server_identity(read_url)
    same = admin[0] == reader[0]
    if admin[3] is not None and reader[3] is not None:
        # The cluster identifier settles it, whatever addresses the two URLs use.
        same = same and admin[3] == reader[3]
    else:
        same = same and admin[1:3] == reader[1:3]
    if not same:
        def show(ident: tuple) -> str:
            name, host, port, _ = ident
            return f"database {name!r} on {host or 'local socket'}" + (f":{port}" if port else "")

        raise EvalError(
            "the admin connection and ANALYST_DATABASE_URL reach different databases "
            f"(admin: {show(admin)}; agent: {show(reader)}); the agent would not see the task "
            "schema copies. Point both at the same database (e.g. a staging copy, with the "
            "agent's read-only role there)."
        )


def _tables(conn: psycopg.Connection, schema: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm') AND NOT c.relispartition"
        " ORDER BY c.relname",
        (schema,),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def _columns(conn: psycopg.Connection, schema: str, table: str) -> list[tuple[str, str, str]]:
    """(name, attidentity, attgenerated) of the live columns, in order."""
    return [tuple(r) for r in conn.execute(
        "SELECT a.attname, a.attidentity, a.attgenerated FROM pg_attribute a"
        " JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped"
        " ORDER BY a.attnum",
        (schema, table),
    ).fetchall()]


def _own_sequences(conn: psycopg.Connection, target: str, table: str) -> None:
    """Give serial columns copied by LIKE ... INCLUDING DEFAULTS their own sequence.

    The copied default still calls the source table's sequence; inserts in the
    copy would advance it. Replace it with a sequence in the copy.
    """
    columns = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = %s AND column_default LIKE 'nextval(%%'",
        (target, table),
    ).fetchall()
    for (column,) in columns:
        name = f'"{target}"."{table}_{column}_seq"'
        tbl, col = sql.Identifier(target, table), sql.Identifier(column)
        conn.execute(sql.SQL("CREATE SEQUENCE {} OWNED BY {}.{}").format(
            sql.Identifier(target, f"{table}_{column}_seq"), tbl, col))
        conn.execute(sql.SQL(
            "SELECT setval({}, COALESCE((SELECT max({}) FROM {}), 0) + 1, false)"
        ).format(sql.Literal(name), col, tbl))
        conn.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET DEFAULT nextval({})").format(
            tbl, col, sql.Literal(name)))


def _copy_table(conn: psycopg.Connection, source: str, target: str, name: str) -> None:
    src, dst = sql.Identifier(source, name), sql.Identifier(target, name)
    conn.execute(sql.SQL("CREATE TABLE {} (LIKE {} INCLUDING ALL)").format(dst, src))
    columns = _columns(conn, source, name)
    # Generated columns are recomputed; identity values are copied as they are.
    insertable = [(c, identity) for c, identity, generated in columns if not generated]
    if insertable:
        cols = sql.SQL(", ").join(sql.Identifier(c) for c, _ in insertable)
        overriding = (sql.SQL(" OVERRIDING SYSTEM VALUE")
                      if any(identity for _, identity in insertable) else sql.SQL(""))
        conn.execute(sql.SQL("INSERT INTO {} ({}){} SELECT {} FROM {}").format(
            dst, cols, overriding, cols, src))
    for column, identity in insertable:
        if identity:
            # The copy's identity sequence starts at 1; move it past the copied rows.
            next_value = conn.execute(sql.SQL("SELECT COALESCE(max({}), 0) + 1 FROM {}").format(
                sql.Identifier(column), dst)).fetchone()[0]
            conn.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {} RESTART WITH {}").format(
                dst, sql.Identifier(column), sql.Literal(int(next_value))))
    _own_sequences(conn, target, name)


def copy_schema(conn: psycopg.Connection, source: str, target: str) -> None:
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(target)))
    for name, kind in _tables(conn, source):
        if kind in ("r", "p"):
            _copy_table(conn, source, target, name)
        else:
            conn.execute(sql.SQL("CREATE TABLE {} AS SELECT * FROM {}").format(
                sql.Identifier(target, name), sql.Identifier(source, name)))


def _grant(conn: psycopg.Connection, target: str, read_url: str | None) -> None:
    if not read_url:
        return
    with psycopg.connect(read_url) as reader:
        role = reader.execute("SELECT current_user").fetchone()[0]
    if role == conn.execute("SELECT current_user").fetchone()[0]:
        return
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
        sql.Identifier(target), sql.Identifier(role)))
    conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(
        sql.Identifier(target), sql.Identifier(role)))


@contextmanager
def task_schema(admin_url: str, source_schema: str, setup_sql: str | None = None,
                read_url: str | None = None) -> Iterator[str]:
    """Yield the name of a temporary copy of ``source_schema`` with ``setup_sql`` applied."""
    if setup_sql and setup_sql.strip():
        check_setup_sql(setup_sql, source_schema)
    target = f"eval_{secrets.token_hex(6)}"
    failed = False
    try:
        # The session search_path points at the copy, so unqualified names in
        # setup_sql never reach the source schema.
        with psycopg.connect(admin_url, options=f"-c search_path={target}") as conn:
            copy_schema(conn, source_schema, target)
            if setup_sql and setup_sql.strip():
                conn.execute(setup_sql)
            _grant(conn, target, read_url)
        yield target
    except BaseException:
        failed = True
        raise
    finally:
        try:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(target)))
        except Exception as exc:
            if not failed:
                raise
            # Never mask the original error with a cleanup failure.
            logger.warning("could not drop eval schema %s: %s: %s", target, type(exc).__name__, exc)
