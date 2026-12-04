import pytest

from analyst.db import QueryResult, run_select
from db_helpers import load_demo_schema

needs_db = pytest.mark.needs_db


@pytest.fixture
def conn_ready(db_url):
    load_demo_schema(db_url)


def test_run_select_rejects_writes_and_multi_statements():
    for sql in (
        "DELETE FROM accounts",
        "SELECT 1; DROP TABLE x",
        "-- c\nUPDATE x SET a=1",
        "/* c */ INSERT INTO x VALUES (1)",
        "EXPLAIN ANALYZE SELECT 1",
        "",
    ):
        with pytest.raises(ValueError):
            run_select(sql)


@needs_db
def test_run_select_caps_rows(conn_ready):
    r = run_select("SELECT generate_series(1, 500) AS n")
    assert len(r.rows) == 200 and r.truncated


@needs_db
def test_run_select_allows_comments_trailing_semicolon_and_params(conn_ready):
    r = run_select("-- note\nSELECT :a::int + 1 AS n, 'x;y' AS s; ", {"a": 2})
    assert r.rows == [(3, "x;y")] and not r.truncated


@needs_db
def test_run_select_is_read_only_and_uses_schema(conn_ready):
    with pytest.raises(Exception):
        run_select("WITH d AS (DELETE FROM workspaces RETURNING 1) SELECT * FROM d")
    assert run_select("SELECT current_schema() AS s").rows == [("analyst_demo",)]
    assert run_select("SELECT current_setting('statement_timeout') AS t").rows == [("30s",)]


def test_to_text_concise_limits_rows():
    r = QueryResult(["n"], [(i,) for i in range(50)], False)
    concise = r.to_text("concise")
    assert "19" in concise and "20" not in concise.splitlines()[1:-1]
    assert concise.splitlines()[-1].startswith("50 rows")
    assert len(r.to_text("detailed").splitlines()) == 52
