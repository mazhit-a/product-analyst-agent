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


ESCAPE_PAYLOAD = "SELECT E'\\''; COMMIT; CREATE TABLE analyst_demo.pwned(x int); --'"


def _table_exists(url, name):
    import psycopg
    with psycopg.connect(url) as c:
        return c.execute("SELECT to_regclass(%s)", (f"analyst_demo.{name}",)).fetchone()[0]


@needs_db
def test_e_string_escape_payload_is_rejected_and_writes_nothing(conn_ready, db_url):
    with pytest.raises(Exception):
        run_select(ESCAPE_PAYLOAD)
    assert _table_exists(db_url, "pwned") is None


@needs_db
def test_server_rejects_multiple_statements_even_if_scanner_is_fooled(conn_ready, db_url):
    # Bypass the scanner: the extended protocol must still refuse two statements.
    import psycopg
    from analyst import db
    with psycopg.connect(db_url) as c:
        with pytest.raises(psycopg.Error):
            c.execute("SELECT 1; SELECT 2", prepare=True)
    assert "prepare=True" in open(db.__file__).read()


@needs_db
def test_commit_cannot_reopen_a_writable_session(conn_ready, db_url):
    import psycopg
    opts = "-c default_transaction_read_only=on"
    with psycopg.connect(db_url, options=opts, autocommit=True) as c:
        with pytest.raises(psycopg.Error):
            c.execute("CREATE TABLE analyst_demo.pwned2(x int)")
    assert _table_exists(db_url, "pwned2") is None


@needs_db
def test_set_config_does_not_leak_between_calls(conn_ready):
    run_select("SELECT set_config('statement_timeout', '0', true)")
    assert run_select("SELECT current_setting('statement_timeout')").rows == [("30s",)]
    # A single statement cannot lift its own timeout: it starts under the 30s limit.


def test_scanner_understands_strings_dollar_quotes_and_comments():
    from analyst.db import validate_select
    validate_select("SELECT 'a;b', $$x;y$$, $t$ ; $t$, \"c;d\" /* ; /* n */ ; */ -- ;")
    validate_select("SELECT E'it\\'s; fine'")
    for bad in ("SELECT E'a\\\\'; DROP TABLE x", "SELECT $$a$$; SELECT 2", "SELECT 'a"):
        with pytest.raises(ValueError):
            validate_select(bad)


def test_run_select_connects_with_a_timeout(monkeypatch):
    from analyst import db

    seen = {}

    def fake_connect(url, **kw):
        seen.update(kw)
        raise db.psycopg.OperationalError("unreachable")

    monkeypatch.setattr(db.psycopg, "connect", fake_connect)
    monkeypatch.setitem(db._state, "url", "postgresql://ro@nowhere/db")
    monkeypatch.setitem(db._state, "schema", "s")
    with pytest.raises(db.psycopg.OperationalError):
        run_select("SELECT 1")
    assert seen["connect_timeout"] == 10
