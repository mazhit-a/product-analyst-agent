# Getting started

You need: Docker, a PostgreSQL database with your product data, a Telegram bot and a
group chat, an Anthropic API key, and (optionally) a GitHub token.

## 1. Clone and build

```sh
git clone <this repository> product-analyst-agent && cd product-analyst-agent
docker build -t product-analyst-agent .
```

## 2. Create the read-only role and views

The agent connects as a **SELECT-only role** that can see **one schema of views** and
nothing else. Create the profile first (step 3) and write the SQL in
`setup/database.sql`; this is the shape it takes:

```sql
CREATE SCHEMA analyst;

-- Expose only the columns the agent needs: no names, contacts or free text.
CREATE VIEW analyst.accounts AS
    SELECT id AS account_id, created_at AS signed_up_at, is_staff AS is_internal
    FROM public.users;
CREATE VIEW analyst.events AS
    SELECT id, name AS event, user_id AS account_id, created_at AS occurred_at
    FROM public.events;

CREATE ROLE analyst_ro LOGIN PASSWORD 'set-this-outside-git';
GRANT USAGE ON SCHEMA analyst TO analyst_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA analyst TO analyst_ro;

-- PostgreSQL grants CREATE on public to everyone by default (before version 15).
-- Without this, check-profile fails because the role could create objects there.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

Practice for views: replace identifiers of sensitive subjects with a keyed hash whose
salt lives in a table the role cannot read; flag internal and test accounts (the
profile's `db.internal_filter` uses that flag); never expose free text.

`analyst check-profile` fails when the role can write, can `CREATE` on any schema or in
the database, can read anything outside the schema (including a single column), is a
superuser or bypasses row security, or belongs to `pg_read_server_files`,
`pg_write_server_files` or `pg_execute_server_program`. Revoke what it names.

Apply the file once with an admin connection; the URL is used for this command only
and never stored:

```sh
echo "postgresql://admin:...@db-host/app" | \
  docker run --rm -i -v /srv/analyst/profile:/profile product-analyst-agent \
  analyst setup-db --admin-url -
```

The whole file runs in one transaction (do not put `BEGIN`/`COMMIT` in it), so it either
applies fully or not at all. Alternatively, run the file with `psql`.

## 3. Create the profile

```sh
docker run --rm -u "$(id -u):$(id -g)" -v /srv/analyst:/work product-analyst-agent \
  analyst init /work/profile
```

(`analyst init` needs a new or empty directory.) Then fill in, using the
[profile reference](profile-reference.md) and `examples/demo-profile/` as a model:

- `profile.toml`: name, timezone, schema, internal filter, sensitive groups, log
  containers, repositories, GitHub repositories, schedule, budget.
- `prompt/product.md`: what the product is, users, key flows, where money truth lives,
  who is on the team. `prompt/known_gaps.md`: what is not tracked.
- `metrics.md` and `queries/*.sql`: your metric definitions and named queries.
- `monitors/*.toml`: what should alert or be reviewed weekly.

## 4. Telegram and secrets

Create a bot with BotFather and **disable privacy mode** (`/setprivacy`, Disable)
*before* adding it to the team chat: with privacy mode on, a group bot never receives
plain @mentions, so questions are silently dropped. The setting applies only when the
bot joins, so if it is already in the chat, remove it and add it again. The bot still
answers only messages that mention it or reply to it. Make the bot a **chat
administrator** (no extra rights needed): Telegram sends message reactions in groups
only to administrator bots, and without them thumbs feedback on alerts and answers is
never counted.

Find the ids: send `/start@<bot username>` in the chat (and have each teammate message
it), then open `https://api.telegram.org/bot<token>/getUpdates`. The chat id is the
negative `chat.id` (a group upgraded to a supergroup gets a new `-100…` id); user ids
are the positive `from.id` values. The agent logs a rejected mention at INFO with both
ids. Write the env file
(mode 600) with the variables in [operations](operations.md#environment-variables):
`ANALYST_DATABASE_URL` (the read-only role), `ANALYST_ANTHROPIC_API_KEY`,
`ANALYST_TELEGRAM_TOKEN`, `ANALYST_CHAT_IDS`, `ANALYST_ALLOWED_USER_IDS`, and
`ANALYST_GITHUB_TOKEN` if you want issues.

## 5. Check, then start

First make the state directories writable by the container user (uid 10001):
`sudo mkdir -p /srv/analyst/data /srv/analyst/repos && sudo chown -R 10001:10001 /srv/analyst/data /srv/analyst/repos`
(or set `user:` in Compose to the directories' owner). To reach a database on the host,
uncomment `extra_hosts` in the compose file and use `host.docker.internal` in
`ANALYST_DATABASE_URL`; for another container, join its Docker network (`networks:`) and
use its service name. Add the same `--network` flag to `docker run` for `check-profile`.

```sh
docker run --rm --env-file /etc/analyst/analyst.env \
  -v /srv/analyst/profile:/profile:ro product-analyst-agent analyst check-profile
```

It must print `OK`. It validates every profile file, runs `EXPLAIN` on each query and
tests the database role's privileges. (`--no-db` skips the database part, e.g. in CI.)
Then:

```sh
docker compose --env-file /etc/analyst/analyst.env -f deploy/compose.example.yaml up -d
```

Install the log shipper and watchdog from [operations](operations.md) when you want
log search and a silence alarm. Ask the agent a question in the chat to confirm it
answers; `/status` shows its state; `/review` runs the weekly review immediately
(it then covers the period since the last review, like a scheduled one).

## 6. First eval

Write a first set of tasks in `evals/tasks/` (the template has one placeholder), set
`ANALYST_EVAL_ANTHROPIC_API_KEY` (a separate key) and, for tasks with `setup_sql`, an
admin URL for a staging database, then:

```sh
analyst eval run --trials 3
analyst eval gate --config default
```

See [evals](evals.md) for the workflow.
