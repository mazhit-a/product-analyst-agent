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
