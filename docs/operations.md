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
Bot polling is started with the update types it needs, including message reactions,
so thumbs feedback works without any extra configuration.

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
| `ANALYST_ALLOWED_USER_IDS` | none (required) | User ids allowed to talk to the agent, comma separated |
| `ANALYST_GITHUB_TOKEN` | empty | Fine-grained token for issues on `github.repos` (issues: read and write only) |
| `ANALYST_REPOS_DIR` | `/repos` | Repository clones |
| `ANALYST_LOGS_DIR` | `/logs` | Scrubbed logs written by the host shipper |
| `ANALYST_DATA_DIR` | `/data` | State directory |
| `ANALYST_EVAL_ANTHROPIC_API_KEY` | none | Separate key used only by `analyst eval` |
| `ANALYST_EVAL_ADMIN_DATABASE_URL` | empty | Admin connection for eval schema copies; same database as the read URL |
| `ANALYST_EVAL_BUDGET_USD` | unlimited | Spend cap for one eval run |

The host watchdog reads `ANALYST_TELEGRAM_TOKEN`, `ANALYST_CHAT_IDS` and
`ANALYST_DATA_DIR` (the host path of `/data`) from its own environment.

## Budget

`budget.monthly_usd` and `budget.warn_ratio` come from the profile; spend is recorded
in `memory.db` per calendar month from token usage and the configuration's prices.

- At `warn_ratio` of the cap the agent posts one warning for that month.
- At the cap: questions are declined once per thread (alerts continue; questions
  resume next month); alerts run at the reduced `capped_alert_effort` and
  `[capped_alert_limits]` of the harness configuration; the weekly review is skipped.
- Each run also has its own iteration and cost limit per kind.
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
*/15 * * * * . /etc/analyst/watchdog.env && sh /opt/analyst/host/watchdog.sh
```

- Keep `schedule.monitor_interval_min` at **60 or less**. The heartbeat is touched after
  every monitor pass, so a longer interval makes the watchdog (and the container
  healthcheck) report a healthy agent as silent; `check-profile` warns about this.
- It sends at most one message per 6 hours while the agent stays silent.
- Its numeric settings (`WATCHDOG_STALE_MIN`, `WATCHDOG_REPEAT_MIN`) are validated and
  it exits with an error on a bad value. It needs POSIX `sh`, `find` and `curl`.
- The token is passed to `curl` on standard input, never on a command line.

## Private repositories

Refresh runs `git clone/fetch` without `GIT_*` environment variables and with the global
and system git configuration disabled, so credentials and options from the environment
are not picked up. Use one of:

- **SSH deploy key** (read-only) in the container user's default `~/.ssh` (mount a
  directory with the key, a `config` if needed and `known_hosts` at
  `/home/analyst/.ssh`, read-only) and an `ssh://` or `git@host:` URL in `repos[].url`.
- **HTTPS URL carrying a read-only token**, for example
  `https://<token>@github.com/owner/repo.git`. Keep the profile directory private; the
  token in a profile file is readable by whoever can read it.

Clones are shallow and refreshed every 6 hours; a failed refresh is logged and the
previous clone stays in use.

## Database role

See [getting started](getting-started.md#2-create-the-read-only-role-and-views). Run
`analyst check-profile` after every change to views or grants, and on a schedule if
others administer the database.

## Updating and rollback

- **Engine:** rebuild the image and `docker compose up -d`. Keep the previous image
  tag to roll back, and back up `/data` before upgrading.
- **Profile:** edit files, run `analyst check-profile`, restart the container. Version
  it in Git if you like. Roll back by restoring the previous files.
- **Model or harness:** create a new `harness/<name>.toml`, run `analyst eval gate
  --config <name>`, then change `harness.deployed`. Roll back by setting it back and
  restarting; run records keep the configuration `version`.
- **State:** back up `/data/memory.db` (SQLite) before risky changes.
- **Database views:** `setup/database.sql` is applied once; later changes are applied
  as your own reviewed migrations.
