import logging
import shutil
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from analyst import db, metrics, monitors
from analyst.monitors import Signal, load_monitors, parse_when, run_monitors
from analyst.profile import ProfileError, load_profile
from db_helpers import load_demo_schema
from pathlib import Path

needs_db = pytest.mark.needs_db
ROOT = Path(__file__).resolve().parent.parent

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
NIGHT = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)


def evaluate(text, row):
    return parse_when(text)(row)


# --- condition evaluator ---------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "__import__('os').system('x')",
        "open('f')",
        "a.b > 1",
        "a[0] > 1",
        "a + 1 > 2",
        "lambda: 1",
        "a > ",
        "a >> 1",
        "(a > 1",
        "a > 1)",
        "a > 1 b",
        "'unterminated",
        "a > 1; b",
        "",
        "a = 1",
        "a > 1 or",
    ],
)
def test_condition_evaluator_rejects_code(text):
    with pytest.raises(ProfileError):
        parse_when(text)


def test_evaluator_semantics():
    row = {"n": 5, "s": "x", "v": None, "f": 2.5}
    assert evaluate("n > 4 and s == 'x'", row)
    assert evaluate("n >= 5 and n <= 5 and n != 6", row)
    assert not evaluate("n < 5", row)
    assert evaluate("not n < 5", row)
    assert evaluate("n < 1 or f > 2", row)
    assert evaluate("(n < 1 or n > 4) and not (s == 'y')", row)
    assert evaluate("s == \"x\"", row)
    assert evaluate("v == None", row)
    assert evaluate("v == null", row)
    assert evaluate("s != None", row)
    assert evaluate("n > -1", row)
    assert evaluate("n", row)
    assert not evaluate("v", row)
    # and binds tighter than or
    assert evaluate("n < 1 and n < 2 or n > 4", row)


def test_evaluator_none_comparison_is_false_not_error():
    assert not evaluate("v > 1", {"v": None})
    assert not evaluate("s > 1", {"s": "x"})


def test_evaluator_unknown_column():
    with pytest.raises(monitors.UnknownColumn):
        evaluate("missing > 1", {"n": 1})


# --- loading -----------------------------------------------------------------

BASE = """
name = "{name}"
metric = "{metric}"
when = "{when}"
severity = "{severity}"
fingerprint = "{fp}"
cooldown = "{cooldown}"
headline = "{headline}"
{extra}
"""


def monitor_toml(name="m", metric="endpoint_failures", when="failures >= 1", severity="urgent",
                 fp="ep:{endpoint}", cooldown="24h", headline="{failures} failures", extra=""):
    return BASE.format(name=name, metric=metric, when=when, severity=severity, fp=fp,
                       cooldown=cooldown, headline=headline, extra=extra)


@pytest.fixture
def make_profile(tmp_path):
    counter = iter(range(1000))

    def build(*files, keep_demo=False):
        dest = tmp_path / f"profile{next(counter)}"
        shutil.copytree(ROOT / "examples" / "demo-profile", dest)
        if not keep_demo:
            for f in (dest / "monitors").glob("*.toml"):
                f.unlink()
        for i, text in enumerate(files):
            (dest / "monitors" / f"t{i}.toml").write_text(text, encoding="utf-8")
        return load_profile(dest)

    return build


def test_demo_monitors_load(demo_profile):
    loaded = load_monitors(demo_profile)
    assert {m.name for m in loaded} == {
        "endpoint_failures", "release_friction", "events_stopped", "orders_stuck",
    }
    ep = next(m for m in loaded if m.name == "endpoint_failures")
    assert ep.cooldown == timedelta(hours=24)
    assert ep.severity == "urgent"


def test_profile_monitor_with_unknown_metric_fails_validation(make_profile):
    profile = make_profile(monitor_toml(metric="nope"))
    with pytest.raises(ProfileError, match="nope"):
        load_monitors(profile)


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"when": "failures >>> 1"}, "when"),
        ({"when": "__import__('os')"}, "when"),
        ({"severity": "loud"}, "severity"),
        ({"cooldown": "soon"}, "cooldown"),
        ({"fp": "{a.b}"}, "fingerprint"),
        ({"headline": "{a[0]}"}, "headline"),
        ({"headline": "{0}"}, "headline"),
        ({"fp": "x:{1}"}, "fingerprint"),
        ({"extra": 'active_hours = "25-30"'}, "active_hours"),
        ({"extra": 'active_hours = "noon"'}, "active_hours"),
        ({"extra": "[params]\nbogus = 1"}, "bogus"),
    ],
)
def test_invalid_monitor_fields_fail_validation(make_profile, kwargs, message):
    with pytest.raises(ProfileError, match=message):
        load_monitors(make_profile(monitor_toml(**kwargs)))


def test_missing_and_unknown_keys_fail_validation(make_profile):
    with pytest.raises(ProfileError, match="metric"):
        load_monitors(make_profile('name = "x"'))
    with pytest.raises(ProfileError, match="surprise"):
        load_monitors(make_profile(monitor_toml(extra='surprise = 1')))
    with pytest.raises(ProfileError, match="invalid TOML"):
        load_monitors(make_profile("name = "))


def test_duplicate_monitor_names_fail(make_profile):
    with pytest.raises(ProfileError, match="duplicate"):
        load_monitors(make_profile(monitor_toml(), monitor_toml()))


# --- running -----------------------------------------------------------------

def result(columns, rows):
    return db.QueryResult(columns, rows)


@pytest.fixture
def fake_metric(monkeypatch):
    calls = []
    state = {"result": result(["endpoint", "status", "failures"], [("/a", "500", 3)])}

    def run_metric(name, **params):
        calls.append((name, params))
        return state["result"]

    monkeypatch.setattr(metrics, "run_metric", run_metric)
    return calls, state


def test_active_hours_suppress(make_profile, fake_metric):
    calls, _ = fake_metric
    profile = make_profile(monitor_toml(extra='active_hours = "06-21"'))
    monitors.configure(profile)
    assert run_monitors(NIGHT) == []
    assert calls == []
    assert len(run_monitors(NOW)) == 1


def test_active_hours_use_profile_timezone(make_profile, fake_metric):
    calls, _ = fake_metric
    profile = make_profile(monitor_toml(extra='active_hours = "06-21"'))
    profile = profile.model_copy(update={"timezone": "Asia/Almaty"})  # UTC+5
    monitors.configure(profile)
    assert len(run_monitors(NIGHT)) == 1  # 06:00 local
    assert run_monitors(datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)) == []  # 22:00 local


def test_signal_fields_and_evidence(make_profile, fake_metric):
    monitors.configure(make_profile(monitor_toml(
        when="failures >= 3", fp="endpoint:{endpoint}:{status}", extra="[params]\ndays = 2")))
    calls, _ = fake_metric
    [sig] = run_monitors(NOW)
    assert isinstance(sig, Signal)
    assert (sig.monitor, sig.severity) == ("m", "urgent")
    assert sig.fingerprint == "endpoint:/a:500"
    assert sig.headline == "3 failures"
    assert sig.cooldown == timedelta(hours=24)
    assert "endpoint=/a" in sig.evidence and "failures=3" in sig.evidence
    assert calls == [("endpoint_failures", {"days": 2})]


def test_non_matching_rows_yield_nothing(make_profile, fake_metric):
    monitors.configure(make_profile(monitor_toml(when="failures >= 10")))
    assert run_monitors(NOW) == []


def test_unknown_column_in_when_never_crashes_and_logs_once(make_profile, fake_metric, caplog):
    monitors.configure(make_profile(monitor_toml(when="ghost > 1")))
    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        assert run_monitors(NOW) == []
        assert run_monitors(NOW + timedelta(minutes=5)) == []
    assert len([r for r in caplog.records if "ghost" in r.getMessage()]) == 1


def test_unknown_column_in_format_skips_row(make_profile, fake_metric, caplog):
    monitors.configure(make_profile(monitor_toml(headline="{ghost}")))
    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        assert run_monitors(NOW) == []
    assert any("ghost" in r.getMessage() for r in caplog.records)


def test_monitor_db_error_posts_nothing(monkeypatch, make_profile, caplog):
    def boom(*a, **k):
        raise psycopg.OperationalError("db down")

    monkeypatch.setattr(db, "run_select", boom)
    profile = make_profile(keep_demo=True)
    monitors.configure(profile)
    metrics.configure(profile)
    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        assert run_monitors(NOW) == []


def test_errors_logged_once_per_hour_per_monitor(monkeypatch, make_profile, caplog):
    def boom(*a, **k):
        raise psycopg.OperationalError("db down")

    profile = make_profile(monitor_toml(name="a"), monitor_toml(name="b"))
    metrics.configure(profile)
    monkeypatch.setattr(db, "run_select", boom)
    monitors.configure(profile)

    def count(name):
        return len([r for r in caplog.records if f"monitor {name} " in r.getMessage()])

    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        run_monitors(NOW)
        run_monitors(NOW + timedelta(minutes=10))
        run_monitors(NOW + timedelta(minutes=59))
        assert (count("a"), count("b")) == (1, 1)
        run_monitors(NOW + timedelta(minutes=61))
        assert (count("a"), count("b")) == (2, 2)


def test_one_failing_monitor_does_not_block_others(monkeypatch, make_profile):
    profile = make_profile(
        monitor_toml(name="bad", metric="orders_by_status", when="orders > 0", fp="o:{status}"),
        monitor_toml(name="good"),
    )
    good = result(["endpoint", "status", "failures"], [("/a", "500", 3)])

    def run_metric(name, **params):
        if name == "orders_by_status":
            raise ValueError("boom")
        return good

    monkeypatch.setattr(metrics, "run_metric", run_metric)
    monitors.configure(profile)
    assert [s.monitor for s in run_monitors(NOW)] == ["good"]


def test_run_monitors_requires_configure(monkeypatch):
    monkeypatch.setattr(monitors, "_state", {})
    with pytest.raises(RuntimeError):
        run_monitors(NOW)


# --- database ------------------------------------------------------------------

@pytest.fixture
def seeded_burst(db_url, demo_profile):
    load_demo_schema(db_url)
    metrics.configure(demo_profile)
    monitors.configure(demo_profile)
    now = datetime.now(timezone.utc)
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("SET search_path = analyst_demo")
        user, internal = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO accounts (account_id, is_internal) VALUES (%s, false), (%s, true)",
                     (user, internal))

        def fail(aid, endpoint, status, n):
            for _ in range(n):
                conn.execute(
                    "INSERT INTO events (event, account_id, properties, occurred_at)"
                    " VALUES ('api_request_failed', %s, %s::jsonb, %s)",
                    (aid, '{"endpoint": "%s", "status": %d}' % (endpoint, status),
                     now - timedelta(hours=1)),
                )

        fail(user, "/api/sync", 404, 4)
        fail(user, "/api/other", 500, 2)
        fail(internal, "/api/internal", 500, 9)


@needs_db
def test_endpoint_burst_signal(seeded_burst):
    sigs = run_monitors(NOW)
    assert [s.fingerprint for s in sigs] == ["endpoint:/api/sync:404"]
    assert "4" in sigs[0].evidence
    assert sigs[0].severity == "urgent"


@needs_db
def test_stuck_orders_signal(db_url, demo_profile):
    load_demo_schema(db_url)
    metrics.configure(demo_profile)
    monitors.configure(demo_profile)
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("SET search_path = analyst_demo")
        aid = uuid.uuid4()
        conn.execute("INSERT INTO accounts (account_id, is_internal) VALUES (%s, false)", (aid,))
        for hours in (100, 80, 60, 1):
            conn.execute(
                "INSERT INTO orders (account_id, amount, status, created_at)"
                " VALUES (%s, 10, 'new', now() - make_interval(hours => %s))", (aid, hours))
    sigs = run_monitors(NOW)
    assert [s.fingerprint for s in sigs] == ["orders_stuck:new"]
    assert "stuck_orders=3" in sigs[0].evidence


def test_wraparound_active_hours(make_profile, fake_metric):
    monitors.configure(make_profile(monitor_toml(extra='active_hours = "21-06"')))
    assert len(run_monitors(datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc))) == 1
    assert len(run_monitors(datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc))) == 1
    assert run_monitors(NOW) == []


def test_bad_format_spec_skips_row_and_other_monitors_still_run(make_profile, fake_metric, caplog):
    profile = make_profile(
        monitor_toml(name="a_bad", headline="{endpoint:d}"),
        monitor_toml(name="b_good"),
    )
    monitors.configure(profile)
    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        sigs = run_monitors(NOW)
    assert [s.monitor for s in sigs] == ["b_good"]
    assert any("bad format" in r.getMessage() for r in caplog.records)


def test_db_error_log_does_not_hide_unknown_column_log(monkeypatch, make_profile, caplog):
    profile = make_profile(monitor_toml(when="ghost > 1"))
    monitors.configure(profile)
    state = {"fail": True}

    def run_metric(name, **params):
        if state["fail"]:
            raise ValueError("boom")
        return result(["endpoint", "status", "failures"], [("/a", "500", 3)])

    monkeypatch.setattr(metrics, "run_metric", run_metric)
    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        run_monitors(NOW)
        state["fail"] = False
        run_monitors(NOW + timedelta(minutes=1))
    messages = [r.getMessage() for r in caplog.records]
    assert any("failed" in m for m in messages) and any("ghost" in m for m in messages)


def test_logged_exception_text_is_scrubbed(monkeypatch, make_profile, caplog):
    monitors.configure(make_profile(monitor_toml()))

    def run_metric(name, **params):
        raise ValueError("connect failed password=hunter2hunter2 user@example.com")

    monkeypatch.setattr(metrics, "run_metric", run_metric)
    with caplog.at_level(logging.WARNING, logger="analyst.monitors"):
        run_monitors(NOW)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "hunter2hunter2" not in text
