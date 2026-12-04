"""Disposable schema copies so each eval task runs on its own data.

``task_schema`` copies every table and view of the profile schema into a new
schema ``eval_<random>`` (tables with their defaults, constraints and indexes
but without foreign keys; views materialised as tables), applies the task's
``setup_sql`` there, grants read access to the agent's read-only role, yields
the schema name and drops it afterwards, also when setup or the run fails.

Creating the schema needs write access, which the agent's read-only role does
not have: it uses a separate admin connection string, passed as ``--admin-url``
or ``ANALYST_EVAL_ADMIN_DATABASE_URL`` (see ``analyst eval run --help``). Point
it at a staging or test copy of the database, never at production.
"""

import secrets
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg import sql


def _tables(conn: psycopg.Connection, schema: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm') AND NOT c.relispartition"
        " ORDER BY c.relname",
        (schema,),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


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
        seq = sql.Identifier(target, f"{table}_{column}_seq")
        tbl = sql.Identifier(target, table)
        col = sql.Identifier(column)
        conn.execute(sql.SQL("CREATE SEQUENCE {} OWNED BY {}.{}").format(seq, tbl, col))
        conn.execute(sql.SQL(
            "SELECT setval({seqname}, COALESCE((SELECT max({col}) FROM {tbl}), 0) + 1, false)"
        ).format(seqname=sql.Literal(f'"{target}"."{table}_{column}_seq"'), col=col, tbl=tbl))
        conn.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET DEFAULT nextval({})").format(
            tbl, col, sql.Literal(f'"{target}"."{table}_{column}_seq"')))


def copy_schema(conn: psycopg.Connection, source: str, target: str) -> None:
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(target)))
    for name, kind in _tables(conn, source):
        src, dst = sql.Identifier(source, name), sql.Identifier(target, name)
        if kind in ("r", "p"):
            conn.execute(sql.SQL("CREATE TABLE {} (LIKE {} INCLUDING ALL)").format(dst, src))
            conn.execute(sql.SQL("INSERT INTO {} SELECT * FROM {}").format(dst, src))
            _own_sequences(conn, target, name)
        else:
            conn.execute(sql.SQL("CREATE TABLE {} AS SELECT * FROM {}").format(dst, src))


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
    target = f"eval_{secrets.token_hex(6)}"
    drop = sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(target))
    try:
        with psycopg.connect(admin_url) as conn:
            copy_schema(conn, source_schema, target)
            if setup_sql and setup_sql.strip():
                conn.execute(sql.SQL("SET LOCAL search_path = {}").format(sql.Identifier(target)))
                conn.execute(setup_sql)
            _grant(conn, target, read_url)
        yield target
    finally:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(drop)
