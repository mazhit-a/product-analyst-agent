# Profile reference

A profile is a directory, mounted read-only at `ANALYST_PROFILE_DIR` (default
`/profile`). Create one with `analyst init <dir>`; `analyst check-profile` validates
it and names the file and field of every problem. `examples/demo-profile/` is a
complete worked example.

```
profile.toml            settings (below)
prompt/product.md       the product, users, key flows, money source of truth, team roles
prompt/known_gaps.md    tracking gaps, so "users don't do X" is not confused with "we don't track X"
metrics.md              metric definitions
queries/*.sql           named queries
monitors/*.toml         declarative monitors
harness/<name>.toml     harness configurations (model, effort, limits, prices)
evals/                  tasks, calibration labels, judge configuration (see evals.md)
setup/database.sql      views and the read-only role, applied once by `analyst setup-db`
```

Unknown keys are rejected. `prompt_files`, `metrics_md` and `root` are filled from
files and cannot be set in `profile.toml`.

## `profile.toml`

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Product or company name shown to the model |
| `language` | `"en"` | Default reply language; the agent answers in the question's language |
| `timezone` | `"UTC"` | IANA zone for active hours and schedules, e.g. `"Europe/Berlin"` |
| `db.schema` | required | Schema of views the agent reads; the search path is set to it |
| `db.internal_filter` | `"TRUE"` | SQL boolean over your accounts view that keeps real accounts; substituted for `{internal_filter}` in queries |
| `db.extra_internal_ids` | `[]` | Extra internal account ids (as text), bound as `:extra_internal` |
| `privacy.sensitive_groups` | `{}` | Table of `column = minimum size`. In a named query, a numeric result column listed in `-- sensitive:` is blanked in rows below the minimum and flagged `suppressed`, so the answer reads "fewer than N". Every such column must have an entry here. Applies to `db_metric` and monitors; `db_query` is protected by the views you expose instead |
| `privacy.extra_patterns` | `[]` | Regular expressions (Python syntax) masked as `[REDACTED]` in every outgoing message and issue; an invalid expression fails the profile load, naming the field and item |
| `privacy.deny_terms` | `[]` | Accepted and validated, but not applied by the engine today. Use `privacy.extra_patterns` to mask terms |
| `logs.containers` | `[]` | Container names the agent may search; the log shipper must ship at least these |
| `repos[].name` | required | Directory name of the clone under `/repos`; the name the code tools use |
| `repos[].url` | required | Clone URL; `${VAR}` references are expanded from the environment when git runs, so a token stays in the env file (see private repositories in [operations](operations.md#private-repositories)) |
| `github.repos` | `[]` | `owner/repo` values the "track this" issue tool may use; also the only links allowed in output. With no repositories or no `ANALYST_GITHUB_TOKEN`, issue filing is off and "track this" says so |
| `github.default_repo` | `""` | Repository used when a "track this" run does not name one |
| `schedule.monitor_interval_min` | `5` | Minutes between monitor passes (1 or more). Keep it at 60 or less: the heartbeat is written after each pass, and the watchdog and container healthcheck treat a heartbeat older than 60 minutes as silent |
| `schedule.review_weekday` | `0` | Weekday of the weekly review, `0` = Monday through `6` = Sunday |
| `schedule.review_hour` | `9` | Hour (0-23, in `timezone`) of the weekly review |
| `schedule.review_minute` | `0` | Minute (0-59) of the weekly review |
| `schedule.followup_hour` | `10` | Hour (0-23, in `timezone`) of the daily follow-up |
| `schedule.followup_minute` | `0` | Minute (0-59) of the daily follow-up check |
| `budget.monthly_usd` | `100.0` | Monthly model spend cap; see [operations](operations.md#budget) |
| `budget.warn_ratio` | `0.8` | One warning per month when spend first reaches this share of the cap |
| `harness.deployed` | `"default"` | Name of the `harness/<name>.toml` used in production |

The review and follow-up jobs tolerate a late start: a restart or busy worker within
one hour of the scheduled time still runs them.

## `queries/*.sql`

A named query, referenced by monitors and the `db_metric` tool. Header comments:

```sql
-- description: What the query returns (required)
-- params: weeks:int=8, status:str=new
-- sensitive: workspaces
SELECT ... WHERE {internal_filter} AND a.account_id::text <> ALL (CAST(:extra_internal AS text[])) ...
```

Parameters are `name:type[=default]` with type `int`, `float` or `str`, used as
`:name`. `{internal_filter}` and `:extra_internal` are provided by the engine.
Only a single `SELECT` is accepted. Tables are those of `db.schema`.

## `monitors/*.toml`

| Key | Meaning |
| --- | --- |
| `name` | Monitor name |
| `metric` | Query the monitor runs |
| `when` | Condition per result row: comparisons, `and`, `or`, `not`, parentheses, over column names |
| `severity` | `urgent` posts an investigated alert; `review` stores a finding for the weekly review |
| `fingerprint` | De-duplication key, a template over result columns, e.g. `orders_stuck:{status}` |
| `cooldown` | Minimum time between signals with the same fingerprint, e.g. `24h` |
| `headline` | Message template over result columns |
| `active_hours` | Optional `"06-21"` window in `timezone` outside which the monitor stays quiet |
| `[params]` | Values for the query's parameters |

## `harness/<name>.toml`

| Key | Meaning |
| --- | --- |
| `version` | Label stored in every run record; change it whenever the file changes |
| `model` | Model id (default `claude-opus-5-5`) |
| `fallbacks` | `"default"` for the server-side refusal fallback; `false` for models without it (Haiku 5.5 rejects the parameter) |
| `prompt_variant` | Engine prompt variant |
| `tool_set` | Tools offered to the model |
| `[effort]` | `question`, `alert`, `review`, `followup`: `low`, `medium`, `high`, `xhigh` or `max` |
| `[limits.<kind>]` | `max_iterations` and `max_cost_usd` per run kind |
| `capped_alert_effort`, `[capped_alert_limits]` | Reduced depth used while the monthly budget is at its cap |
| `[prices]` | USD per million tokens: `input`, `output`, `cache_read`, `cache_write` (writes at the 1-hour rate); optional `long_prompt_threshold` with a `[prices.long]` tier |

Defaults are the Opus 5.5 prices: input 4.00, output 20.00, cache read 0.20, cache
write 8.00. The demo `sonnet.toml` and `haiku.toml` prices are assumptions: check
them against the provider's pricing page before relying on cost comparisons.

## `setup/database.sql`

Your views and the read-only role; see [getting started](getting-started.md#2-create-the-read-only-role-and-views).
