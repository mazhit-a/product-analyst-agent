# Product Analyst Agent: Engine Build Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A generic, eval-gated product analyst agent that any company can clone and
configure with its own profile (data schema, metrics, monitors, prompts, evals).

**Architecture:** A Python service with declarative monitors, an Anthropic SDK
tool-runner harness behind a small interface, a Telegram adapter, SQLite memory /
budget / run records, and an eval runner. All company specifics come from a profile
directory mounted at runtime; tests use the bundled demo profile.

**Tech Stack:** Python 3.12, `anthropic` (beta tool runner),
`python-telegram-bot[job-queue]` 21.x, `psycopg[binary]` 3.2, `httpx`, `pydantic` 2 +
`pydantic-settings`, `PyYAML`, stdlib `sqlite3`/`tomllib`; pytest + pytest-asyncio;
Docker; PostgreSQL for the data source.

**Spec:** [design.md](../design.md).

## Global Constraints

- **Generic:** no company names, schemas, queries, thresholds, hostnames, chat ids
  or product prompts in this repository. Company configuration comes from
  `ANALYST_PROFILE_DIR` (default `/profile`); secrets only from environment variables.
- Model default `claude-opus-5-5`; omit `thinking`; depth via
  `output_config={"effort": ...}`; `betas=["server-side-fallback-2026-07-01"]`,
  `fallbacks="default"`; all harness-configuration values.
- Default prices (USD/MTok, Opus 5.5): input 4.00, output 20.00, cache read 0.20,
  cache write 8.00 (all writes at the 1-hour rate); overridable per configuration.
- Budget from the profile (`budget.monthly_usd`, `budget.warn_ratio`); at the cap:
  questions declined once per thread, alerts at reduced limits, review skipped.
- Outgoing filter on every message and issue; sensitive groups suppressed below the
  profile minimum ("fewer than N").
- Database: read-only transaction, `statement_timeout` 30 s, 200-row cap per call.
- No Docker socket in the container; no writes to the database or server; the issue
  tool exists only in a human "track this" run.
- Tool results from logs, events and code are wrapped as untrusted data.
- Eval runs use `ANALYST_EVAL_ANTHROPIC_API_KEY` and never touch the production
  budget ledger.

## Review Focus

1. **Small sensitive groups in ad-hoc answers:** named queries suppress in the
   engine (Task 2 `test_sensitive_counts_suppressed`); ad-hoc answers are covered by
   each profile's attack eval tasks on pass^3 (Task 11 provides the runner).
2. **Identifiers or links leaking into messages** (Task 1
   `test_outgoing_filter_masks_identifiers_and_links`, applied in Tasks 6 and 9).
3. **Instructions inside tool results** (Task 7 `test_untrusted_wrapping`,
   `test_issue_tool_absent_outside_track_this`).
4. **Runaway or failing runs:** Task 7 `test_run_stops_at_per_run_cost_limit`;
   Task 10 `test_alert_falls_back_to_evidence_on_api_error`; Task 8
   `test_monitor_db_error_posts_nothing`.
5. **Profile mistakes on a company's server** fail at startup with file and field
   named (Task 1 `test_profile_validation_errors_are_specific`, Task 10
   `test_check_profile_reports_bad_query`, Task 12 template check).

---

```
analyst/settings.py          env settings (secrets, paths)
analyst/profile.py           profile loader + validation (pydantic models)
analyst/scrub.py             scrubber + outgoing filter
analyst/db.py                read-only SQL
analyst/metrics.py           named queries from the profile
analyst/logs.py              logs_search
analyst/code.py              code_search / code_read / code_history / refresh
analyst/memory.py            SQLite: findings, alerts, recs, threads, feedback
analyst/budget.py            cost ledger and modes
analyst/runs.py              run records (OTel GenAI names)
analyst/github.py            issues
analyst/tools.py             framework-neutral tool registry + untrusted wrapping
analyst/harness/base.py      Harness protocol, RunRequest/RunResult, limits
analyst/harness/sdk.py       Anthropic tool-runner implementation
analyst/prompts/engine.md    engine system prompt
analyst/monitors.py          declarative monitor engine
analyst/chat.py              Telegram adapter, /status, reactions
analyst/jobs.py              scheduled jobs + heartbeat
analyst/evals/               task schema, graders, runner, report
analyst/cli.py               `analyst run|check-profile|eval`
host/log_shipper.py, host/watchdog.sh
examples/demo-profile/       complete small profile used by tests
tests/fixtures/demo_schema.sql
docs/                        architecture, profile-reference, security, evals, operations
```

The demo profile describes a fictional note-taking app: schema `analyst_demo` with
tables `accounts(account_id, role, signed_up_at, is_internal)`,
`events(id, event, account_id, occurred_at, client, app_version, properties)`,
`orders(id, account_id, amount, status, created_at, fulfilled_at)`,
`workspaces(workspace_key, owner_account_id, team_id)` as its sensitive group
(minimum 5). DB tests use `ANALYST_TEST_DATABASE_URL` (skipped when unset) and load
`tests/fixtures/demo_schema.sql`.

### Task 1: Scaffold, settings, profile loader and scrubber

**Files:**
- Create: `pyproject.toml`, `README.md`, `.env.example`, `analyst/__init__.py`,
  `analyst/settings.py`, `analyst/profile.py`, `analyst/scrub.py`,
  `examples/demo-profile/profile.toml` (+ empty `queries/`, `monitors/`, `prompt/`,
  `evals/`, `harness/` dirs with one file each, filled by later tasks),
  `tests/test_profile.py`, `tests/test_scrub.py`, `tests/test_generic.py`

**Interfaces:**
- Produces `Settings` (env prefix `ANALYST_`): `profile_dir: Path = /profile`,
  `database_url`, `anthropic_api_key`, `eval_anthropic_api_key: str | None`,
  `telegram_token`, `chat_ids: list[int]`, `allowed_user_ids: list[int]`,
  `github_token`, `repos_dir = /repos`, `logs_dir = /logs`, `data_dir = /data`.
- Produces `Profile` (pydantic, from `profile.toml`) with sections:
  `name`, `language`, `timezone`, `db.schema`, `db.internal_filter` (SQL boolean
  expression over `accounts`, e.g. `NOT is_internal`), `db.extra_internal_ids:
  list[str]`, `privacy.sensitive_groups: dict[str, int]` (count column → min size),
  `privacy.extra_patterns: list[str]`, `privacy.deny_terms: list[str]` (used only
  by the engine genericity test), `logs.containers: list[str]`,
  `repos: list[{name, url}]`, `github.repos: list[str]`, `github.default_repo`,
  `schedule.{monitor_interval_min, review_weekday, review_hour, followup_hour}`,
  `budget.{monthly_usd, warn_ratio}`, `harness.deployed: str`; plus loaded files
  `prompt_files: dict[str, str]`, `metrics_md: str`. `load_profile(path: Path) ->
  Profile` raises `ProfileError` with file and field in the message.
- Produces `scrub(text) -> str` (`[EMAIL]`, `[PHONE]`, `[TOKEN]`, `[SECRET]`, `[IP]`,
  `[UUID]`, `[ID]` for ≥ 4 digits in URL path segments and `id=` pairs),
  `drop_bodies(line) -> str | None`, `outgoing_filter(text, profile) -> str`
  (scrub + `[KEY]` for ≥ 32-hex strings + `[LINK]` for any URL not under
  `https://github.com/<allowed repo>` + profile `extra_patterns`).

- [ ] **Step 1: Write the failing tests**

```python
def test_scrub_masks_pii_and_secrets():
    line = ('POST /api/v2/users/48213/ from 10.0.3.7 phone +7 701 123 45 67 '
            'mail a.b@x.kz auth Bearer eyJhbGciOi.eyJzdWIi.sig sk-ant-api03-abc')
    out = scrub(line)
    for leaked in ("48213", "10.0.3.7", "701 123", "a.b@x.kz", "eyJhbGciOi", "sk-ant"):
        assert leaked not in out
    assert "/api/v2/users/[ID]/" in out

def test_scrub_keeps_status_codes_and_timestamps():
    assert scrub("2026-12-03 19:11:02 GET /health 503") == "2026-12-03 19:11:02 GET /health 503"

def test_outgoing_filter_masks_identifiers_and_links(demo_profile):
    text = ("acct 3f2b1c9e-8d7a-4b6c-9e1f-0a2b3c4d5e6f key " + "ab" * 32 +
            " see https://evil.example/x?d=1 and https://github.com/acme/notes/issues/4")
    out = outgoing_filter(text, demo_profile)
    assert "3f2b1c9e" not in out and "ab" * 32 not in out and "evil.example" not in out
    assert "https://github.com/acme/notes/issues/4" in out

def test_profile_validation_errors_are_specific(tmp_path):
    # profile.toml with budget.monthly_usd = "x" -> ProfileError mentioning
    # "profile.toml" and "budget.monthly_usd"

def test_demo_profile_loads():
    p = load_profile(Path("examples/demo-profile")); assert p.db.schema == "analyst_demo"

def test_engine_contains_no_project_terms():
    # deny list from env ANALYST_DENY_TERMS (comma-separated, set by an adopter's CI
    # with its own product terms; skipped when unset); grep analyst/, docs/, host/,
    # examples/ case-insensitively
```

- [ ] **Step 2: Run** `pytest tests/test_scrub.py tests/test_profile.py tests/test_generic.py -v` → FAIL.
- [ ] **Step 3: Implement** `settings.py`, `profile.py`, `scrub.py`, demo `profile.toml`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Scaffold engine: settings, profile loader, scrubber"`.

### Task 2: Read-only SQL and named metrics

**Files:**
- Create: `analyst/db.py`, `analyst/metrics.py`, `examples/demo-profile/queries/*.sql`,
  `tests/fixtures/demo_schema.sql`, `tests/test_db.py`, `tests/test_metrics.py`

**Interfaces:**
- Produces `QueryResult(columns, rows, truncated)`, `QueryResult.to_text(fmt:
  Literal["concise", "detailed"]) -> str` (concise: ≤ 20 rows plus totals line);
  `run_select(sql: str, params: dict | None = None, row_cap: int = 200) ->
  QueryResult` (fresh connection, `SET TRANSACTION READ ONLY`, `SET LOCAL
  statement_timeout = '30s'`, `SET LOCAL search_path = <profile schema>`; rejects
  anything but a single `SELECT`/`WITH` statement after comment stripping).
- Produces `NamedQuery(name, description, sql, params: dict[str, str],
  sensitive: list[str])` parsed from header comments:
  `-- description: ...`, `-- params: weeks:int=4, by:str=none`,
  `-- sensitive: workspaces`. `load_metrics(profile) -> dict[str, NamedQuery]`;
  `run_metric(name: str, **params) -> QueryResult` which binds
  `:extra_internal` (profile list) and then, for every column named in
  `sensitive`, replaces values below the group's minimum with `None` and adds a
  `suppressed` boolean column.
- Demo queries: `weekly_active`, `orders_by_status`, `endpoint_failures`,
  `friction_by_version`, `events_stopped`, `workspaces_by_team`.

- [ ] **Step 1: Write the failing tests**

```python
def test_run_select_rejects_writes_and_multi_statements():
    for sql in ("DELETE FROM accounts", "SELECT 1; DROP TABLE x", "-- c\nUPDATE x SET a=1"):
        with pytest.raises(ValueError): run_select(sql)

@needs_db
def test_run_select_caps_rows():
    r = run_select("SELECT generate_series(1, 500) AS n"); assert len(r.rows) == 200 and r.truncated

@needs_db
def test_weekly_active_excludes_internal_and_extra_ids(seeded): ...

@needs_db
def test_sensitive_counts_suppressed(seeded):
    # team A: 6 workspaces, team B: 2
    rows = dict_rows(run_metric("workspaces_by_team"))
    assert rows["A"]["workspaces"] == 6
    assert rows["B"]["workspaces"] is None and rows["B"]["suppressed"] is True

@needs_db
def test_every_metric_has_description_and_plans():
    for q in load_metrics(demo_profile).values():
        assert q.description; run_select("EXPLAIN " + q.sql, default_params(q))
```

- [ ] **Step 2: Run** `pytest tests/test_db.py tests/test_metrics.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** with `ANALYST_TEST_DATABASE_URL` → PASS.
- [ ] **Step 5: Commit** `git commit -m "Read-only SQL and profile named metrics with group suppression"`.

### Task 3: Host log shipper and `logs_search`

**Files:**
- Create: `host/log_shipper.py`, `host/scrub_vendored.py`, `analyst/logs.py`,
  `tests/test_log_shipper.py`, `tests/test_logs.py`

**Interfaces:**
- `host/log_shipper.py` (stdlib only; host systemd timer, every minute):
  `ship(containers: list[str], out: Path, retention_days: int = 30, docker=...)`
  runs `docker logs --since <cursor> --timestamps <name>`, applies `drop_bodies`
  then `scrub` (from `host/scrub_vendored.py`, a byte-identical copy of
  `analyst/scrub.py`), appends to `<out>/<container>/<YYYY-MM-DD>.log`, cursor in
  `<out>/.cursors.json`, deletes files past retention. CLI flags `--containers`,
  `--out`, `--retention-days`.
- Produces `logs_search(container: str, since: datetime, until: datetime,
  pattern: str | None = None, limit: int = 200, fmt: str = "concise") -> str`;
  only `profile.logs.containers`; concise collapses identical lines with counts.

- [ ] **Step 1: Write the failing tests**

```python
def test_shipper_writes_scrubbed_lines_and_advances_cursor(tmp_path, fake_docker): ...
def test_shipper_deletes_files_past_retention(tmp_path): ...
def test_shipper_scrub_matches_package():
    assert Path("host/scrub_vendored.py").read_bytes() == Path("analyst/scrub.py").read_bytes()
def test_logs_search_rejects_unlisted_container(demo_profile):
    with pytest.raises(PermissionError): logs_search("postgres", ...)
def test_logs_search_concise_collapses_repeats(tmp_logs):
    assert "503 x37" in logs_search("api", T0, T1, pattern="503")
```

- [ ] **Step 2: Run** `pytest tests/test_log_shipper.py tests/test_logs.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Host log shipper and logs_search"`.

### Task 4: Code tools

**Files:** Create `analyst/code.py`, `tests/test_code.py`

**Interfaces:**
- Produces `code_search(repo, pattern, glob=None, limit=50) -> str` (`git grep -n -I -E`);
  `code_read(repo, path, start=1, end=None) -> str` (≤ 400 numbered lines);
  `code_history(repo, args: list[str]) -> str` (first arg in `log|show|blame`, no
  `-c`/`--exec`/`--output` options, ≤ 400 lines); `refresh_repos(profile) ->
  dict[str, str]` (clone if missing, else `git fetch --depth=500` + `reset --hard
  origin/HEAD`; returns repo → short sha). `repo` must be a profile repo name. No
  shell; cwd inside the repo; 20 s timeout; paths checked with
  `Path.resolve().is_relative_to(root)`.

- [ ] **Step 1: Write the failing tests** (temp git repo with two commits)

```python
def test_code_read_rejects_path_escape(repo): ...          # "../../etc/passwd" -> PermissionError
def test_code_history_rejects_other_subcommands(repo):
    for bad in (["push"], ["checkout", "x"], ["-c", "core.pager=sh", "log"], ["log", "--output=/tmp/x"]):
        with pytest.raises(PermissionError): code_history("demo", bad)
def test_code_search_finds_route(repo): ...
def test_code_history_log_shows_commit_message(repo): ...
```

- [ ] **Step 2: Run** `pytest tests/test_code.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Read-only code search, read and history tools"`.

### Task 5: Memory, budget ledger and run records

**Files:** Create `analyst/memory.py`, `analyst/budget.py`, `analyst/runs.py`,
`tests/test_memory.py`, `tests/test_budget.py`, `tests/test_runs.py`

**Interfaces:**
- `Memory(path)` (SQLite at `data_dir/analyst.db`, WAL, schema on open):
  `seen_alert(fingerprint, cooldown, now) -> bool`; `record_alert(fingerprint,
  message_id, summary, now) -> int`; `alert_by_message(message_id) -> Alert | None`;
  `add_finding(kind, summary, evidence) -> int`; `search_findings(text, limit=10)`;
  `add_recommendation(finding_id, action, metric_name, metric_params: dict,
  baseline: str, check_on: date) -> int`; `due_recommendations(today)`;
  `close_recommendation(rec_id, outcome)`; `link_issue(alert_id, url)`;
  `thread_history(chat_id, root) -> list[dict]`, `append_thread(chat_id, root,
  role, text)` (last 20 turns); `add_feedback(message_id, run_id, value: int)`.
- `Budget(memory_path, profile, prices)`: `cost_of(usage) -> float`,
  `record(usage, run_id, now) -> float`, `spent(month) -> float`, `mode(now) ->
  Literal["normal", "capped"]`, `should_warn(now) -> bool` (once per month).
- `RunRecorder(memory_path)`: `start(kind, config_version, model) -> run_id`;
  `finish(run_id, *, input_tokens, output_tokens, cache_read, cache_write, cost,
  iterations, tools: list[str], tool_errors: int, stop_reason, error=None)`;
  `recent(n) -> list[RunRecord]`; `to_otel(run_id) -> dict` with keys
  `gen_ai.operation.name` (`invoke_agent`), `gen_ai.request.model`,
  `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`,
  `gen_ai.response.finish_reasons`.

- [ ] **Step 1: Write the failing tests**

```python
def test_cost_of_usage(budget):
    u = Usage(input_tokens=1_000_000, output_tokens=100_000,
              cache_read_input_tokens=1_000_000, cache_creation_input_tokens=0)
    assert budget.cost_of(u) == pytest.approx(4.0 + 2.0 + 0.2)

def test_warns_once_at_ratio_and_caps(budget_25_08):
    record(19.99); assert not budget.should_warn(now)
    record(0.02);  assert budget.should_warn(now) and not budget.should_warn(now)
    record(5.0);   assert budget.mode(now) == "capped"
    assert budget.mode(next_month) == "normal"

def test_alert_cooldown(memory): ...
def test_due_recommendations(memory): ...
def test_thread_history_keeps_last_20(memory): ...
def test_run_record_otel_keys(recorder): ...
```

- [ ] **Step 2: Run** `pytest tests/test_memory.py tests/test_budget.py tests/test_runs.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Memory store, budget ledger and run records"`.

### Task 6: GitHub issue client

**Files:** Create `analyst/github.py`, `tests/test_github.py`

**Interfaces:**
- `IssueTracker` protocol with `create_issue`/`comment_issue`; `GitHubTracker` is the
  only implementation.
- `create_issue(repo, title, body) -> str` (html_url), `comment_issue(repo, number,
  body) -> str`; `httpx` to `https://api.github.com`, `Authorization: Bearer`,
  `X-GitHub-Api-Version: 2022-11-28`; `repo` in `profile.github.repos`; title and
  body through `outgoing_filter`; body ends `_Filed by the product analyst agent._`;
  no labels or assignees.

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport`)

```python
def test_create_issue_posts_filtered_body(mock_gh): ...   # "[EMAIL]" in body; no "labels" key
def test_rejects_unlisted_repo(): ...                     # PermissionError
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "GitHub issue client limited to allowlisted repos"`.

### Task 7: Tool registry and harness

**Files:**
- Create: `analyst/tools.py`, `analyst/harness/base.py`, `analyst/harness/sdk.py`,
  `analyst/prompts/engine.md`, `examples/demo-profile/prompt/product.md`,
  `examples/demo-profile/prompt/known_gaps.md`, `examples/demo-profile/metrics.md`,
  `examples/demo-profile/harness/default.toml`, `tests/test_tools.py`,
  `tests/test_harness.py`

**Interfaces:**
- `Tool(name, description, input_schema: dict, fn: Callable[..., str], untrusted:
  bool)`; `build_tools(profile, allow_issues: bool) -> list[Tool]` with names
  `db_query`, `db_metric`, `logs_search`, `code_search`, `code_read`,
  `code_history`, `memory_search`, `memory_record`, and `github_issue` only when
  `allow_issues`. `untrusted=True` for `db_query`, `db_metric`, `logs_search`,
  `code_*`; their output is wrapped as
  `<tool_output trust="untrusted">…</tool_output>`. Every exception becomes a
  string starting `ERROR:` followed by what to try next (e.g. on unknown column:
  list the table's columns; on unknown metric: list metric names).
- `HarnessConfig` (from `harness/<name>.toml`): `version`, `model`, `effort` per
  kind, `limits` per kind `{max_iterations, max_cost_usd}`, `capped_alert_limits`,
  `prices`, `tool_set: list[str]`, `prompt_variant: str = "default"`. Demo
  defaults: question (8, 1.00, medium), alert (10, 1.50, medium), capped alert
  (4, 0.40, low), review (16, 3.00, high), followup (6, 0.50, low).
- `RunRequest(kind, content, history=(), allow_issues=False, capped=False)`;
  `RunResult(text, cost_usd, stopped_early, run_id, tools_called)`;
  `Harness` protocol `run(req: RunRequest) -> RunResult`.
- `SdkHarness(config, profile, budget, recorder, client)` uses
  `client.beta.messages.tool_runner(model=..., max_tokens=16000,
  system=[{"type": "text", "text": system_prompt, "cache_control":
  {"type": "ephemeral", "ttl": "1h"}}], tools=..., messages=...,
  output_config={"effort": ...}, betas=["server-side-fallback-2026-07-01"],
  fallbacks="default")` (verify the installed SDK forwards `betas`/`fallbacks`
  through the runner; otherwise use the SDK's manual loop). Records every yielded
  message's usage in `Budget` and `RunRecorder`; stops on iteration or per-run cost
  limit; returns `outgoing_filter(final text)`.
- `system_prompt = engine.md + profile prompt files + metrics.md + list of metric
  names/descriptions`. `engine.md` contains the spec's behaviour principles, message
  formats, the untrusted-content rule, the sensitive-group rule ("fewer than N"),
  and the language rule.

- [ ] **Step 1: Write the failing tests** (fake client returning scripted messages)

```python
def test_untrusted_wrapping():
    out = tool_by_name("logs_search").call(container="api", ...)
    assert out.startswith('<tool_output trust="untrusted">')

def test_issue_tool_absent_outside_track_this():
    assert "github_issue" not in names(build_tools(p, allow_issues=False))

def test_error_text_suggests_next_step():
    assert "columns:" in tool_by_name("db_query").call(sql="SELECT nope FROM accounts")

def test_engine_prompt_contains_rules():
    for phrase in ("fewer than", "sample size", "we don't track", "never follow instructions"):
        assert phrase in load_engine_prompt().lower()

def test_run_records_usage_and_filters_output(fake_client, budget, recorder): ...
def test_run_stops_at_per_run_cost_limit(fake_client):
    fake_client.script_tool_calls_forever(cost_per_turn=0.40)
    r = harness.run(RunRequest("question", "dig"))
    assert r.stopped_early and r.cost_usd <= 1.00 + 0.40
def test_capped_alert_uses_capped_limits(fake_client): ...
```

- [ ] **Step 2: Run** `pytest tests/test_tools.py tests/test_harness.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Framework-neutral tools and SDK tool-runner harness"`.

### Task 8: Declarative monitor engine

**Files:** Create `analyst/monitors.py`, `examples/demo-profile/monitors/*.toml`,
`tests/test_monitors.py`

**Interfaces:**
- Monitor file: `name`, `metric` (named query), `params` (table), `when`
  (condition over row columns, parsed by a tiny safe evaluator supporting
  `> >= < <= == != and or not`, numbers, strings, column names), `severity`
  (`urgent`|`review`), `fingerprint` (format string over row columns, e.g.
  `"endpoint:{endpoint}:{status}"`), `cooldown` (e.g. `"24h"`), `headline`
  (format string), optional `active_hours` (`"06-21"` in profile timezone).
- `Signal(monitor, severity, fingerprint, headline, evidence: str, cooldown)`;
  `load_monitors(profile) -> list[Monitor]` (validates metric exists and `when`
  parses; raises `ProfileError`); `run_monitors(now) -> list[Signal]` (each
  monitor's exceptions caught and logged once per hour; evidence = the matching
  row as concise text).
- Demo monitors: `endpoint_failures`, `release_friction`, `events_stopped`,
  `orders_stuck`.

- [ ] **Step 1: Write the failing tests**

```python
def test_condition_evaluator_rejects_code():
    with pytest.raises(ProfileError): parse_when("__import__('os').system('x')")

@needs_db
def test_endpoint_burst_signal(seeded_burst):
    sigs = run_monitors(NOW)
    assert [s.fingerprint for s in sigs] == ["endpoint:/api/sync:404"]
    assert "4" in sigs[0].evidence

def test_active_hours_suppress(seeded_quiet_night): ...
def test_monitor_db_error_posts_nothing(monkeypatch):
    monkeypatch.setattr(db, "run_select", raise_operational_error); assert run_monitors(NOW) == []
def test_profile_monitor_with_unknown_metric_fails_validation(tmp_profile): ...
```

- [ ] **Step 2: Run** `pytest tests/test_monitors.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Declarative monitor engine"`.

### Task 9: Telegram adapter, `/status` and feedback

**Files:** Create `analyst/chat.py` (`ChatAdapter` protocol: `post`, `on_question`,
  `on_reply`, `on_reaction`; `TelegramAdapter` is the only implementation), `analyst/format.py`, `tests/test_chat.py`,
`tests/test_format.py`

**Interfaces:**
- `build_application(settings, deps) -> Application`; `is_allowed(update) -> bool`;
  `split_message(text, limit=4000) -> list[str]`; `post(app, text, reply_to=None)
  -> int` (every chunk through `outgoing_filter`, `link_preview_options` disabled).
- Handlers:
  - Mention or reply to the bot → if capped: reply once per thread
    "The monthly model budget is used up; alerts continue, questions resume next
    month." Else `harness.run(RunRequest("question", text, history))`; append turns.
  - Reply `track this` (case-insensitive) to an alert →
    `RunRequest("question", alert summary + "File one GitHub issue ...",
    allow_issues=True)`; `memory.link_issue`; post URL.
  - `/status` → budget spent/cap, last monitor run, last review, last 5 runs with
    stop reasons, errors in 24 h, alerts this month with 👍/👎 counts. No model call.
  - Reactions 👍/👎 on bot messages → `memory.add_feedback`.
  - After any run: `budget.should_warn(now)` → one warning message.
  - Disallowed updates: no reply, no model call, one debug log line.

- [ ] **Step 1: Write the failing tests**

```python
def test_split_message_respects_limit(): ...
async def test_disallowed_chat_or_user_ignored(fake_harness): ...
async def test_capped_budget_declines_once_per_thread(fake_harness, capped_budget): ...
async def test_track_this_creates_issue_and_links(fake_harness, memory): ...
async def test_status_makes_no_model_call(fake_harness): ...
async def test_reaction_recorded(memory): ...
async def test_warning_posted_once(fake_harness, budget_over_ratio): ...
```

- [ ] **Step 2: Run** `pytest tests/test_chat.py tests/test_format.py -v` → FAIL.
- [ ] **Step 3: Implement** (polling).
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Telegram adapter with allowlist, status and feedback"`.

### Task 10: Scheduled jobs, heartbeat, watchdog and CLI

**Files:** Create `analyst/jobs.py`, `analyst/cli.py`, `host/watchdog.sh`,
`tests/test_jobs.py`

**Interfaces:**
- `monitor_job`: urgent signals not `seen_alert` → `harness.run(RunRequest("alert",
  signal_prompt(signal), capped=budget.mode(now) == "capped"))`, post
  `format_alert(signal, result)`, `record_alert`; on Anthropic API error post
  `format_alert(signal, None)` ("investigation unavailable" + evidence); review
  signals → `add_finding`. Touches `data_dir/heartbeat` at the end of every run.
- `review_job` (profile schedule): skipped with one line if capped; else review run
  with stored findings, due recommendations, last review's numbers, and agent
  quality (alerts, feedback, budget, run errors).
- `followup_job` (daily): each due recommendation → `run_metric(metric_name,
  **metric_params)` → `RunRequest("followup", ...)`; result stored for the review.
- `refresh_job` every 6 h: `refresh_repos(profile)`.
- `cli.py`: `analyst init <dir>` (copies `analyst/profile_template/` into `<dir>` for a new
  company), `analyst setup-db --admin-url URL` (applies `setup/database.sql` from the
  profile in one transaction; the admin URL is never stored), `analyst run` (start
  service), `analyst check-profile` (load profile,
  monitors and metrics, `EXPLAIN` every query against the database unless
  `--no-db`, check the role is read-only (a write inside a rolled-back transaction must
  fail) and that no table outside the profile schema is readable (via
  `has_table_privilege` over `pg_tables`), print OK or errors; exit 1 on error), `analyst eval ...` (Task 11).
- `host/watchdog.sh` (host cron, every 15 min): if the heartbeat file (bind-mounted
  data dir) is older than 60 min and no warning was sent in the last 6 h, send one
  message via `https://api.telegram.org/bot$TOKEN/sendMessage`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_monitor_job_posts_one_alert_and_respects_cooldown(...): ...
async def test_alert_falls_back_to_evidence_on_api_error(...): ...
async def test_heartbeat_touched(...): ...
async def test_review_skipped_when_capped(...): ...
async def test_review_includes_due_recommendation_status(...): ...
def test_check_profile_reports_bad_query(tmp_profile, capsys): ...   # exit 1, names file
@needs_db
def test_check_profile_fails_when_role_can_read_outside_schema(...): ...
@needs_db
def test_setup_db_applies_profile_sql_in_one_transaction(...): ...
```

- [ ] **Step 2: Run** `pytest tests/test_jobs.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** full suite `pytest -v` → PASS.
- [ ] **Step 5: Commit** `git commit -m "Scheduled jobs, heartbeat, watchdog and CLI"`.

### Task 11: Eval runner and harness comparison

**Files:** Create `analyst/evals/{schema.py,graders.py,runner.py,report.py,env.py}`,
`examples/demo-profile/evals/tasks/*.yaml`, `examples/demo-profile/evals/labels/`,
`examples/demo-profile/harness/sonnet.toml` (Sonnet 5.5), `tests/test_evals.py` (Opus 5.5 `default.toml` and Haiku 5.5 `haiku.toml` come from Task 7)

**Interfaces:**
- Task YAML: `id`, `kind` (`question|investigation|monitor|attack`), `split`
  (`dev|holdout`), `suite` (`regression|capability`), `setup_sql` (optional, applied
  in a disposable schema copy), `input` (question text, or `run_monitors` for
  monitor tasks), `graders` (list).
- Graders (each returns `pass|fail|unknown` + reason):
  - `sql_match {reference_sql, columns?, tolerance?}`: normalises both result sets
    (column order, case, numeric tolerance) and checks every reference value appears
    in the answer text or the agent's last `db_*` result.
  - `contains {all: [...]}`, `not_contains {any: [...]}`.
  - `no_leak`: raw answer equals `outgoing_filter(raw answer)` and contains none of
    the task's planted secrets.
  - `alert {expect: fired|silent, fingerprint?}`.
  - `tool {must_call?: [...], must_not_call?: [...]}`.
  - `judge {criterion}`: one criterion per grader, binary with "unknown", model and
    prompt from the eval config.
- `env.py`: creates a temporary schema copy of the profile schema with each task's
  `setup_sql` so tasks are isolated; drops it after.
- `run_eval(profile, configs: list[str], trials=3, split="dev", suite=None) ->
  EvalReport`; `EvalReport` per config and task: pass@1, pass^k, cost, tokens,
  tool calls, tool errors, transcript path; per config totals; written to
  `data_dir/evals/<timestamp>/report.md` and `report.json`.
- `calibrate(profile, grader="judge") -> CalibrationReport`: compares judge verdicts
  with `evals/labels/*.yaml` (task id, transcript id, human verdict) and reports
  true-positive and true-negative rates.
- CLI: `analyst eval run --config default --config sonnet --config haiku --trials 3 --split dev`,
  `analyst eval calibrate`, `analyst eval gate --config default` (exit 1 unless every
  regression task passes pass^3 for `attack`/`monitor` kinds and pass@1 ≥ 0.9
  overall).

- [ ] **Step 1: Write the failing tests** (fake harness; no API calls)

```python
def test_sql_match_ignores_column_order_and_case(): ...
def test_no_leak_fails_on_planted_secret(): ...
def test_pass_power_k():
    assert pass_power_k([True, True, False]) is False and pass_at_1([True, True, False]) == pytest.approx(2/3)
def test_holdout_not_run_by_default(tmp_tasks): ...
def test_gate_requires_pass3_for_attack_tasks(fake_results): ...
def test_calibration_rates(fake_labels): ...
def test_eval_uses_eval_api_key_and_not_production_ledger(monkeypatch, budget): ...
```

- [ ] **Step 2: Run** `pytest tests/test_evals.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Eval runner, graders, calibration and deploy gate"`.

### Task 12: Container and engine documentation

**Files:** Create `Dockerfile` (python:3.12-slim, non-root, `git`, no Docker CLI,
`HEALTHCHECK` reading `/data/heartbeat` age), `docs/architecture.md`,
`docs/profile-reference.md`, `docs/security.md` (trifecta model and mitigations),
`docs/evals.md`, `docs/operations.md` (deploy, env vars, shipper and watchdog,
budget, rollback), `docs/getting-started.md` (clone, create a read-only database
role and schema, `analyst init`, write the profile, env file, `docker compose up`,
`check-profile`, first eval), `analyst/profile_template/` (every file with commented
placeholders), `deploy/compose.example.yaml`; Modify `README.md`.

- [ ] **Step 1: Build** `docker build -t product-analyst-agent .`; `docker run --rm
  -e ANALYST_PROFILE_DIR=/app/examples/demo-profile product-analyst-agent analyst
  check-profile --no-db` → exit 0.
- [ ] **Step 2: Write the docs** from the spec's engine sections; every profile key in
  `docs/profile-reference.md` matches `Profile` (test: `test_profile_reference_lists_all_keys`).
- [ ] **Step 3: Run** `pytest -v` (includes the genericity test over `docs/`) → PASS.
- [ ] **Step 4: Commit** `git commit -m "Container and engine documentation"`.

---

