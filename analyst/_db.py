"""Shared SQLite helpers: one WAL connection per call, UTC timestamps."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


def utc(now: datetime) -> datetime:
    """Return ``now`` as an aware UTC datetime (naive values are taken as UTC)."""
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def iso(now: datetime) -> str:
    return utc(now).isoformat()


@contextmanager
def connect(path: str | Path, schema: str):
    """Open a connection, ensure ``schema`` exists, commit on success, always close."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.executescript(schema)
        with conn:
            yield conn
    finally:
        conn.close()
