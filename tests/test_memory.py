from datetime import UTC, date, datetime, timedelta

import pytest

from analyst.memory import Memory

NOW = datetime(2026, 3, 10, 12, tzinfo=UTC)


@pytest.fixture
def memory(tmp_path):
    return Memory(tmp_path / "analyst.db")


def test_alert_cooldown(memory):
    day = timedelta(hours=24)
    assert not memory.seen_alert("fp", day, NOW)
    aid = memory.record_alert("fp", "m1", "summary", NOW)
    assert memory.seen_alert("fp", day, NOW + timedelta(hours=23))
    assert not memory.seen_alert("fp", day, NOW + timedelta(hours=25))
    assert not memory.seen_alert("other", day, NOW)
    a = memory.alert_by_message("m1")
    assert a.id == aid and a.summary == "summary" and a.issue_url is None
    assert memory.alert_by_message("nope") is None
    memory.link_issue(aid, "https://example.test/1")
    assert memory.alert_by_message("m1").issue_url == "https://example.test/1"


def test_findings_search(memory):
    fid = memory.add_finding("funnel", "Signup drop on mobile", "evidence 50%")
    memory.add_finding("revenue", "Other", "nothing")
    assert [f.id for f in memory.search_findings("signup")] == [fid]
    assert memory.search_findings("50%")[0].id == fid
    assert memory.search_findings("zzz") == []
    assert len(memory.search_findings("", limit=1)) == 1


def test_due_recommendations(memory):
    fid = memory.add_finding("k", "s", "e")
    r1 = memory.add_recommendation(fid, "do x", "m", {"days": 7}, "10", date(2026, 3, 10))
    memory.add_recommendation(fid, "do y", "m", {}, "5", date(2026, 3, 20))
    due = memory.due_recommendations(date(2026, 3, 10))
    assert [r.id for r in due] == [r1]
    assert due[0].metric_params == {"days": 7} and due[0].check_on == date(2026, 3, 10)
    memory.close_recommendation(r1, "improved")
    assert memory.due_recommendations(date(2026, 3, 10)) == []
    assert len(memory.due_recommendations(date(2026, 3, 21))) == 1


def test_thread_history_keeps_last_20(memory):
    for i in range(25):
        memory.append_thread("c", "r", "user" if i % 2 == 0 else "assistant", f"t{i}")
    memory.append_thread("c", "other", "user", "x")
    h = memory.thread_history("c", "r")
    assert len(h) == 20
    assert h[0] == {"role": "assistant", "text": "t5"} and h[-1]["text"] == "t24"
    assert len(memory.thread_history("c", "other")) == 1


def test_feedback_and_persistence(tmp_path):
    m = Memory(tmp_path / "analyst.db")
    m.add_feedback("m1", 3, 1)
    m.add_feedback("m1", None, -1)
    Memory(tmp_path / "analyst.db").add_finding("k", "s", "e")  # reopen is safe


def test_meta_roundtrip(tmp_path):
    m = Memory(tmp_path / "analyst.db")
    assert m.get_meta("k") is None
    m.set_meta("k", "a")
    m.set_meta("k", "b")
    assert m.get_meta("k") == "b"


def test_feedback_upserts_per_user(tmp_path):
    m = Memory(tmp_path / "analyst.db")
    m.add_feedback("m1", None, 1, user_id=1)
    m.add_feedback("m1", None, -1, user_id=1)
    m.add_feedback("m1", None, 1, user_id=2)
    m.remove_feedback("m1", 2)
    with m._conn() as c:
        assert [tuple(r) for r in c.execute("SELECT user_id, value FROM feedback_votes")] == [(1, -1)]


def test_old_alerts_table_gains_evidence_column(tmp_path):
    import sqlite3
    from datetime import UTC, datetime
    from analyst.memory import Memory

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT"
                  " NOT NULL, message_id TEXT NOT NULL, summary TEXT NOT NULL, created_at TEXT"
                  " NOT NULL, issue_url TEXT)")
        c.execute("INSERT INTO alerts (fingerprint, message_id, summary, created_at)"
                  " VALUES ('fp', '1', 's', '2026-01-01T00:00:00+00:00')")
    mem = Memory(path)
    assert mem.alert_by_message("1").evidence == ""
    mem.record_alert("fp2", "2", "s2", datetime(2026, 1, 2, tzinfo=UTC), evidence="x=1")
    assert mem.alert_by_message("2").evidence == "x=1"


def test_link_issue_only_once(tmp_path):
    from datetime import UTC, datetime
    from analyst.memory import Memory

    mem = Memory(tmp_path / "m.db")
    aid = mem.record_alert("fp", "1", "s", datetime(2026, 1, 1, tzinfo=UTC))
    assert mem.link_issue(aid, "https://github.com/a/b/issues/1") is True
    assert mem.link_issue(aid, "https://github.com/a/b/issues/2") is False
    assert mem.alert_by_message("1").issue_url.endswith("/issues/1")
