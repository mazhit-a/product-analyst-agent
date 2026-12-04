# Architecture

The agent is a single Python service. A **profile** (a directory you own) tells it
about your product; the **engine** (this repository) contains no company data.

```
Telegram chat <--> chat adapter --> harness (Claude API tool loop) --> tools
                        ^                  ^                           |
scheduler: monitors, weekly review,        |                           +-- db_query / db_metric   (SELECT-only role, schema of views)
follow-ups, repository refresh, heartbeat -+                           +-- logs_search            (scrubbed files)
                                                                       +-- code_search/read/history (git clones)
memory (SQLite in /data) <-- run records, budget ledger                +-- memory_search / memory_record
outgoing filter ----------> every message and issue                    +-- github_issue           (only in a "track this" run)
```

## Components

| Component | What it does |
| --- | --- |
| Chat adapter | Telegram long polling. Accepts only the configured chats and users; anything else is ignored without a model call. Handles questions, replies to alerts, "track this", `/status`, `/review` (run the weekly review now) and thumbs reactions. Link previews are off. |
| Harness | Builds the system prompt (engine prompt, your `prompt/*.md`, your `metrics.md`) and runs the Anthropic SDK tool loop with per-run-kind iteration and cost limits. Model, effort, prices and tools come from a harness configuration file. |
| Monitor engine | Runs the profile's declarative monitors (named query, condition, severity, fingerprint, cool-down, active hours). It uses no model; only urgent signals are handed to the model to investigate. |
| Scheduler | Monitors every `schedule.monitor_interval_min` minutes, the weekly review, daily follow-ups on earlier recommendations, repository refresh every 6 hours, and the heartbeat. |
| Memory | SQLite (`/data/memory.db`): findings, alerts and de-duplication, recommendations, threads, run records, feedback and the budget ledger. |
| Outgoing filter | A deterministic filter over every message and issue: masks emails, phones, tokens, UUIDs, long hex keys, IPs, non-allowlisted links and your `privacy.extra_patterns`; sensitive groups below their minimum read "fewer than N". |
| Eval runner | Runs your eval tasks against harness configurations with repeated trials; see [evals](evals.md). |
| Host helpers | `host/log_shipper.py` and `host/watchdog.sh` run on the Docker host, outside the container; see [operations](operations.md). |

## Tools

| Tool | Purpose | Limits |
| --- | --- | --- |
| `db_query` | Ad-hoc read SQL over the profile schema | Read-only transaction, 30 s `statement_timeout`, 200 rows per call |
| `db_metric` | Named query from `queries/` (preferred) | Same limits; sensitive-group suppression applied by the engine |
| `logs_search` | Search scrubbed logs by source, window and pattern | Only containers listed in `logs.containers`; line cap |
| `code_search`, `code_read`, `code_history` | Search and read clones; `git log/show/blame` | Path confinement, subcommand allowlist |
| `memory_search`, `memory_record` | Findings and recommendations | Own store; search results are untrusted (findings hold row values) |
| `github_issue` | Create an issue or comment | Exists only in a human "track this" run, with a GitHub token and at least one repository in `github.repos` |

Results from logs, events, code and stored findings are wrapped as untrusted data
before the model sees them. Which tools a configuration offers is its `tool_set`.

## Run kinds

| Kind | Trigger | Output |
| --- | --- | --- |
| `question` | A message in the team chat | Answer with evidence and caveats |
| `alert` | An urgent monitor signal | Investigated alert: severity, evidence with sample sizes, probable cause, numbered actions, a "check again" condition |
| `review` | Weekly (`schedule.review_weekday`, `schedule.review_hour`, `schedule.review_minute`) | Weekly product review |
| `followup` | Daily (`schedule.followup_hour`) | Checks whether earlier recommendations moved their metric |

Each kind has its own effort and limits in the harness configuration.

## What the engine does not do

It does not write or merge code, change anything on the server or database, contact
users, or open issues on its own. It is not a dashboard or an anomaly detector for
small volumes. See [security](security.md) for the boundaries and
[profile reference](profile-reference.md) for what you configure.

## Layout of this repository

| Path | Contents |
| --- | --- |
| `analyst/` | The engine. `analyst/profile_template/` is the starter profile copied by `analyst init`; it ships inside the package. |
| `examples/demo-profile/` | A complete worked profile used by the tests and as a reference |
| `host/` | Log shipper and watchdog for the Docker host |
| `deploy/compose.example.yaml` | Example Compose deployment |
| `Dockerfile` | The engine image |
