"""Framework-neutral tool registry for the analyst model.

Each ``Tool`` is a plain function plus a JSON schema. ``Tool.call`` never raises:
every exception becomes text starting ``ERROR:`` with what to try next, and the
output of tools that read untrusted content (database rows, logs, code) is
wrapped in ``<tool_output trust="untrusted">`` with any wrapper tag inside it
neutralised.
"""

import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import psycopg

from analyst import code, db, github, logs, metrics
from analyst.memory import Memory
from analyst.profile import Profile

PROMPTS_DIR = Path(__file__).parent / "prompts"

UNTRUSTED_OPEN = '<tool_output trust="untrusted">'
UNTRUSTED_CLOSE = "</tool_output>"
_WRAPPER_TAG = re.compile(r"<\s*(/?)\s*tool_output", re.IGNORECASE)

_memory: Memory | None = None


def configure(memory: Memory | None) -> None:
    """Set the memory store used by ``memory_search`` and ``memory_record``."""
    global _memory
    _memory = memory


def load_engine_prompt(variant: str = "default") -> str:
    name = "engine.md" if variant == "default" else f"engine.{variant}.md"
    path = PROMPTS_DIR / name
    if not re.fullmatch(r"[A-Za-z0-9_-]+", variant) or not path.is_file():
        raise FileNotFoundError(f"unknown prompt variant {variant!r} ({path.name})")
    return path.read_text(encoding="utf-8")


def neutralise(text: str) -> str:
    """Escape anything that could open or close the untrusted wrapper."""
    return _WRAPPER_TAG.sub(lambda m: f"&lt;{m.group(1)}tool_output", text)


def wrap_untrusted(text: str) -> str:
    return f"{UNTRUSTED_OPEN}\n{neutralise(text)}\n{UNTRUSTED_CLOSE}"


class ToolInputError(ValueError):
    """Raised for bad arguments; its message already says what to do."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable[..., str]
    untrusted: bool
    hint: Callable[[Exception, dict], str] | None = None

    def call(self, **kwargs: Any) -> str:
        try:
            out = self.fn(**kwargs)
        except Exception as exc:  # every failure goes back to the model as text
            return self._error(exc, kwargs)
        return wrap_untrusted(out) if self.untrusted else out

    def _error(self, exc: Exception, kwargs: dict) -> str:
        if isinstance(exc, TypeError) and "argument" in str(exc):
            props = ", ".join(self.input_schema.get("properties", {}))
            required = ", ".join(self.input_schema.get("required", [])) or "none"
            label = f"invalid arguments for {self.name}"
            next_step = f"use only these arguments: {props}; required: {required}."
        else:
            label = type(exc).__name__
            next_step = None
            if self.hint is not None:
                try:
                    next_step = self.hint(exc, kwargs)
                except Exception:
                    next_step = None
            next_step = next_step or (
                "check the arguments against the tool description and try a different call."
            )
        detail = str(exc).strip()
        if self.untrusted:
            # Exception text from these tools can echo row data, log lines or code.
            parts = [f"ERROR: {label}"]
            if detail:
                parts.append(wrap_untrusted(detail))
            parts.append(f"Try next: {neutralise(next_step)}")
            return "\n".join(parts)
        message = f"{label}: {detail}" if detail else label
        return neutralise(f"ERROR: {message}\nTry next: {next_step}")


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [],
            "additionalProperties": False}


_FORMAT = {"type": "string", "enum": ["concise", "detailed"],
           "description": "concise (default) shows the first 20 rows; detailed shows all (cap 200)."}


# --- database ---------------------------------------------------------------

_TABLE_REF = re.compile(r'(?i)\b(?:from|join)\s+"?([A-Za-z_][\w$]*)"?(?:\s*\.\s*"?([A-Za-z_][\w$]*)"?)?')


def _schema_columns(tables: list[str] | None) -> dict[str, list[str]]:
    sql = (
        "SELECT table_name, string_agg(column_name, ', ' ORDER BY ordinal_position) AS cols"
        " FROM information_schema.columns WHERE table_schema = current_schema()"
    )
    params: dict[str, Any] = {}
    if tables:
        sql += " AND table_name = ANY(CAST(:tables AS text[]))"
        params["tables"] = tables
    sql += " GROUP BY table_name ORDER BY table_name"
    return {r[0]: r[1].split(", ") for r in db.run_select(sql, params, row_cap=100).rows}


def _referenced_tables(sql: str) -> list[str]:
    return sorted({(m.group(2) or m.group(1)).lower() for m in _TABLE_REF.finditer(sql or "")})


def _db_hint(exc: Exception, kwargs: dict) -> str | None:
    if isinstance(exc, psycopg.errors.UndefinedColumn):
        cols = _schema_columns(_referenced_tables(kwargs.get("sql", ""))) or _schema_columns(None)
        listing = "; ".join(f"{t}({', '.join(c)})" for t, c in cols.items())
        return f"use only existing columns. columns: {listing}"
    if isinstance(exc, psycopg.errors.UndefinedTable):
        return f"query only these tables: tables: {', '.join(_schema_columns(None))}"
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return "the query hit the 30 s timeout; narrow the time window, aggregate, or add a LIMIT."
    if isinstance(exc, psycopg.errors.ReadOnlySqlTransaction):
        return "the database is read-only; write a single SELECT or WITH query."
    if isinstance(exc, psycopg.Error):
        return ("fix the SQL (PostgreSQL syntax, one statement); to see columns query"
                " information_schema.columns for table_schema = current_schema().")
    if isinstance(exc, ValueError):
        return "write exactly one read-only SELECT or WITH statement, without a trailing second statement."
    if isinstance(exc, RuntimeError):
        return "the database is not configured in this deployment; answer from other sources and say so."
    return None


def _make_db_tools(profile: Profile) -> list[Tool]:
    queries = metrics.load_metrics(profile)
    minimums = profile.privacy.sensitive_groups

    def db_query(sql: str, format: str = "concise") -> str:
        return db.run_select(sql).to_text(format)

    def db_metric(name: str, params: dict | None = None, format: str = "concise") -> str:
        result = metrics.run_metric(name, **(params or {}))
        query = queries.get(name)
        if query and query.sensitive and "suppressed" in result.columns:
            flag = result.columns.index("suppressed")
            idx = {result.columns.index(c): minimums[c] for c in query.sensitive
                   if c in result.columns and c in minimums}
            rows = []
            for row in result.rows:
                row = list(row)
                if row[flag]:
                    for i, minimum in idx.items():
                        if row[i] is None:
                            row[i] = f"fewer than {minimum}"
                rows.append(tuple(row))
            result = db.QueryResult(result.columns, rows, result.truncated)
        return result.to_text(format)

    def metric_hint(exc: Exception, kwargs: dict) -> str | None:
        name = kwargs.get("name")
        if name not in queries:
            listing = "; ".join(f"{q.name} ({q.description})" for q in queries.values())
            return f"use one of the named metrics. metrics: {listing}"
        if isinstance(exc, ValueError) and "parameter" in str(exc):
            spec = ", ".join(f"{p}:{s}" for p, s in queries[name].params.items()) or "none"
            return f"{name} takes these parameters: {spec}"
        return _db_hint(exc, kwargs)

    metric_list = "; ".join(
        f"{q.name}({', '.join(q.params)})" if q.params else q.name for q in queries.values()
    )
    return [
        Tool(
            "db_query",
            "Run one read-only SQL SELECT/WITH over the product schema (PostgreSQL). Read-only "
            "transaction, 30 s timeout, at most 200 rows. Prefer db_metric when a named metric "
            "fits. Exclude internal accounts. Sensitive-group counts are NOT suppressed here: "
            "report small groups as 'fewer than N'.",
            _obj({"sql": {"type": "string", "description": "A single SELECT or WITH statement."},
                  "format": _FORMAT}, ["sql"]),
            db_query, True, _db_hint,
        ),
        Tool(
            "db_metric",
            "Run a named, reviewed metric query from the profile (preferred over db_query). "
            "Internal accounts are already excluded and small sensitive groups suppressed. "
            f"Available: {metric_list or 'none'}.",
            _obj({"name": {"type": "string", "description": "Metric name."},
                  "params": {"type": "object", "description": "Optional parameters, e.g. {\"days\": 7}."},
                  "format": _FORMAT}, ["name"]),
            db_metric, True, metric_hint,
        ),
    ]


# --- logs and code ------------------------------------------------------------

def _parse_time(value: str | None, default: datetime) -> datetime:
    if not value:
        return default
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ToolInputError(f"invalid timestamp {value!r}") from None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _make_log_tool(profile: Profile) -> Tool:
    containers = list(profile.logs.containers)

    def logs_search(container: str, since: str | None = None, until: str | None = None,
                    pattern: str | None = None, limit: int = 200, format: str = "concise") -> str:
        end = _parse_time(until, datetime.now(UTC))
        start = _parse_time(since, end - timedelta(hours=24))
        if start > end:
            raise ToolInputError("since is after until")
        if end - start > timedelta(days=31):
            raise ToolInputError("window longer than 31 days")
        return logs.logs_search(container, start, end, pattern, max(1, min(int(limit), 500)), format)

    def hint(exc: Exception, kwargs: dict) -> str | None:
        if isinstance(exc, PermissionError):
            return f"use one of the allowed sources: {', '.join(containers) or 'none configured'}."
        if isinstance(exc, ToolInputError):
            return ("pass ISO 8601 timestamps such as 2026-03-10T00:00:00Z with since before until,"
                    " and a window of at most 31 days.")
        return None

    return Tool(
        "logs_search",
        "Search scrubbed application logs for one source in a time window (default: the last "
        "24 hours). concise collapses repeated lines with counts and time spans; detailed lists "
        f"lines. Sources: {', '.join(containers) or 'none'}.",
        _obj({"container": {"type": "string", "enum": containers or [""],
                            "description": "Log source name."},
              "since": {"type": "string", "description": "ISO 8601 start (UTC if no offset)."},
              "until": {"type": "string", "description": "ISO 8601 end; default now."},
              "pattern": {"type": "string", "description": "Regular expression to match."},
              "limit": {"type": "integer", "description": "Max lines or groups (default 200)."},
              "format": _FORMAT}, ["container"]),
        logs_search, True, hint,
    )


def _make_code_tools(profile: Profile) -> list[Tool]:
    repos = [r.name for r in profile.repos]
    repo_prop = {"type": "string", "enum": repos or [""], "description": "Repository name."}

    def hint(exc: Exception, kwargs: dict) -> str | None:
        if isinstance(exc, PermissionError):
            text = str(exc)
            if "repo" in text:
                return f"use one of the repositories: {', '.join(repos) or 'none configured'}."
            if "log, show and blame" in text or "option not allowed" in text:
                return ("use args starting with log, show or blame, e.g. [\"log\", \"--oneline\","
                        " \"-n\", \"20\", \"--\", \"path\"]; options that run programs or write files are refused.")
            return "use a path relative to the repository root, without '..'."
        if isinstance(exc, FileNotFoundError):
            return "use code_search to find the right path first."
        if isinstance(exc, subprocess.TimeoutExpired):
            return "narrow the search (a more specific pattern or a glob)."
        if isinstance(exc, ValueError):
            return "pass start <= end (1-based line numbers)."
        if isinstance(exc, RuntimeError):
            return "code is not available in this deployment; say so and continue."
        return None

    return [
        Tool(
            "code_search",
            "Search a repository with a regular expression (git grep). Returns path:line: text.",
            _obj({"repo": repo_prop,
                  "pattern": {"type": "string", "description": "Extended regular expression."},
                  "glob": {"type": "string", "description": "Optional pathspec, e.g. '*.py'."},
                  "limit": {"type": "integer", "description": "Max matches (default 50)."}},
                 ["repo", "pattern"]),
            code.code_search, True, hint,
        ),
        Tool(
            "code_read",
            "Read a file from a repository with line numbers (at most 400 lines per call).",
            _obj({"repo": repo_prop,
                  "path": {"type": "string", "description": "Path relative to the repo root."},
                  "start": {"type": "integer", "description": "First line (default 1)."},
                  "end": {"type": "integer", "description": "Last line (optional)."}},
                 ["repo", "path"]),
            code.code_read, True, hint,
        ),
        Tool(
            "code_history",
            "Run git log, show or blame in a repository, e.g. args [\"log\", \"--oneline\", "
            "\"-n\", \"20\", \"--\", \"src/payments\"].",
            _obj({"repo": repo_prop,
                  "args": {"type": "array", "items": {"type": "string"},
                           "description": "git arguments starting with log, show or blame."}},
                 ["repo", "args"]),
            code.code_history, True, hint,
        ),
    ]


# --- memory -------------------------------------------------------------------

def _need_memory() -> Memory:
    if _memory is None:
        raise RuntimeError("memory store is not configured")
    return _memory


def _make_memory_tools() -> list[Tool]:
    def memory_search(text: str, limit: int = 10) -> str:
        found = _need_memory().search_findings(text, max(1, min(int(limit), 50)))
        if not found:
            return "No matching findings."
        return "\n".join(f"#{f.id} [{f.kind}] {f.summary} | evidence: {f.evidence}" for f in found)

    def memory_record(kind: str, category: str | None = None, summary: str | None = None,
                      evidence: str | None = None, finding_id: int | None = None,
                      action: str | None = None, metric_name: str | None = None,
                      metric_params: dict | None = None, baseline: str | None = None,
                      check_on: str | None = None) -> str:
        mem = _need_memory()
        if kind == "finding":
            missing = [n for n, v in (("category", category), ("summary", summary),
                                      ("evidence", evidence)) if not v]
            if missing:
                raise ToolInputError(f"a finding needs: {', '.join(missing)}")
            return f"Recorded finding #{mem.add_finding(category, summary, evidence)}"
        if kind == "recommendation":
            missing = [n for n, v in (("finding_id", finding_id), ("action", action),
                                      ("metric_name", metric_name), ("baseline", baseline),
                                      ("check_on", check_on)) if v in (None, "")]
            if missing:
                raise ToolInputError(f"a recommendation needs: {', '.join(missing)}")
            try:
                when = date.fromisoformat(check_on)
            except ValueError:
                raise ToolInputError("check_on must be a date like 2026-03-20") from None
            rid = mem.add_recommendation(int(finding_id), action, metric_name,
                                         metric_params or {}, baseline, when)
            return f"Recorded recommendation #{rid} (check on {when.isoformat()})"
        raise ToolInputError("kind must be 'finding' or 'recommendation'")

    def hint(exc: Exception, kwargs: dict) -> str | None:
        if isinstance(exc, ToolInputError):
            return (f"{exc}. A finding takes category, summary, evidence; a recommendation takes"
                    " finding_id, action, metric_name, metric_params, baseline, check_on.")
        if isinstance(exc, RuntimeError):
            return "memory is unavailable in this run; continue without it and say so."
        return None

    return [
        Tool(
            "memory_search",
            "Search earlier findings (summary, evidence, category) by text. Use before calling "
            "something new.",
            _obj({"text": {"type": "string"},
                  "limit": {"type": "integer", "description": "Max results (default 10)."}},
                 ["text"]),
            # Findings hold raw row values (monitor evidence) and model-quoted tool output.
            memory_search, True, hint,
        ),
        Tool(
            "memory_record",
            "Record a finding (kind='finding': category, summary, evidence) or a recommendation "
            "for an existing finding (kind='recommendation': finding_id, action, metric_name, "
            "metric_params, baseline, check_on as YYYY-MM-DD) so it is followed up.",
            _obj({"kind": {"type": "string", "enum": ["finding", "recommendation"]},
                  "category": {"type": "string", "description": "Finding category, e.g. payments."},
                  "summary": {"type": "string"},
                  "evidence": {"type": "string", "description": "Aggregates with sample sizes."},
                  "finding_id": {"type": "integer"},
                  "action": {"type": "string"},
                  "metric_name": {"type": "string", "description": "Named metric to re-check."},
                  "metric_params": {"type": "object"},
                  "baseline": {"type": "string"},
                  "check_on": {"type": "string", "description": "Date to re-check, YYYY-MM-DD."}},
                 ["kind"]),
            memory_record, False, hint,
        ),
    ]


# --- issues -------------------------------------------------------------------

def _make_issue_tool(profile: Profile) -> Tool:
    repos = list(profile.github.repos)
    default_repo = profile.github.default_repo or (repos[0] if repos else "")

    def github_issue(action: str, body: str, title: str | None = None,
                     number: int | None = None, repo: str | None = None) -> str:
        target = repo or default_repo
        if action == "create":
            if not title:
                raise ToolInputError("create needs a title")
            return github.create_issue(target, title, body)
        if action == "comment":
            if number is None:
                raise ToolInputError("comment needs the issue number")
            return github.comment_issue(target, int(number), body)
        raise ToolInputError("action must be 'create' or 'comment'")

    def hint(exc: Exception, kwargs: dict) -> str | None:
        if isinstance(exc, PermissionError):
            return f"use one of the allowed repositories: {', '.join(repos) or 'none'}."
        if isinstance(exc, ToolInputError):
            return f"{exc}; create takes title and body, comment takes number and body."
        if isinstance(exc, RuntimeError):
            return "issue filing is not configured; give the team the issue text instead."
        return "tell the team the issue could not be filed and include its text in your reply."

    return Tool(
        "github_issue",
        "Create an issue or comment on one, only because a team member asked to track this. "
        "Include evidence, probable cause and an acceptance check.",
        _obj({"action": {"type": "string", "enum": ["create", "comment"]},
              "title": {"type": "string"},
              "body": {"type": "string"},
              "number": {"type": "integer", "description": "Issue number for a comment."},
              "repo": {"type": "string", "enum": repos or [""],
                       "description": f"Default {default_repo or 'none'}."}},
             ["action", "body"]),
        github_issue, False, hint,
    )


def build_tools(profile: Profile, allow_issues: bool) -> list[Tool]:
    """All tools for a run; ``github_issue`` only in a human "track this" run and only
    when ``github.repos`` lists at least one repository."""
    out = [*_make_db_tools(profile), _make_log_tool(profile), *_make_code_tools(profile),
           *_make_memory_tools()]
    if allow_issues and profile.github.repos:
        out.append(_make_issue_tool(profile))
    return out
