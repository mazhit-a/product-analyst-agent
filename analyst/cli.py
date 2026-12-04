"""``analyst init | setup-db | run | check-profile | eval``."""

import argparse
import logging
import re
import secrets
import shutil
import sys
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from psycopg import sql as pgsql

from analyst import code, db, github, logs, metrics, monitors, tools
from analyst.evals.cli import add_eval_subcommands
from analyst.profile import Profile, ProfileError, load_profile
from analyst.scrub import scrub
from analyst.settings import Settings

TEMPLATE = "profile_template"  # package data: analyst/profile_template/
SETUP_SQL = Path("setup") / "database.sql"
_SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")
_TX_CONTROL = re.compile(
    r"(?is)^\s*(begin|commit|rollback|start\s+transaction|end|abort|savepoint|release"
    r"|prepare\s+transaction)\b"
)
_POWERFUL_ROLES = ("pg_read_server_files", "pg_write_server_files",
                   "pg_execute_server_program", "pg_read_all_data", "pg_write_all_data")
_DUMMY = {"int": 1, "float": 1.0, "str": ""}

log = logging.getLogger("analyst")


def _err(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


def _redact(text: str, url: str) -> str:
    """Remove a connection string and its password from an error message."""
    secrets_to_hide = [url] if url else []
    try:
        password = psycopg.conninfo.conninfo_to_dict(url).get("password")
    except Exception:
        password = None
    if password:
        secrets_to_hide.append(str(password))
    for s in sorted(secrets_to_hide, key=len, reverse=True):
        text = text.replace(s, "[REDACTED]")
    return scrub(text)


def _profile_dir(args, settings: Settings) -> Path:
    return Path(args.profile) if getattr(args, "profile", None) else settings.profile_dir


# --- init --------------------------------------------------------------------

def cmd_init(args) -> int:
    dest = Path(args.dir)
    template = resources.files("analyst") / TEMPLATE
    if not template.is_dir():
        _err("the profile template is missing from the installed package")
        return 1
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        _err(f"{dest} is not empty; choose a new or empty directory")
        return 1
    with resources.as_file(template) as src:
        shutil.copytree(src, dest, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    print(f"Created a new profile in {dest}.")
    print("Next: fill in profile.toml, prompt/, metrics.md, queries/, monitors/ and "
          "setup/database.sql, then run `analyst setup-db` once and `analyst check-profile`.")
    return 0


# --- setup-db ------------------------------------------------------------------

def _statements(text: str) -> list[str]:
    """Rough statement split on code-level semicolons (strings/comments respected)."""
    out, current = [], []
    for kind, part in db._tokenize(text):
        if kind == "comment":
            continue
        if kind != "code":
            current.append(part)
            continue
        pieces = part.split(";")
        for i, piece in enumerate(pieces):
            current.append(piece)
            if i < len(pieces) - 1:
                out.append("".join(current))
                current = []
    out.append("".join(current))
    return [s for s in (s.strip() for s in out) if s]


def cmd_setup_db(args) -> int:
    settings = Settings()
    root = _profile_dir(args, settings)
    path = root / SETUP_SQL
    label = SETUP_SQL.as_posix()
    if not path.is_file():
        _err(f"{label}: file not found at {path}")
        return 1
    text = path.read_text(encoding="utf-8")
    try:
        statements = _statements(text)
    except ValueError as exc:
        _err(f"{label}: {exc}")
        return 1
    if not statements:
        _err(f"{label}: no SQL statements (only comments); write the views and role first")
        return 1
    for stmt in statements:
        if _TX_CONTROL.match(stmt):
            _err(f"{label}: remove transaction control ({stmt.split()[0].upper()}); "
                 "the whole file already runs in one transaction")
            return 1
    url = sys.stdin.readline().strip() if args.admin_url == "-" else args.admin_url
    if not url:
        _err("no admin connection string given")
        return 1
    try:
        # Without parameters psycopg sends the file as one simple query; the
        # connection's transaction commits only if every statement succeeds.
        with psycopg.connect(url, connect_timeout=15) as conn:
            conn.execute(text)
    except Exception as exc:
        _err(f"{label} was not applied (rolled back): {_redact(str(exc), url)}")
        return 1
    print(f"Applied {label} ({len(statements)} statements) in one transaction.")
    print("The admin connection string was used only for this command and was not stored.")
    return 0


# --- check-profile ---------------------------------------------------------------

def _eval_checks(profile: Profile) -> list[str]:
    """Problems in ``evals/`` (tasks, labels, judge configuration)."""
    from analyst.evals.schema import EvalConfigError, load_eval_config, load_labels, load_tasks

    errors: list[str] = []
    if (profile.root / "evals").is_dir():
        for loader in (load_tasks, load_labels, load_eval_config):
            try:
                loader(profile)
            except EvalConfigError as exc:
                errors.append(str(exc))
    return errors


def _static_checks(profile: Profile, include_evals: bool = True) -> list[str]:
    from analyst.harness.base import HarnessConfigError, load_harness_config

    errors: list[str] = []
    try:
        ZoneInfo(profile.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        errors.append(f"profile.toml: field timezone: unknown timezone {profile.timezone!r}")
    s = profile.schedule
    if not 0 <= s.review_weekday <= 6:
        errors.append("profile.toml: field schedule.review_weekday: expected 0-6 (0 = Monday)")
    for name in ("review_hour", "followup_hour"):
        if not 0 <= getattr(s, name) <= 23:
            errors.append(f"profile.toml: field schedule.{name}: expected 0-23")
    for name in ("review_minute", "followup_minute"):
        if not 0 <= getattr(s, name) <= 59:
            errors.append(f"profile.toml: field schedule.{name}: expected 0-59")
    if s.monitor_interval_min < 1:
        errors.append("profile.toml: field schedule.monitor_interval_min: expected at least 1")
    elif s.monitor_interval_min > 60:
        print("warning: profile.toml: field schedule.monitor_interval_min: above 60 minutes "
              "the host watchdog (heartbeat older than 60 min) will report the agent as silent",
              file=sys.stderr)

    harness_dir = profile.root / "harness"
    names = sorted(p.stem for p in harness_dir.glob("*.toml"))
    if profile.harness.deployed not in names:
        errors.append(f"profile.toml: field harness.deployed: no harness/{profile.harness.deployed}.toml")
    for name in names:
        try:
            config = load_harness_config(harness_dir, name)
            tools.load_engine_prompt(config.prompt_variant)
        except HarnessConfigError as exc:
            errors.append(str(exc))
        except FileNotFoundError as exc:
            errors.append(f"harness/{name}.toml: field prompt_variant: {exc}")

    queries = metrics.load_metrics(profile)
    for q in queries.values():
        label = f"queries/{q.name}.sql"
        try:
            tokens = db.validate_select(q.sql)
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
            continue
        if not q.description:
            errors.append(f"{label}: missing '-- description:' header")
        for pname, spec in q.params.items():
            kind = spec.partition("=")[0].strip() or "str"
            if kind not in _DUMMY:
                errors.append(f"{label}: params: unsupported type {kind!r} for {pname}")
            elif "=" in spec:
                try:
                    metrics._default(pname, spec)
                except ValueError as exc:
                    errors.append(f"{label}: params: {exc}")
        used = {m for k, t in tokens if k == "code" for m in db._NAMED.findall(t)}
        undeclared = sorted(used - set(q.params) - {"extra_internal"})
        if undeclared:
            errors.append(f"{label}: parameter(s) used but not declared in '-- params:': "
                          + ", ".join(undeclared))
        for col in q.sensitive:
            if col not in profile.privacy.sensitive_groups:
                errors.append(f"{label}: sensitive column {col!r} has no minimum in "
                              "profile.toml [privacy.sensitive_groups]")

    try:
        monitors.load_monitors(profile)
    except ProfileError as exc:
        errors.append(str(exc))

    if include_evals:
        errors += _eval_checks(profile)
    return errors


def _explain_params(q) -> dict:
    out = {}
    for name, spec in q.params.items():
        kind = spec.partition("=")[0].strip() or "str"
        out[name] = metrics._default(name, spec) if "=" in spec else _DUMMY.get(kind, "")
    return out


def _explain_queries(url: str, profile: Profile) -> list[str]:
    errors: list[str] = []
    options = "-c default_transaction_read_only=on -c statement_timeout=30000"
    with psycopg.connect(url, options=options, connect_timeout=15) as conn:
        for q in metrics.load_metrics(profile).values():
            label = f"queries/{q.name}.sql"
            try:
                tokens = db.validate_select(q.sql)
            except ValueError:
                continue  # already reported by the static checks
            statement = db._bind_named(tokens)
            if not re.match(r"(?is)\s*explain\b", statement):
                statement = "EXPLAIN " + statement
            params = _explain_params(q)
            params["extra_internal"] = list(profile.db.extra_internal_ids)
            try:
                with conn.cursor() as cur:
                    cur.execute(pgsql.SQL("SET LOCAL search_path = {}").format(
                        pgsql.Identifier(profile.db.schema)))
                    cur.execute(statement, params)
            except psycopg.Error as exc:
                errors.append(f"{label}: EXPLAIN failed: {scrub(str(exc).strip())}")
            finally:
                conn.rollback()
    return errors


def _privilege_checks(url: str, schema: str) -> list[str]:
    errors: list[str] = []
    with psycopg.connect(url, connect_timeout=15) as conn:
        role = conn.execute(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if role and (role[1] or role[2]):
            errors.append(f"database: role {role[0]} is a superuser or bypasses row security; "
                          "connect as the read-only role created by setup/database.sql")
        powerful = conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)"
            " AND pg_has_role(current_user, oid, 'MEMBER') ORDER BY 1",
            (list(_POWERFUL_ROLES),),
        ).fetchall()
        if powerful:
            errors.append("database: role is a member of "
                          + ", ".join(r[0] for r in powerful)
                          + " (server file, program or all-data access); revoke the membership")
        conn.rollback()

        # A real write attempt, always rolled back.
        probe = f"analyst_write_probe_{secrets.token_hex(4)}"
        try:
            conn.execute(pgsql.SQL("CREATE TABLE {}.{} (x int)").format(
                pgsql.Identifier(schema), pgsql.Identifier(probe)))
            errors.append(f"database: role can write: it created a table in schema {schema} "
                          "(rolled back); revoke CREATE on the schema")
        except psycopg.Error:
            pass
        finally:
            conn.rollback()

        writable = conn.execute(
            "SELECT n.nspname || '.' || c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')"
            " AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
            " AND n.nspname NOT LIKE 'pg\\_%%'"
            " AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')"
            " ORDER BY 1"
        ).fetchall()
        if writable:
            errors.append("database: role can write to: " + ", ".join(r[0] for r in writable))
        creatable = conn.execute(
            "SELECT nspname FROM pg_namespace WHERE has_schema_privilege(oid, 'CREATE')"
            " AND nspname NOT IN ('pg_catalog', 'information_schema')"
            " AND nspname NOT LIKE 'pg\\_%%' ORDER BY 1"
        ).fetchall()
        if creatable:
            errors.append("database: role can create objects in schema(s): "
                          + ", ".join(r[0] for r in creatable)
                          + " (on PostgreSQL 14 and older run "
                          "REVOKE CREATE ON SCHEMA public FROM PUBLIC)")
        if conn.execute("SELECT has_database_privilege(current_database(), 'CREATE')").fetchone()[0]:
            errors.append("database: role can create schemas in the database")

        readable = conn.execute(
            "SELECT n.nspname || '.' || c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')"
            " AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
            " AND n.nspname NOT LIKE 'pg\\_%%' AND n.nspname <> %s"
            " AND has_schema_privilege(n.oid, 'USAGE')"
            " AND has_any_column_privilege(c.oid, 'SELECT')"
            " ORDER BY 1",
            (schema,),
        ).fetchall()
        if readable:
            errors.append(f"database: role can read tables outside schema {schema}: "
                          + ", ".join(r[0] for r in readable))
        conn.rollback()
    return errors


def cmd_check_profile(args) -> int:
    settings = Settings()
    root = _profile_dir(args, settings)
    try:
        profile = load_profile(root)
    except ProfileError as exc:
        _err(str(exc))
        return 1
    errors = _static_checks(profile)
    if not args.no_db and not errors:
        url = settings.database_url
        if not url:
            errors.append("ANALYST_DATABASE_URL is not set (use --no-db to skip database checks)")
        else:
            try:
                errors += _explain_queries(url, profile)
                errors += _privilege_checks(url, profile.db.schema)
            except psycopg.Error as exc:
                errors.append(f"database: {_redact(str(exc).strip(), url)}")
    elif not args.no_db:
        print("Database checks skipped until the errors above are fixed.", file=sys.stderr)
    for e in errors:
        _err(e)
    if errors:
        return 1
    print(f"OK: profile {profile.name!r} at {root}"
          + (" (database checks skipped)" if args.no_db else ""))
    return 0


# --- run -------------------------------------------------------------------------

def _anthropic_client(api_key: str):
    import anthropic

    return anthropic.Anthropic(api_key=api_key)


def build_service(settings: Settings, profile: Profile):
    """Configure every module and build the polling application with its jobs."""
    from analyst import chat, jobs
    from analyst.budget import Budget
    from analyst.harness.base import load_harness_config
    from analyst.harness.sdk import SdkHarness
    from analyst.memory import Memory
    from analyst.runs import RunRecorder

    db.configure(settings.database_url, profile.db.schema)
    metrics.configure(profile)
    logs.configure(settings.logs_dir, profile)
    code.configure(settings.repos_dir, profile)
    if settings.github_token and profile.github.repos:
        github.configure(settings.github_token, profile)
    else:
        log.info("issue filing is off: no GitHub token or no github.repos in the profile")
    monitors.configure(profile)

    data = Path(settings.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    memory_path = data / "memory.db"
    memory = Memory(memory_path)
    tools.configure(memory)
    config = load_harness_config(profile)
    budget = Budget(memory_path, profile, config.prices)
    recorder = RunRecorder(memory_path)
    harness = SdkHarness(config, profile, budget, recorder,
                         _anthropic_client(settings.anthropic_api_key))
    deps = chat.ChatDeps(settings, profile, harness, memory, budget, recorder,
                         lambda: datetime.now(UTC))
    app = chat.build_application(settings, deps)

    async def post(text: str, reply_to: int | None = None) -> int:
        return await chat.post(app, text, reply_to)

    scheduled = jobs.Jobs(deps, post)
    jobs.register_jobs(app.job_queue, scheduled, profile)
    app.bot_data["adapter"].review_job = scheduled.review
    return app


def _warn_privileges(settings: Settings, profile: Profile) -> None:
    """Startup copy of check-profile's role checks: log warnings, never refuse to start."""
    try:
        problems = _privilege_checks(settings.database_url, profile.db.schema)
    except Exception as exc:
        log.warning("database role check skipped: %s",
                    _redact(f"{type(exc).__name__}: {exc}".strip(), settings.database_url))
        return
    for problem in problems:
        log.warning("%s (run `analyst check-profile`; the role must be read-only)", problem)


def cmd_run(args) -> int:
    from analyst.chat import ALLOWED_UPDATES
    from analyst.harness.base import HarnessConfigError

    settings = Settings()
    missing = [name for name, value in (
        ("ANALYST_TELEGRAM_TOKEN", settings.telegram_token),
        ("ANALYST_CHAT_IDS", settings.chat_ids),
        ("ANALYST_ALLOWED_USER_IDS", settings.allowed_user_ids or settings.allow_any_user),
        ("ANALYST_DATABASE_URL", settings.database_url),
        ("ANALYST_ANTHROPIC_API_KEY", settings.anthropic_api_key),
    ) if not value]
    if missing:
        _err("missing settings: " + ", ".join(missing))
        return 1
    _configure_logging(settings)
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        profile = load_profile(settings.profile_dir)
        errors = _static_checks(profile, include_evals=False)
        if errors:
            for e in errors:
                _err(e)
            return 1
        # Eval files do not affect the service: warn, do not refuse to start.
        for problem in _eval_checks(profile):
            log.warning("evals: %s", problem)
        _warn_privileges(settings, profile)
        app = build_service(settings, profile)
    except (ProfileError, HarnessConfigError, ValueError) as exc:
        _err(str(exc))
        return 1
    log.info("starting: profile %r, harness %r", profile.name, profile.harness.deployed)
    try:
        app.run_polling(allowed_updates=ALLOWED_UPDATES)
    except Exception as exc:
        # Some library errors quote secrets (PTB's InvalidToken names the bot token);
        # print a redacted one-liner instead of a traceback.
        _err(f"service stopped: {type(exc).__name__}: {_hide_secrets(str(exc), settings)}")
        return 1
    return 0


class _RedactingFormatter(logging.Formatter):
    """Formats records (tracebacks included) and removes secrets from the result."""

    def __init__(self, settings: Settings):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.settings = settings

    def format(self, record: logging.LogRecord) -> str:
        return _hide_secrets(super().format(record), self.settings)


def _configure_logging(settings: Settings) -> None:
    logging.basicConfig(level=logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(_RedactingFormatter(settings))


def _hide_secrets(text: str, settings: Settings) -> str:
    values = [settings.telegram_token, settings.anthropic_api_key, settings.github_token,
              settings.eval_anthropic_api_key or ""]
    for url in (settings.database_url, settings.eval_admin_database_url):
        text = _redact(text, url) if url else text
    for v in sorted((v for v in values if len(v) >= 8), key=len, reverse=True):
        text = text.replace(v, "[REDACTED]")
    return scrub(text)


# --- entry point -------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="analyst", description="Self-hosted product analyst agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a new profile from the template")
    p.add_argument("dir", help="new or empty directory for the profile")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup-db", help="apply setup/database.sql once with an admin connection")
    p.add_argument("--profile", help="profile directory (default: ANALYST_PROFILE_DIR)")
    p.add_argument("--admin-url", required=True,
                   help="admin connection string, used only for this command and never "
                        "stored; pass - to read it from standard input (keeps it out of "
                        "the shell history and process list)")
    p.set_defaults(func=cmd_setup_db)

    p = sub.add_parser("run", help="start the service (chat, monitors, review, follow-ups)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("check-profile", help="validate the profile and the database role")
    p.add_argument("--profile", help="profile directory (default: ANALYST_PROFILE_DIR)")
    p.add_argument("--no-db", action="store_true", help="skip the database checks")
    p.set_defaults(func=cmd_check_profile)

    add_eval_subcommands(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
