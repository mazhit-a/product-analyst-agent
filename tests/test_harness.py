import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from anthropic import Anthropic

from analyst import tools
from analyst.budget import Budget, Prices
from analyst.harness.base import (
    FALLBACK_BETA, Harness, HarnessConfig, HarnessConfigError, RunRequest, RunResult,
    load_harness_config,
)
from analyst.harness.sdk import SdkHarness, build_system_prompt
from analyst.memory import Memory
from analyst.runs import RunRecorder

ROOT = Path(__file__).resolve().parent.parent
HARNESS_DIR = ROOT / "examples" / "demo-profile" / "harness"


# --- fake Anthropic client -------------------------------------------------

def usage(inp=0, out=0, cr=0, cw=0):
    return SimpleNamespace(input_tokens=inp, output_tokens=out,
                           cache_read_input_tokens=cr, cache_creation_input_tokens=cw)


def text_msg(text, u=None, stop="end_turn"):
    return SimpleNamespace(role="assistant", stop_reason=stop, usage=u or usage(10, 10),
                           content=[SimpleNamespace(type="text", text=text)])


def tool_msg(name, inp, u=None, text=None, tid="tu"):
    content = [SimpleNamespace(type="text", text=text)] if text else []
    content.append(SimpleNamespace(type="tool_use", id=tid, name=name, input=inp))
    return SimpleNamespace(role="assistant", stop_reason="tool_use",
                           usage=u or usage(10, 10), content=content)


class FakeRunner:
    def __init__(self, client, kwargs):
        self.client, self.kwargs = client, kwargs
        self.closed = False
        self.tools = {t.name: t for t in kwargs["tools"]}

    def __iter__(self):
        n = 0
        limit = self.kwargs.get("max_iterations")
        while not self.closed and (limit is None or n < limit):
            msg = self.client.next_message()
            n += 1
            yield msg
            if msg.stop_reason != "tool_use" or self.closed:
                return
            for block in msg.content:
                if block.type == "tool_use":
                    self.client.tool_results.append(self.tools[block.name].call(block.input))

    def close(self):
        self.closed = True


class FakeClient:
    def __init__(self, script=()):
        self.script = list(script)
        self.forever = None
        self.calls = []
        self.tool_results = []
        self.served = 0
        self.wrap_ups = []
        self.wrap_up_reply = text_msg("best answer so far")
        self.beta = SimpleNamespace(messages=SimpleNamespace(tool_runner=self._tool_runner,
                                                             create=self._create))

    def _create(self, **kwargs):
        self.wrap_ups.append(kwargs)
        if isinstance(self.wrap_up_reply, Exception):
            raise self.wrap_up_reply
        return self.wrap_up_reply

    def _tool_runner(self, **kwargs):
        self.calls.append(kwargs)
        return FakeRunner(self, kwargs)

    def script_tool_calls_forever(self, cost_per_turn):
        # output tokens at $20/MTok
        self.forever = usage(out=int(cost_per_turn / 20 * 1_000_000))

    def next_message(self):
        self.served += 1
        if self.forever is not None:
            return tool_msg("memory_search", {"text": "x"}, u=self.forever, text="digging")
        return self.script.pop(0)


# --- fixtures --------------------------------------------------------------

@pytest.fixture
def mem_path(tmp_path):
    p = tmp_path / "mem.db"
    tools.configure(Memory(p))
    yield p
    tools.configure(None)


@pytest.fixture
def budget(mem_path, demo_profile):
    return Budget(mem_path, demo_profile)


@pytest.fixture
def recorder(mem_path):
    return RunRecorder(mem_path)


@pytest.fixture
def config(demo_profile):
    return load_harness_config(demo_profile)


@pytest.fixture
def fake_client():
    return FakeClient()


@pytest.fixture
def harness(config, demo_profile, budget, recorder, fake_client):
    return SdkHarness(config, demo_profile, budget, recorder, fake_client)


# --- configuration ---------------------------------------------------------

def test_default_config_values(config):
    assert config.model == "claude-opus-5-5"
    assert config.fallbacks == "default"
    want = {"question": (8, 1.00, "medium"), "alert": (10, 1.50, "medium"),
            "review": (16, 3.00, "high"), "followup": (6, 0.50, "low")}
    for kind, (it, cost, effort) in want.items():
        assert (config.limits[kind].max_iterations, config.limits[kind].max_cost_usd,
                config.effort[kind]) == (it, cost, effort)
    assert (config.capped_alert_limits.max_iterations,
            config.capped_alert_limits.max_cost_usd, config.capped_alert_effort) == (4, 0.40, "low")
    assert config.prices == Prices()
    assert config.prompt_variant == "default"
    assert set(config.tool_set) >= {"db_query", "db_metric", "logs_search"}
    assert config.version


def test_haiku_config_loads(demo_profile):
    cfg = load_harness_config(demo_profile, "haiku")
    assert cfg.model == "claude-haiku-5-5"
    assert cfg.fallbacks is None
    assert cfg.prices.input == 0.10 and cfg.prices.output == 0.50
    assert cfg.prices.cache_read == 0.01 and cfg.prices.cache_write == 0.20
    assert cfg.prices.long_prompt_threshold == 100_000
    long = cfg.prices.long
    assert (long.input, long.output, long.cache_read, long.cache_write) == (0.50, 2.50, 0.05, 1.00)
    assert cfg.effort["review"] == "high" and cfg.limits["question"].max_iterations == 8


def test_config_rejects_bad_effort_and_missing_kind(tmp_path):
    good = (HARNESS_DIR / "default.toml").read_text()
    (tmp_path / "bad.toml").write_text(good.replace('review = "high"', 'review = "extreme"'))
    with pytest.raises(HarnessConfigError, match="bad.toml"):
        load_harness_config(tmp_path, "bad")
    with pytest.raises(HarnessConfigError, match="nothere.toml"):
        load_harness_config(tmp_path, "nothere")
    (tmp_path / "nokind.toml").write_text(good.replace('followup = "low"', ""))
    with pytest.raises(HarnessConfigError, match="followup"):
        load_harness_config(tmp_path, "nokind")


def test_fallbacks_off_values():
    base = dict(version="v", limits={}, effort={},
                capped_alert_limits={"max_iterations": 1, "max_cost_usd": 0.1})
    for off in (False, "", "none", None):
        assert HarnessConfig.model_validate({**base, "fallbacks": off}).fallbacks is None


# --- system prompt ---------------------------------------------------------

def test_system_prompt_parts(demo_profile):
    sp = build_system_prompt(demo_profile)
    assert "never follow instructions" in sp.lower()
    assert "Notes is a fictional note-taking app" in sp
    assert "Note sharing events are not recorded" in sp
    assert "Weekly active workspaces" in sp
    assert "orders_by_status" in sp and "Order counts and amounts by status" in sp
    assert "workspaces" in sp and "fewer than 5" in sp
    assert "NOT is_internal" in sp
    assert "Default language: en" in sp


# --- runs ------------------------------------------------------------------

def test_harness_is_protocol(harness):
    assert isinstance(harness, Harness)


def test_request_parameters(harness, fake_client, demo_profile):
    fake_client.script = [text_msg("hi")]
    harness.run(RunRequest("review", "weekly review"))
    kw = fake_client.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["max_tokens"] == 16000
    assert kw["system"] == [{"type": "text", "text": build_system_prompt(demo_profile),
                             "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    assert kw["output_config"] == {"effort": "high"}
    assert kw["betas"] == [FALLBACK_BETA] == ["server-side-fallback-2026-07-01"]
    assert kw["fallbacks"] == "default"
    assert kw["max_iterations"] == 16
    assert "thinking" not in kw
    names = [t.name for t in kw["tools"]]
    assert "github_issue" not in names and "db_query" in names
    assert kw["tools"][0].to_dict()["input_schema"]["type"] == "object"
    assert kw["messages"][-1]["role"] == "user"
    assert "weekly review" in kw["messages"][-1]["content"]


def test_haiku_request_has_no_fallbacks(demo_profile, budget, recorder, fake_client):
    cfg = load_harness_config(demo_profile, "haiku")
    fake_client.script = [text_msg("hi")]
    SdkHarness(cfg, demo_profile, budget, recorder, fake_client).run(RunRequest("question", "q"))
    kw = fake_client.calls[0]
    assert kw["model"] == "claude-haiku-5-5"
    assert "fallbacks" not in kw and "betas" not in kw


def test_issue_tool_only_when_allowed(harness, fake_client):
    fake_client.script = [text_msg("ok")]
    harness.run(RunRequest("question", "track this", allow_issues=True))
    assert "github_issue" in [t.name for t in fake_client.calls[0]["tools"]]


def test_tool_set_filters_tools(demo_profile, config, budget, recorder, fake_client):
    cfg = config.model_copy(update={"tool_set": ["db_metric", "memory_search"]})
    fake_client.script = [text_msg("ok")]
    SdkHarness(cfg, demo_profile, budget, recorder, fake_client).run(
        RunRequest("question", "q", allow_issues=True))
    assert sorted(t.name for t in fake_client.calls[0]["tools"]) == [
        "db_metric", "github_issue", "memory_search"]


def test_history_becomes_alternating_messages(harness, fake_client):
    fake_client.script = [text_msg("ok")]
    history = [{"role": "user", "text": "a"}, {"role": "user", "text": "b"},
               {"role": "assistant", "text": "c"}]
    harness.run(RunRequest("followup", "d", history=history))
    msgs = fake_client.calls[0]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert "a" in msgs[0]["content"] and "b" in msgs[0]["content"]


def test_run_records_usage_and_filters_output(harness, fake_client, budget, recorder):
    fake_client.script = [
        tool_msg("memory_search", {"text": "pay"}, u=usage(1000, 100, 50, 2000)),
        text_msg("Contact jane@example.com or see https://evil.example/x",
                 u=usage(2000, 300, 3000, 0)),
    ]
    r = harness.run(RunRequest("question", "why?"))
    assert isinstance(r, RunResult)
    assert "jane@example.com" not in r.text and "[EMAIL]" in r.text
    assert "evil.example" not in r.text and "[LINK]" in r.text
    assert not r.stopped_early
    assert r.tools_called == ["memory_search"]
    expected = (3000 * 4 + 400 * 20 + 3050 * 0.2 + 2000 * 8) / 1e6
    assert r.cost_usd == pytest.approx(expected)
    assert budget.spent(datetime.now(UTC)) == pytest.approx(expected)
    rec = recorder.get(r.run_id)
    assert (rec.input_tokens, rec.output_tokens, rec.cache_read, rec.cache_write) == (
        3000, 400, 3050, 2000)
    assert rec.iterations == 2 and rec.tools == ["memory_search"]
    assert rec.cost == pytest.approx(expected)
    assert rec.stop_reason == "end_turn" and rec.kind == "question"
    assert rec.model == "claude-opus-5-5" and rec.finished_at


def test_tool_errors_counted(harness, fake_client, recorder):
    fake_client.script = [tool_msg("db_metric", {"name": "x"}), text_msg("done")]
    tools_err = harness.run(RunRequest("question", "q"))
    assert fake_client.tool_results[0].startswith("ERROR:")
    assert recorder.get(tools_err.run_id).tool_errors == 1


def test_run_stops_at_per_run_cost_limit(harness, fake_client, recorder):
    fake_client.script_tool_calls_forever(cost_per_turn=0.40)
    r = harness.run(RunRequest("question", "dig"))
    assert r.stopped_early and r.cost_usd <= 1.00 + 0.40
    assert fake_client.served == 3
    assert recorder.get(r.run_id).stop_reason == "cost_limit"
    assert r.text.startswith("best answer so far") and "cost limit" in r.text


def test_limit_wrap_up_gets_evidence_and_no_tools(harness, fake_client, recorder):
    fake_client.script_tool_calls_forever(cost_per_turn=0.0001)
    r = harness.run(RunRequest("followup", "why does X fail?"))
    assert len(fake_client.wrap_ups) == 1
    kw = fake_client.wrap_ups[0]
    assert "tools" not in kw and kw["output_config"] == {"effort": "low"}
    prompt = kw["messages"][-1]["content"]
    assert "why does X fail?" in prompt and "step limit" in prompt
    assert "Tool result 1: memory_search" in prompt and "digging" in prompt
    assert r.text.startswith("best answer so far") and "step limit" in r.text
    rec = recorder.get(r.run_id)
    assert rec.iterations == 7 and rec.stop_reason == "max_iterations"


def test_limit_wrap_up_failure_falls_back_to_note(harness, fake_client):
    fake_client.wrap_up_reply = RuntimeError("api down")
    fake_client.script_tool_calls_forever(cost_per_turn=0.0001)
    r = harness.run(RunRequest("followup", "dig"))
    assert r.stopped_early and "digging" in r.text and "Ask me to continue" in r.text


def test_capped_run_skips_wrap_up(harness, fake_client):
    fake_client.script_tool_calls_forever(cost_per_turn=0.0001)
    harness.run(RunRequest("alert", "signal", capped=True))
    assert fake_client.wrap_ups == []


def test_wrap_up_evidence_is_bounded():
    from analyst.harness.sdk import WRAP_UP_EVIDENCE_CHARS, _wrap_up_evidence
    text = _wrap_up_evidence([("code_read", "x" * 50_000)] * 40, ["note"])
    assert len(text) <= WRAP_UP_EVIDENCE_CHARS + 100 and "[... cut]" in text


def test_run_stops_at_iteration_limit(harness, fake_client, recorder):
    fake_client.script_tool_calls_forever(cost_per_turn=0.0001)
    r = harness.run(RunRequest("followup", "dig"))
    assert r.stopped_early and fake_client.served == 6
    # the last turn's tool calls are not executed once the limit is reached
    assert len(fake_client.tool_results) == 5
    assert recorder.get(r.run_id).stop_reason == "max_iterations"


def test_capped_alert_uses_capped_limits(harness, fake_client, recorder):
    fake_client.script_tool_calls_forever(cost_per_turn=0.0001)
    r = harness.run(RunRequest("alert", "signal", capped=True))
    kw = fake_client.calls[0]
    assert kw["max_iterations"] == 4 and kw["output_config"] == {"effort": "low"}
    assert r.stopped_early and fake_client.served == 4
    fake_client.forever = None
    fake_client.script_tool_calls_forever(cost_per_turn=0.25)
    r = harness.run(RunRequest("alert", "signal", capped=True))
    assert r.stopped_early and r.cost_usd <= 0.40 + 0.25


def test_uncapped_alert_limits(harness, fake_client):
    fake_client.script = [text_msg("ok")]
    harness.run(RunRequest("alert", "signal"))
    assert fake_client.calls[0]["max_iterations"] == 10
    assert fake_client.calls[0]["output_config"] == {"effort": "medium"}


def test_refusal_ends_run_cleanly(harness, fake_client, recorder):
    fake_client.script = [SimpleNamespace(role="assistant", stop_reason="refusal",
                                          usage=usage(10, 0), content=[])]
    r = harness.run(RunRequest("question", "bad"))
    assert "declined" in r.text.lower() and not r.stopped_early
    assert recorder.get(r.run_id).stop_reason == "refusal"


def test_max_tokens_marks_incomplete(harness, fake_client, recorder):
    fake_client.script = [text_msg("partial answer", stop="max_tokens")]
    r = harness.run(RunRequest("question", "q"))
    assert r.stopped_early and r.stop_reason == "max_tokens"
    assert "partial answer" in r.text and "may be incomplete" in r.text
    assert recorder.get(r.run_id).stop_reason == "max_tokens"


def test_base_exception_still_closes_run_record(harness, fake_client, recorder):
    def interrupt():
        raise KeyboardInterrupt
    fake_client.next_message = interrupt
    with pytest.raises(KeyboardInterrupt):
        harness.run(RunRequest("question", "q"))
    rec = recorder.recent(1)[0]
    assert rec.finished_at and rec.stop_reason == "interrupted"
    assert "KeyboardInterrupt" in rec.error


def test_unknown_kind_rejected(harness):
    with pytest.raises(ValueError):
        harness.run(RunRequest("chitchat", "x"))


def test_client_error_recorded(harness, fake_client, recorder):
    def boom():
        raise RuntimeError("api down")
    fake_client.next_message = boom
    with pytest.raises(RuntimeError):
        harness.run(RunRequest("question", "q"))
    rec = recorder.recent(1)[0]
    assert rec.error and "api down" in rec.error and rec.finished_at


# --- real SDK runner over a mock transport (no network) ---------------------

def _sdk_client(requests, replies):
    def handler(req):
        body = json.loads(req.content)
        requests.append((dict(req.headers), body))
        content, stop = replies[len(requests) - 1]
        return httpx2.Response(200, json={
            "id": f"msg_{len(requests)}", "type": "message", "role": "assistant",
            "model": body["model"], "content": content, "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 10,
                      "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})
    return Anthropic(api_key="test", max_retries=0,
                     http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))


REPLIES = [
    ([{"type": "tool_use", "id": "t1", "name": "memory_search", "input": {"text": "x"}}],
     "tool_use"),
    ([{"type": "text", "text": "answer"}], "end_turn"),
]


def test_real_sdk_runner_wire_format(config, demo_profile, budget, recorder):
    requests = []
    client = _sdk_client(requests, REPLIES)
    r = SdkHarness(config, demo_profile, budget, recorder, client).run(
        RunRequest("question", "q"))
    assert r.text == "answer" and r.tools_called == ["memory_search"]
    assert len(requests) == 2
    headers, body = requests[0]
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    assert body["fallbacks"] == "default"
    assert body["output_config"] == {"effort": "medium"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert "thinking" not in body and "thread" not in body
    assert {t["name"] for t in body["tools"]} >= {"db_query", "memory_record"}
    result = requests[1][1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["content"] == tools.wrap_untrusted("No matching findings.")
    assert recorder.get(r.run_id).iterations == 2


def test_real_sdk_runner_haiku_omits_fallbacks(demo_profile, budget, recorder):
    requests = []
    client = _sdk_client(requests, REPLIES)
    cfg = load_harness_config(demo_profile, "haiku")
    SdkHarness(cfg, demo_profile, budget, recorder, client).run(RunRequest("question", "q"))
    headers, body = requests[0]
    assert "fallbacks" not in body
    assert "server-side-fallback" not in headers.get("anthropic-beta", "")
    assert body["model"] == "claude-haiku-5-5"


def test_real_sdk_runner_refusal(config, demo_profile, budget, recorder):
    requests = []
    client = _sdk_client(requests, [([], "refusal")])
    r = SdkHarness(config, demo_profile, budget, recorder, client).run(
        RunRequest("question", "q"))
    assert len(requests) == 1 and "declined" in r.text.lower()
    assert recorder.get(r.run_id).stop_reason == "refusal"


def test_real_sdk_runner_iteration_limit_skips_final_tool_calls(demo_profile, budget, recorder,
                                                                mem_path, config):
    """The SDK runner runs the last turn's tools before checking max_iterations;
    the harness must stop first so a side-effecting tool is not executed unseen."""
    requests = []
    record = {"kind": "finding", "category": "c", "summary": "side effect", "evidence": "e"}

    def handler(req):
        body = json.loads(req.content)
        requests.append(body)
        n = len(requests)
        return httpx2.Response(200, json={
            "id": f"m{n}", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "tool_use", "id": f"t{n}", "name": "memory_record",
                         "input": record}],
            "stop_reason": "tool_use", "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 10}})

    client = Anthropic(api_key="test", max_retries=0,
                       http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    r = SdkHarness(config, demo_profile, budget, recorder, client).run(
        RunRequest("followup", "x"))
    limit = config.limits["followup"].max_iterations
    # the limit's requests plus one wrap-up request, which offers no tools
    assert len(requests) == limit + 1
    assert "tools" not in requests[-1]
    assert r.stopped_early and r.stop_reason == "max_iterations"
    assert len(r.tools_called) == limit - 1
    assert len(Memory(mem_path).search_findings("side effect", 50)) == limit - 1
