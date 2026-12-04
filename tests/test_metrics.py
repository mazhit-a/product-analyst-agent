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
    ws = []
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("SET search_path = analyst_demo")

        def add(team, internal=False, wid=None):
            wid = wid or uuid.uuid4()
            conn.execute(
                "INSERT INTO workspaces (id, team, is_internal) VALUES (%s, %s, %s)",
                (wid, team, internal),
            )
            return wid

        a = [add("A") for _ in range(6)]
        b = [add("B") for _ in range(2)]
        internal = add("A", internal=True)
        extra = add("A", wid=EXTRA)
        ws = a + b
        for w in ws + [internal, extra]:
            conn.execute(
                "INSERT INTO notes (workspace_id, edited_at) VALUES (%s, %s)",
                (w, now - timedelta(days=1)),
            )
        for w, st in zip(ws, ["paid", "paid", "failed", "paid", "new", "new", "paid", "failed"]):
            conn.execute("INSERT INTO orders (workspace_id, status) VALUES (%s, %s)", (w, st))
        conn.execute("INSERT INTO orders (workspace_id, status) VALUES (%s, 'paid')", (internal,))
        for code in (200, 200, 500, 502):
            conn.execute(
                "INSERT INTO api_requests (workspace_id, endpoint, status_code) VALUES (%s, '/save', %s)",
                (a[0], code),
            )
        for ver, kind in (("1.0", "friction"), ("1.0", "ok"), ("1.1", "ok")):
            conn.execute(
                "INSERT INTO ui_events (workspace_id, name, kind, app_version) VALUES (%s, 'tap', %s, %s)",
                (a[0], kind, ver),
            )
        conn.execute(
            "INSERT INTO ui_events (workspace_id, name, app_version, created_at) VALUES (%s, 'old_event', '1.0', %s)",
            (a[0], now - timedelta(days=3)),
        )
    return ws


@needs_db
def test_weekly_active_excludes_internal_and_extra_ids(seeded):
    rows = dict_rows(run_metric("weekly_active", weeks=2))
    assert sum(r["active_workspaces"] for r in rows) == 8


@needs_db
def test_orders_exclude_internal(seeded):
    rows = {r["status"]: r["orders"] for r in dict_rows(run_metric("orders_by_status"))}
    assert rows == {"paid": 4, "failed": 2, "new": 2}


@needs_db
def test_failures_friction_and_stopped(seeded):
    f = dict_rows(run_metric("endpoint_failures"))
    assert f[0]["endpoint"] == "/save" and f[0]["failures"] == 2 and f[0]["requests"] == 4
    fr = {r["app_version"]: r["friction_pct"] for r in dict_rows(run_metric("friction_by_version"))}
    assert float(fr["1.0"]) == pytest.approx(33.3, abs=0.1) and float(fr["1.1"]) == 0
    stopped = [r["name"] for r in dict_rows(run_metric("events_stopped", hours=24))]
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


@needs_db
def test_every_metric_has_description_and_plans(seeded, demo_profile):
    qs = load_metrics(demo_profile)
    assert set(qs) == {
        "weekly_active", "orders_by_status", "endpoint_failures",
        "friction_by_version", "events_stopped", "workspaces_by_team",
    }
    for q in qs.values():
        assert q.description
        run_select("EXPLAIN " + q.sql, default_params(q))


def test_header_parsing(demo_profile):
    qs = load_metrics(demo_profile)
    assert qs["weekly_active"].params == {"weeks": "int=4"}
    assert qs["workspaces_by_team"].sensitive == ["workspaces"]
