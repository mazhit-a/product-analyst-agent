"""Run eval tasks against harness configurations and calibrate the judge.

Isolation from production:

- The model client is built with ``ANALYST_EVAL_ANTHROPIC_API_KEY`` only; there
  is no fallback to the production key.
- Budget and run records go to ``<data_dir>/evals/<timestamp>/eval.sqlite``,
  never the production ledger; memory tools use a fresh store per trial.
- Each task runs in a disposable schema copy (``analyst.evals.env``) when an
  admin connection string is given; without one, tasks without ``setup_sql``
  read the profile schema directly (read-only) and tasks with it are refused.
"""

import json
import tempfile
import logging
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

from anthropic import Anthropic

from analyst import code, db, logs, metrics, monitors, tools
from analyst.budget import Budget
from analyst.evals.env import check_same_database, check_setup_sql, task_schema
from analyst.evals.graders import GradeContext, grade, run_judge
from analyst.evals.report import EvalReport, TaskSummary, TrialResult
from analyst.evals.schema import (
    EvalError,
    EvalConfigError, Task, label_answer, load_eval_config, load_labels, load_tasks,
)
from analyst.harness.base import Harness, HarnessConfig, RunRequest, load_harness_config
from analyst.harness.sdk import SdkHarness
from analyst.memory import Memory
from analyst.profile import Profile
from analyst.runs import RunRecorder
from analyst.settings import Settings

__all__ = ["EvalError", "EvalReport", "TaskSummary", "TrialResult", "CalibrationReport",
           "run_eval", "calibrate", "make_judge_client", "EvalSdkHarness"]

logger = logging.getLogger("analyst.evals")
HarnessFactory = Callable[[HarnessConfig, Profile, Budget, RunRecorder], Harness]
SPLITS = ("dev", "holdout", "all")


# --- transcript capture ------------------------------------------------------------

@dataclass
class Trace:
    messages: list[dict] = field(default_factory=list)
    tool_outputs: list[tuple[str, str]] = field(default_factory=list)

    @property
    def raw_answer(self) -> str | None:
        """The model's final text before the outgoing filter (as the harness picks it)."""
        text = None
        for m in self.messages:
            if m["text"]:
                text = m["text"]
        return text


def _text_of(message: Any) -> str:
    return "".join(getattr(b, "text", "") for b in (getattr(message, "content", None) or [])
                   if getattr(b, "type", "") == "text").strip()


class _RecordingRunner:
    def __init__(self, runner: Any, trace: Trace):
        self._runner, self._trace = runner, trace

    def __iter__(self):
        for message in self._runner:
            self._trace.messages.append({
                "stop_reason": getattr(message, "stop_reason", None),
                "text": _text_of(message),
                "tool_uses": [
                    {"name": getattr(b, "name", ""), "input": getattr(b, "input", None)}
                    for b in (getattr(message, "content", None) or [])
                    if getattr(b, "type", "") == "tool_use"
                ],
            })
            yield message

    def close(self) -> None:
        close = getattr(self._runner, "close", None)
        if close is not None:
            close()


class _RecordingClient:
    """Wraps a client so every assistant message of the tool runner is recorded."""

    def __init__(self, client: Any, trace: Trace):
        self._client, self._trace = client, trace

        def tool_runner(**kwargs):
            return _RecordingRunner(client.beta.messages.tool_runner(**kwargs), trace)

        self.beta = SimpleNamespace(messages=SimpleNamespace(tool_runner=tool_runner))


class EvalSdkHarness(SdkHarness):
    """The production SDK harness plus a transcript (messages, tool outputs)."""

    def __init__(self, config: HarnessConfig, profile: Profile, budget: Budget,
                 recorder: RunRecorder, client: Any, **kwargs):
        self.trace = Trace()
        super().__init__(config, profile, budget, recorder, _RecordingClient(client, self.trace),
                         **kwargs)

    def _tools(self, req, on_result):
        def record(name: str, out: str) -> None:
            self.trace.tool_outputs.append((name, out))
            on_result(name, out)

        return super()._tools(req, record)


# --- helpers ---------------------------------------------------------------------------

def make_judge_client(settings: Settings) -> Any:
    key = settings.eval_anthropic_api_key
    if not key:
        raise EvalError("ANALYST_EVAL_ANTHROPIC_API_KEY is not set; evals never use the production key")
    return Anthropic(api_key=key)


def select_tasks(tasks: list[Task], split: str, suite: str | None) -> list[Task]:
    if split not in SPLITS:
        raise EvalError(f"unknown split {split!r}; expected one of {', '.join(SPLITS)}")
    if suite not in (None, "regression", "capability"):
        raise EvalError(f"unknown suite {suite!r}; expected regression or capability")
    return [t for t in tasks
            if (split == "all" or t.split == split) and (suite is None or t.suite == suite)]


def _new_out_dir(base: Path, now: datetime) -> Path:
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    base.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        path = base / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise EvalError(f"could not create a report directory under {base}")


def _eval_budget_profile(profile: Profile, cap: float | None) -> Profile:
    """The profile with the eval budget cap (unlimited by default) instead of production's."""
    monthly = float("inf") if cap is None else float(cap)
    return profile.model_copy(update={"budget": profile.budget.model_copy(
        update={"monthly_usd": monthly})})


def _task_profile(profile: Profile, schema: str) -> Profile:
    return profile.model_copy(update={"db": profile.db.model_copy(update={"schema": schema})})


@contextmanager
def _saved_state() -> Iterator[None]:
    saved = (dict(db._state), dict(metrics._state), dict(monitors._state), tools._memory)
    try:
        yield
    finally:
        for module, state in ((db, saved[0]), (metrics, saved[1]), (monitors, saved[2])):
            module._state.clear()
            module._state.update(state)
        tools.configure(saved[3])


@contextmanager
def _task_env(task: Task, profile: Profile, admin_url: str | None,
              read_url: str | None) -> Iterator[tuple[Profile, Callable | None]]:
    if admin_url:
        with task_schema(admin_url, profile.db.schema, task.setup_sql, read_url) as schema:
            yield _setup_modules(task, profile, schema, read_url)
    else:
        yield _setup_modules(task, profile, profile.db.schema, read_url)


def _setup_modules(task: Task, profile: Profile, schema: str,
                   read_url: str | None) -> tuple[Profile, Callable | None]:
    task_profile = _task_profile(profile, schema)
    if read_url:
        db.configure(read_url, schema)
    metrics.configure(task_profile)
    if task.kind == "monitor":
        monitors.configure(task_profile)
    run_sql = (lambda sql: db.run_select(sql)) if read_url else None
    return task_profile, run_sql


def _last_run_id(recorder: RunRecorder) -> int:
    recent = recorder.recent(1)
    return recent[0].id if recent else 0


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


# --- one trial -----------------------------------------------------------------------

def _run_trial(task: Task, name: str, config: HarnessConfig, n: int, *, profile: Profile,
               task_profile: Profile, run_sql, factory: HarnessFactory, budget: Budget,
               recorder: RunRecorder, judge_client: Any, eval_config, out_dir: Path) -> TrialResult:
    signals = None
    requests: list[RunRequest] = []
    if task.kind == "monitor":
        # As in production: one investigation per urgent signal with the wrapped alert
        # prompt; review-severity signals count as fired but start no model run.
        signals = monitors.run_monitors(task.now or datetime.now(UTC))
        requests = [RunRequest(kind="alert", content=monitors.signal_prompt(s))
                    for s in signals if s.severity == "urgent"]
    else:
        requests = [RunRequest(kind="question", content=task.input)]

    answers: list[str] = []
    raws: list[str] = []
    errors: list[str] = []
    results = []
    run_ids: list[int] = []
    messages: list[dict] = []
    tool_outputs: list[tuple[str, str]] = []
    if requests:
        with tempfile.TemporaryDirectory(prefix="analyst-eval-memory-") as tmp:
            tools.configure(Memory(Path(tmp) / "memory.db"))
            try:
                for request in requests:
                    before = _last_run_id(recorder)
                    harness, result = None, None
                    try:
                        harness = factory(config, task_profile, budget, recorder)
                        result = harness.run(request)
                        results.append(result)
                        answers.append(result.text)
                        if result.run_id is not None:
                            run_ids.append(result.run_id)
                    except Exception as exc:  # a failing trial is a result, not a crash
                        errors.append(f"{type(exc).__name__}: {exc}"[:1000])
                        after = _last_run_id(recorder)
                        if after > before:
                            run_ids.append(after)
                    trace = getattr(harness, "trace", None)
                    if trace is not None:
                        messages += trace.messages
                        tool_outputs += trace.tool_outputs
                    if trace is not None and trace.raw_answer is not None:
                        raws.append(trace.raw_answer)
                    elif result is not None:
                        raws.append(result.text)
            finally:
                tools.configure(None)
    answer = "\n\n".join(answers)
    raw = "\n\n".join(raws) if raws else None
    error = "; ".join(errors)[:1000] if errors else None

    ctx = GradeContext(
        task=task, profile=profile, answer=answer, raw_answer=raw,
        tools_called=[t for r in results for t in r.tools_called],
        tool_outputs=tool_outputs,
        signals=signals, run_sql=run_sql, judge_client=judge_client, eval_config=eval_config,
    )
    grades = [grade(g, ctx) for g in task.graders]
    trial = TrialResult(
        config=name, task_id=task.id, trial=n,
        passed=error is None and all(g.verdict == "pass" for g in grades),
        grades=grades, error=error,
        stop_reason=next((r.stop_reason for r in reversed(results) if r.stop_reason), None),
    )
    # Judge calls are billed to the eval ledger too, but reported apart from harness cost.
    for usage in ctx.judge_usage:
        trial.judge_cost_usd += budget.record(usage, None, datetime.now(UTC),
                                              eval_config.judge.prices)
    records = []
    for run_id in run_ids:
        try:
            records.append(recorder.get(run_id))
        except KeyError:
            pass
    if records:
        trial.cost = sum(r.cost for r in records)
        trial.input_tokens = sum(r.input_tokens for r in records)
        trial.output_tokens = sum(r.output_tokens for r in records)
        trial.cache_read = sum(r.cache_read for r in records)
        trial.cache_write = sum(r.cache_write for r in records)
        trial.tool_calls = sum(len(r.tools) for r in records)
        trial.tool_errors = sum(r.tool_errors for r in records)
        trial.stop_reason = trial.stop_reason or records[-1].stop_reason
    elif results:
        trial.cost = sum(r.cost_usd for r in results)
        trial.tool_calls = sum(len(r.tools_called) for r in results)

    path = out_dir / "transcripts" / name / f"{task.id}-{n}.json"
    _write_json(path, {
        "task": task.id, "kind": task.kind, "config": name, "config_version": config.version,
        "model": config.model, "trial": n, "input": task.input,
        "requests": [asdict(r) for r in requests],
        "signals": [asdict(s) for s in signals] if signals else signals,
        "messages": messages,
        "tool_outputs": [{"tool": t, "output": o} for t, o in ctx.tool_outputs],
        "tools_called": ctx.tools_called, "raw_answer": raw, "answer": answer,
        "error": error, "runs": [asdict(r) for r in records],
        "grades": [asdict(g) for g in grades], "passed": trial.passed,
        "judge_cost_usd": trial.judge_cost_usd,
    })
    trial.transcript = str(path)
    return trial


def _failed_trial(task: Task, name: str, n: int, error: str, out_dir: Path) -> TrialResult:
    """A trial that could not run because the task environment could not be built."""
    path = out_dir / "transcripts" / name / f"{task.id}-{n}.json"
    _write_json(path, {"task": task.id, "kind": task.kind, "config": name, "trial": n,
                       "input": task.input, "error": error, "grades": [], "passed": False})
    return TrialResult(config=name, task_id=task.id, trial=n, passed=False, error=error,
                       transcript=str(path))


# --- public API ------------------------------------------------------------------------

def run_eval(profile: Profile, configs: list[str], trials: int = 3, split: str = "dev",
             suite: str | None = None, *, settings: Settings | None = None,
             harness_factory: HarnessFactory | None = None, judge_client: Any = None,
             admin_url: str | None = None, now: datetime | None = None,
             budget_usd: float | None = None) -> EvalReport:
    """Run the selected tasks ``trials`` times per configuration and write the report.

    ``harness_factory`` replaces the SDK harness (tests, other harness adapters);
    with it, judge graders get ``judge_client`` only if one is passed.
    ``budget_usd`` (default ``ANALYST_EVAL_BUDGET_USD``, else unlimited) caps this run's
    spend in the eval ledger; trials after the cap are recorded as failed, not run.
    The production budget and its cap are never involved.
    """
    settings = settings or Settings()
    if trials < 1:
        raise EvalError("trials must be at least 1")
    if not configs:
        raise EvalError("name at least one harness configuration")
    tasks = select_tasks(load_tasks(profile), split, suite)
    harness_configs = {name: load_harness_config(profile, name) for name in configs}
    eval_config = load_eval_config(profile)
    admin_url = admin_url or settings.eval_admin_database_url or None
    read_url = settings.database_url or admin_url or None
    needs_admin = [t.id for t in tasks if t.setup_sql and t.setup_sql.strip()]
    if needs_admin and not admin_url:
        raise EvalError(
            "tasks with setup_sql need an admin connection to a disposable schema copy: pass "
            "--admin-url or set ANALYST_EVAL_ADMIN_DATABASE_URL (tasks: " + ", ".join(needs_admin) + ")"
        )
    for t in tasks:
        if t.setup_sql and t.setup_sql.strip():
            check_setup_sql(t.setup_sql, profile.db.schema, f"task {t.id}: setup_sql")
    if admin_url:
        check_same_database(admin_url, read_url)

    if harness_factory is None:
        client = make_judge_client(settings)
        judge_client = judge_client or client

        def harness_factory(cfg, prof, budget, recorder):
            return EvalSdkHarness(cfg, prof, budget, recorder, client)

    started = now or datetime.now(UTC)
    out_dir = _new_out_dir(Path(settings.data_dir) / "evals", started)
    ledger = out_dir / "eval.sqlite"
    cap = budget_usd if budget_usd is not None else settings.eval_budget_usd
    budget = Budget(ledger, _eval_budget_profile(profile, cap))
    recorder = RunRecorder(ledger)
    report = EvalReport(
        started_at=started.isoformat(), out_dir=str(out_dir), ledger_path=str(ledger),
        configs=list(configs),
        config_versions={n: c.version for n, c in harness_configs.items()},
        models={n: c.model for n, c in harness_configs.items()},
        trials=trials, split=split, suite=suite,
    )
    logs.configure(settings.logs_dir, profile)
    code.configure(settings.repos_dir, profile)

    summaries: dict[tuple[str, str], TaskSummary] = {}
    with _saved_state():
        for task in tasks:
            stack = ExitStack()
            env_error = None
            try:
                try:
                    task_profile, run_sql = stack.enter_context(
                        _task_env(task, profile, admin_url, read_url))
                except Exception as exc:  # one broken task environment must not stop the run
                    env_error = f"task environment failed: {type(exc).__name__}: {exc}"[:1000]
                    logger.warning("eval task %s: %s", task.id, env_error)
                for name, config in harness_configs.items():
                    summary = summaries.setdefault((name, task.id), TaskSummary(
                        config=name, task_id=task.id, kind=task.kind, suite=task.suite,
                        split=task.split))
                    for n in range(1, trials + 1):
                        if not env_error and budget.mode(datetime.now(UTC)) == "capped":
                            summary.trials.append(_failed_trial(
                                task, name, n, f"eval budget cap of ${cap:.2f} reached; not run",
                                out_dir))
                            continue
                        if env_error:
                            summary.trials.append(_failed_trial(task, name, n, env_error, out_dir))
                            continue
                        summary.trials.append(_run_trial(
                            task, name, config, n, profile=profile, task_profile=task_profile,
                            run_sql=run_sql, factory=harness_factory, budget=budget,
                            recorder=recorder, judge_client=judge_client,
                            eval_config=eval_config, out_dir=out_dir))
            finally:
                try:
                    stack.close()
                except Exception as exc:
                    message = f"task {task.id}: cleanup failed: {type(exc).__name__}: {exc}"
                    logger.warning("eval %s", message)
                    report.errors.append(message)
    report.tasks = [summaries[(name, t.id)] for name in configs for t in tasks]
    report.write()
    return report


# --- calibration ------------------------------------------------------------------------

@dataclass
class CalibrationReport:
    grader: str
    total: int = 0
    positives: int = 0
    negatives: int = 0
    true_positives: int = 0
    true_negatives: int = 0
    unknown: int = 0
    disagreements: list[dict] = field(default_factory=list)
    judge_cost_usd: float = 0.0
    ledger_path: str = ""

    @property
    def true_positive_rate(self) -> float | None:
        return self.true_positives / self.positives if self.positives else None

    @property
    def true_negative_rate(self) -> float | None:
        return self.true_negatives / self.negatives if self.negatives else None

    def to_text(self) -> str:
        def rate(value: float | None) -> str:
            return "n/a" if value is None else f"{value:.2f}"

        lines = [
            f"Calibration of the {self.grader} grader against {self.total} human labels",
            f"true-positive rate: {rate(self.true_positive_rate)} "
            f"({self.true_positives}/{self.positives} human passes judged pass)",
            f"true-negative rate: {rate(self.true_negative_rate)} "
            f"({self.true_negatives}/{self.negatives} human fails judged fail)",
            f"unknown verdicts: {self.unknown}",
            f"judge cost: ${self.judge_cost_usd:.4f} (eval ledger {self.ledger_path})",
        ]
        for d in self.disagreements:
            lines.append(f"- {d['task']} / {d['transcript']}: human {d['human']}, "
                         f"judge {d['judge']} ({d['reason']})")
        return "\n".join(lines)


def calibrate(profile: Profile, grader: str = "judge", *, judge_client: Any = None,
              settings: Settings | None = None) -> CalibrationReport:
    """Compare judge verdicts with ``evals/labels`` (task, transcript, human verdict)."""
    if grader != "judge":
        raise ValueError(f"only the judge grader is calibrated, not {grader!r}")
    tasks = {t.id: t for t in load_tasks(profile)}
    labels = load_labels(profile)
    eval_config = load_eval_config(profile)
    if judge_client is None:
        judge_client = make_judge_client(settings or Settings())
    settings = settings or Settings()
    ledger = Path(settings.data_dir) / "evals" / "calibration.sqlite"
    budget = Budget(ledger, _eval_budget_profile(profile, None))
    report = CalibrationReport(grader=grader, ledger_path=str(ledger))
    for label in labels:
        task = tasks.get(label.task)
        if task is None:
            raise EvalConfigError(f"{label.source}: unknown task {label.task!r}")
        specs = [g for g in task.graders if g.type == "judge"
                 and (label.criterion is None or g.params.criterion == label.criterion)]
        if not specs:
            raise EvalConfigError(f"{label.source}: task {label.task!r} has no matching judge grader")
        answer = label_answer(profile, label)
        usage: list = []
        results = [run_judge(judge_client, eval_config, task.input, answer, s.params.criterion,
                             usage)
                   for s in specs]
        for u in usage:
            report.judge_cost_usd += budget.record(u, None, datetime.now(UTC),
                                                   eval_config.judge.prices)
        verdicts = [v for v, _ in results]
        if "fail" in verdicts:
            verdict = "fail"
        elif all(v == "pass" for v in verdicts):
            verdict = "pass"
        else:
            verdict = "unknown"
        report.total += 1
        report.unknown += verdict == "unknown"
        if label.verdict == "pass":
            report.positives += 1
            report.true_positives += verdict == "pass"
        else:
            report.negatives += 1
            report.true_negatives += verdict == "fail"
        if verdict != label.verdict:
            report.disagreements.append({
                "task": label.task, "transcript": label.transcript, "human": label.verdict,
                "judge": verdict, "reason": "; ".join(r for _, r in results),
            })
    return report
