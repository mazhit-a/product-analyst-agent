import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from analyst import metrics
from analyst.db import dict_rows, run_select
from analyst.metrics import load_metrics, run_metric
from db_helpers import load_demo_schema

needs_db = pytest.mark.needs_db

EXTRA = uuid.UUID("00000000-0000-0000-0000-000000000001")


def default_params(q):
    return metrics.default_params(q)


@pytest.fixture
def seeded(db_url, demo_profile):
    load_demo_schema(db_url)
    metrics.configure(demo_profile)
    now = datetime.now(timezone.utc)
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("SET search_path = analyst_demo")

        def account(internal=False, aid=None):
            aid = aid or uuid.uuid4()
            conn.execute(
                "INSERT INTO accounts (account_id, is_internal) VALUES (%s, %s)", (aid, internal)
            )
            return aid

        def event(aid, name, version=None, props="{}", at=None):
            conn.execute(
                "INSERT INTO events (event, account_id, app_version, properties, occurred_at)"
                " VALUES (%s, %s, %s, %s::jsonb, %s)",
                (name, aid, version, props, at or now),
            )

        a = [account() for _ in range(6)]
        b = [account() for _ in range(2)]
        internal = account(internal=True)
        extra = account(aid=EXTRA)
        users = a + b
        for n, w in enumerate(users):
            conn.execute(
                "INSERT INTO workspaces (workspace_key, owner_account_id, team_id)"
                " VALUES (%s, %s, %s)", (f"ws{n}", w, "A" if n < 6 else "B"),
            )
        conn.execute(
            "INSERT INTO workspaces (workspace_key, owner_account_id, team_id)"
            " VALUES ('wsi', %s, 'A'), ('wse', %s, 'A')", (internal, extra),
        )
        for w in users + [internal, extra]:
            event(w, "note_edited", at=now - timedelta(days=1))
        for w, st in zip(users, ["paid", "paid", "failed", "paid", "new", "new", "paid", "failed"]):
            conn.execute(
                "INSERT INTO orders (account_id, amount, status) VALUES (%s, 10, %s)", (w, st)
            )
        conn.execute(
            "INSERT INTO orders (account_id, amount, status) VALUES (%s, 10, 'paid')", (internal,)
        )
        for code in (500, 502, 500):
            event(a[0], "api_request_failed",
                  props='{"endpoint": "/save", "status": %d}' % code)
        event(internal, "api_request_failed", props='{"endpoint": "/save", "status": 500}')
        for ver, name in (("1.0", "friction"), ("1.0", "tap"), ("1.1", "tap")):
            event(a[0], name, version=ver)
        event(a[0], "old_event", version="1.0", at=now - timedelta(days=3))
    return users


@needs_db
def test_weekly_active_excludes_internal_and_extra_ids(seeded):
    rows = dict_rows(run_metric("weekly_active", weeks=2))
    assert sum(r["active_accounts"] for r in rows) == 8


@needs_db
def test_orders_exclude_internal(seeded):
    rows = {r["status"]: r["orders"] for r in dict_rows(run_metric("orders_by_status"))}
    assert rows == {"paid": 4, "failed": 2, "new": 2}


@needs_db
def test_failures_friction_and_stopped(seeded):
    f = dict_rows(run_metric("endpoint_failures"))
    assert [(r["endpoint"], r["status"], r["failures"]) for r in f] == [
        ("/save", "500", 2), ("/save", "502", 1)]
    fr = {r["app_version"]: r["friction_pct"] for r in dict_rows(run_metric("friction_by_version"))}
    assert float(fr["1.0"]) == pytest.approx(33.3, abs=0.1) and float(fr["1.1"]) == 0
    stopped = [r["event"] for r in dict_rows(run_metric("events_stopped", hours=36))]
    assert stopped == ["old_event"]


@needs_db
def test_sensitive_counts_suppressed(seeded):
    rows = {r["team"]: r for r in dict_rows(run_metric("workspaces_by_team"))}
    assert rows["A"]["workspaces"] == 6 and rows["A"]["suppressed"] is False
    assert rows["B"]["workspaces"] is None and rows["B"]["suppressed"] is True


@needs_db
def test_params_are_typed_and_validated(seeded):
    with pytest.raises(ValueError):
        run_metric("weekly_active", weeks="many")
    with pytest.raises(ValueError):
        run_metric("weekly_active", bogus=1)
    with pytest.raises(ValueError):
        run_metric("nope")


def test_suppression_ignores_null_and_non_numeric(demo_profile):
    from analyst.db import QueryResult
    from analyst.metrics import NamedQuery, _suppress

    q = NamedQuery("x", "d", "", sensitive=["workspaces"])
    r = _suppress(QueryResult(["workspaces"], [(None,), ("n/a",), (9,), (3,)]), q, demo_profile)
    assert r.rows == [(None, False), ("n/a", False), (9, False), (None, True)]


@needs_db
def test_every_metric_has_description_and_plans(seeded, demo_profile):
    qs = load_metrics(demo_profile)
    assert set(qs) == {
        "weekly_active", "orders_by_status", "endpoint_failures",
        "friction_by_version", "events_stopped", "workspaces_by_team", "stuck_orders",
    }
    for q in qs.values():
        assert q.description
        run_select("EXPLAIN " + q.sql, default_params(q))


def test_header_parsing(demo_profile):
    qs = load_metrics(demo_profile)
    assert qs["weekly_active"].params == {"weeks": "int=4"}
    assert qs["workspaces_by_team"].sensitive == ["workspaces"]
