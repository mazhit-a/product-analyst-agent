import pytest

from analyst.runs import RunRecorder


@pytest.fixture
def recorder(tmp_path):
    return RunRecorder(tmp_path / "analyst.db")


def finish(r, rid, **kw):
    args = dict(input_tokens=10, output_tokens=5, cache_read=2, cache_write=1, cost=0.5,
                iterations=3, tools=["a", "b"], tool_errors=1, stop_reason="end_turn")
    args.update(kw)
    r.finish(rid, **args)


def test_run_record_otel_keys(recorder):
    rid = recorder.start("monitor", "v1", "claude-opus-5-5")
    finish(recorder, rid)
    o = recorder.to_otel(rid)
    assert o == {
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.request.model": "claude-opus-5-5",
        "gen_ai.usage.input_tokens": 10,
        "gen_ai.usage.output_tokens": 5,
        "gen_ai.response.finish_reasons": ["end_turn"],
    }


def test_recent_newest_first_and_fields(recorder):
    a = recorder.start("monitor", "v1", "m")
    b = recorder.start("ask", "v1", "m")
    finish(recorder, a)
    finish(recorder, b, error="boom", stop_reason="error")
    recent = recorder.recent(1)
    assert [r.id for r in recent] == [b]
    assert recent[0].error == "boom"
    first = recorder.recent(5)[1]
    assert first.tools == ["a", "b"] and first.cost == 0.5 and first.finished_at
    assert first.cache_read == 2 and first.cache_write == 1 and first.tool_errors == 1
