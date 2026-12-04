from pathlib import Path

import psycopg

from analyst import db

SCHEMA_SQL = Path(__file__).parent / "fixtures" / "demo_schema.sql"


def load_demo_schema(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
    db.configure(url, "analyst_demo")
