# Operations

## Deploy

1. Build the image from the repository root: `docker build -t product-analyst-agent .`
2. Put secrets in an env file readable only by the deploying user, for example
   `/etc/analyst/analyst.env` (mode 600). Never put them in the profile or Git.
3. Copy `deploy/compose.example.yaml`, adjust the mounts and run
   `docker compose --env-file /etc/analyst/analyst.env -f compose.yaml up -d`.
4. Install the host helpers (below).
5. `docker compose exec analyst analyst check-profile` must exit 0.

The container needs outbound HTTPS (Telegram, the Anthropic API, GitHub) and a route
to your database. It publishes no ports and has no Docker socket. Startup runs the
static profile checks and refuses to start on a broken profile, naming file and field.
Problems in `evals/` files and database role problems (it can write, or read outside
the profile schema) are logged as warnings at startup without stopping the service;
`check-profile` treats them as errors.
Bot polling is started with the update types it needs, including message reactions.
Telegram delivers reactions in groups only to bots that are **chat administrators**,
so make the bot an administrator (no extra rights needed) or thumbs feedback is never
counted. Updates are handled concurrently, so a long model run does not hold up
`/status` or other questions.

Bind-mounted `/data` and `/repos` must be writable by the container user (uid 10001);
Docker creates missing host directories owned by root, which breaks `memory.db`, the
heartbeat and clones (and makes the healthcheck fail):

```sh
sudo mkdir -p /srv/analyst/data /srv/analyst/repos
sudo chown -R 10001:10001 /srv/analyst/data /srv/analyst/repos
```

Alternatively set `user: "<uid>:<gid>"` on the service to match the directories' owner.

Mounts: the profile read-only at `/profile`; `/data` (writable: `memory.db`, the
`heartbeat` file, eval runs); `/repos` (clones); `/logs` read-only (shipped logs).

## Environment variables

Read from the process environment (or an `.env` file in the working directory).

| Variable | Default | Purpose |
| --- | --- | --- |
| `ANALYST_PROFILE_DIR` | `/profile` | Profile directory |
| `ANALYST_DATABASE_URL` | none (required) | Connection string of the **SELECT-only** role |
| `ANALYST_ANTHROPIC_API_KEY` | none (required) | Production model key |
| `ANALYST_TELEGRAM_TOKEN` | none (required) | Bot token from BotFather |
| `ANALYST_CHAT_IDS` | none (required) | Team chat id(s), comma separated; the first one receives posts |
| `ANALYST_ALLOWED_USER_IDS` | none (required) | User ids allowed to talk to the agent, comma separated, or `*` for every member of the chats in `ANALYST_CHAT_IDS` (anyone added to those chats can then query the data and spend the budget) |
| `ANALYST_ALLOW_ANY_USER` | `false` | Set automatically by `ANALYST_ALLOWED_USER_IDS=*`; `true` has the same effect |
| `ANALYST_GITHUB_TOKEN` | empty | Fine-grained token for issues on `github.repos` (issues: read and write only) |
| `ANALYST_REPOS_DIR` | `/repos` | Repository clones |
| `ANALYST_LOGS_DIR` | `/logs` | Scrubbed logs written by the host shipper |
| `ANALYST_DATA_DIR` | `/data` | State directory |
| `ANALYST_EVAL_ANTHROPIC_API_KEY` | none | Separate key used only by `analyst eval` |
| `ANALYST_EVAL_ADMIN_DATABASE_URL` | empty | Admin connection for eval schema copies; same database as the read URL |
| `ANALYST_EVAL_BUDGET_USD` | unlimited | Spend cap for one eval run |

The host watchdog reads `ANALYST_TELEGRAM_TOKEN`, `ANALYST_CHAT_IDS` and
`ANALYST_DATA_DIR` (the host path of `/data`) from the env file given with
`--env-file`, or from its own environment.

## Budget

`budget.monthly_usd` and `budget.warn_ratio` come from the profile; spend is recorded
in `memory.db` per calendar month from token usage and the configuration's prices.

- At `warn_ratio` of the cap the agent posts one warning for that month.
- At the cap: questions are declined once per thread (alerts continue; questions
  resume next month); alerts run at the reduced `capped_alert_effort` and
  `[capped_alert_limits]` of the harness configuration; the weekly review is skipped.
- Each run also has its own iteration and cost limit per kind. A run that reaches
  either limit makes one more request without tools (low effort, at most 4,000 output
  tokens, about 40,000 characters of the tool results) that writes the best answer from
  what it found, marked as partial. Runs at the monthly cap skip this step.
- Evals never count against this budget.

## Logs and redaction

The service logs to standard output (`docker compose logs`). Log output is redacted:
configured secret values (8 characters or longer), connection strings and their
passwords, tokens, IP addresses, emails, phone numbers and long numeric ids are masked,
tracebacks included. HTTP client request logging is turned down because Telegram URLs
contain the bot token.

## Host log shipper

The agent has no Docker socket, so a small script on the host ships container logs
into a directory mounted read-only at `/logs`. Setup, systemd units and options are in
[`host/README.md`](../host/README.md). Behaviour to know:

- It scrubs each line and drops request and response bodies before writing.
- Delivery is at-least-once: a crash can duplicate a few lines, never lose them.
- Files older than the retention window (default about 30 days) are deleted.
- The containers it ships must include every name in `logs.containers`.

Any process that writes `<container>/<YYYY-MM-DD>.log` files can replace it.

## Host watchdog

`host/watchdog.sh` runs from cron on the host (every 15 minutes) and sends one Telegram
message if the agent's heartbeat file is missing or older than 60 minutes.

```
*/15 * * * * sh /opt/analyst/host/watchdog.sh --env-file /etc/analyst/watchdog.env
```

The env file holds plain `KEY=value` lines (mode 600); the script sources it itself
with every variable exported, so no `export` lines are needed. Quote values that
contain spaces. (Sourcing a plain file with `.` before the script, as in
`. file && sh watchdog.sh`, does not export the variables and the script exits 2.)

- Keep `schedule.monitor_interval_min` at **60 or less**. The heartbeat is touched after
  every monitor pass, so a longer interval makes the watchdog (and the container
  healthcheck) report a healthy agent as silent; `check-profile` warns about this.
- It sends at most one message per 6 hours while the agent stays silent.
- Its numeric settings (`WATCHDOG_STALE_MIN`, `WATCHDOG_REPEAT_MIN`) are validated and
  it exits with an error on a bad value. It needs POSIX `sh`, `find` and `curl`.
- The token is passed to `curl` on standard input, never on a command line.
- The heartbeat proves the service is alive, not that monitors work: if every monitor
  fails (for example the database is unreachable) for more than about 60 minutes the
  agent itself posts one notice, repeated at most every 6 hours, and `/status` and the
  weekly review list each monitor's consecutive failures and last success.

## Alert delivery

An urgent signal is investigated once. The finished alert text is stored per
fingerprint before it is posted; if the post fails (Telegram down, a wrong chat id),
later monitor passes retry only the post, with no new model run, until it succeeds or
the monitor's cooldown expires.

## Private repositories

Refresh runs `git clone/fetch` without `GIT_*` environment variables and with the global
and system git configuration disabled, so credentials and options from the environment
are not picked up. In order of preference:

1. **SSH deploy key** (read-only) in the container user's default `~/.ssh` (mount a
   directory with the key, a `config` if needed and `known_hosts` at
   `/home/analyst/.ssh`, read-only) and an `ssh://` or `git@host:` URL in `repos[].url`.
2. **HTTPS with a read-only token from the environment**: write the URL with a
   `${VAR}` reference, for example
   `url = "https://x-access-token:${REPO_TOKEN}@github.com/owner/repo.git"`, and put
   `REPO_TOKEN` in the env file. The reference is expanded only when git runs; the
   expanded URL is never logged (git errors show the unexpanded URL) and a missing
   variable is reported by name. Never write the token itself into `profile.toml`.
   Git stores the expanded URL in `.git/config` inside the clone under `/repos`;
   `code_read` refuses paths inside `.git`, but keep `/repos` private. A rotated token
   is picked up at the next refresh.

Clones are shallow and refreshed every 6 hours; a failed refresh is logged and the
previous clone stays in use.

## Database role

See [getting started](getting-started.md#2-create-the-read-only-role-and-views). Run
`analyst check-profile` after every change to views or grants, and on a schedule if
others administer the database.

## Updating and rollback

- **Engine:** rebuild the image and `docker compose up -d`. Keep the previous image
  tag to roll back, and back up `/data` before upgrading. The image installs the
  dependency versions in `constraints.txt` (the SDK harness is verified against
  `anthropic` 2.17; `pyproject.toml` allows `>=2.17,<3`).
- **Profile:** edit files, run `analyst check-profile`, restart the container. Version
  it in Git if you like. Roll back by restoring the previous files.
- **Model or harness:** create a new `harness/<name>.toml`, run `analyst eval gate
  --config <name>`, then change `harness.deployed`. Roll back by setting it back and
  restarting; run records keep the configuration `version`.
- **State:** back up `/data/memory.db` (SQLite) before risky changes.
- **Database views:** `setup/database.sql` is applied once; later changes are applied
  as your own reviewed migrations.
