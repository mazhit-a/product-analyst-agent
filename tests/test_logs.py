from datetime import datetime, timezone

import pytest

from analyst import logs
from analyst.logs import logs_search

T0 = datetime(2026, 3, 10, 0, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 3, 10, 23, 59, tzinfo=timezone.utc)


@pytest.fixture
def tmp_logs(tmp_path, demo_profile):
    d = tmp_path / "notes-api"
    d.mkdir()
    lines = [f"2026-03-10T10:00:{i:02d}.000000000Z GET /health 503" for i in range(37)]
    lines += ["2026-03-10T11:00:00Z GET /ok 200", "continuation line 503",
              "2026-03-09T23:00:00Z GET /old 503"]
    (d / "2026-03-10.log").write_text("\n".join(lines) + "\n")
    logs.configure(tmp_path, demo_profile)
    return tmp_path


def test_logs_search_rejects_unlisted_container(tmp_logs):
    with pytest.raises(PermissionError):
        logs_search("postgres", T0, T1)


def test_logs_search_concise_collapses_repeats(tmp_logs):
    out = logs_search("notes-api", T0, T1, pattern="503")
    assert "503 x37" in out
    assert "/ok" not in out


def test_logs_search_detailed_and_limit(tmp_logs):
    out = logs_search("notes-api", T0, T1, pattern="503", fmt="detailed", limit=5)
    assert len(out.splitlines()) == 6 and "more not shown" in out


def test_logs_search_filters_time_window(tmp_logs):
    out = logs_search("notes-api", datetime(2026, 3, 10, 10, 30, tzinfo=timezone.utc), T1)
    assert "/ok" in out and "503" not in out.replace("continuation line 503", "")


def test_logs_search_empty(tmp_logs):
    assert logs_search("notes-api", T0, T1, pattern="zzz") == "No matching log lines."


def test_logs_search_concise_shows_time_span(tmp_logs):
    out = logs_search("notes-api", T0, T1, pattern="503")
    assert "503 x37 (10:00:00..10:00:36)" in out


def test_logs_search_rejects_traversal(tmp_logs):
    with pytest.raises(PermissionError):
        logs_search("../etc", T0, T1)
