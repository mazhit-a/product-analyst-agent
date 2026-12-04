"""Long-lived agent memory: alerts, findings, recommendations, threads, feedback."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from analyst._db import connect, iso, utc

THREAD_TURNS = 20

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL,
    message_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    issue_url TEXT,
    evidence TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS alerts_fp ON alerts (fingerprint, created_at);
CREATE INDEX IF NOT EXISTS alerts_msg ON alerts (message_id);
CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    metric_params TEXT NOT NULL,
    baseline TEXT NOT NULL,
    check_on TEXT NOT NULL,
    outcome TEXT
);
CREATE TABLE IF NOT EXISTS thread_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    root TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS thread_idx ON thread_turns (chat_id, root, id);
CREATE TABLE IF NOT EXISTS feedback_votes (
    message_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    run_id INTEGER,
    value INTEGER NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bot_messages (
    chat_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    root TEXT NOT NULL,
    run_id INTEGER,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS pending_alerts (
    fingerprint TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    headline TEXT NOT NULL,
    evidence TEXT NOT NULL,
    run_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS thread_notices (
    chat_id TEXT NOT NULL,
    root TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (chat_id, root, kind)
);
"""


@dataclass(frozen=True)
class Alert:
    id: int
    fingerprint: str
    message_id: str
    summary: str
    created_at: str
    issue_url: str | None
    evidence: str = ""


@dataclass(frozen=True)
class PendingAlert:
    """An investigated alert whose post has not succeeded yet."""

    fingerprint: str
    text: str
    headline: str
    evidence: str
    run_id: int | None
    created_at: str


@dataclass(frozen=True)
class Finding:
    id: int
    kind: str
    summary: str
    evidence: str


@dataclass(frozen=True)
class Recommendation:
    id: int
    finding_id: int
    action: str
    metric_name: str
    metric_params: dict
    baseline: str
    check_on: date
    outcome: str | None


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class Memory:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        with self._conn() as c:
            # Stores created before alerts kept their evidence.
            cols = {r["name"] for r in c.execute("PRAGMA table_info(alerts)")}
            if "evidence" not in cols:
                c.execute("ALTER TABLE alerts ADD COLUMN evidence TEXT NOT NULL DEFAULT ''")

    def _conn(self):
        return connect(self.path, _SCHEMA)

    # alerts
    def seen_alert(self, fingerprint: str, cooldown: timedelta | float, now: datetime) -> bool:
        if not isinstance(cooldown, timedelta):
            cooldown = timedelta(seconds=cooldown)
        since = iso(utc(now) - cooldown)
        with self._conn() as c:
            row = c.execute(
                "SELECT 1 FROM alerts WHERE fingerprint=? AND created_at>=? LIMIT 1",
                (fingerprint, since),
            ).fetchone()
        return row is not None

    def record_alert(self, fingerprint: str, message_id: str, summary: str, now: datetime,
                     evidence: str = "") -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO alerts (fingerprint, message_id, summary, created_at, evidence)"
                " VALUES (?,?,?,?,?)",
                (fingerprint, str(message_id), summary, iso(now), evidence),
            )
            return cur.lastrowid

    def save_pending_alert(self, fingerprint: str, text: str, headline: str, evidence: str,
                           run_id: int | None, now: datetime) -> None:
        """Keep an investigated alert until its post succeeds (no second model run)."""
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO pending_alerts"
                " (fingerprint, text, headline, evidence, run_id, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (fingerprint, text, headline, evidence, run_id, iso(now)),
            )

    def pending_alert(self, fingerprint: str) -> PendingAlert | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM pending_alerts WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
        return PendingAlert(**dict(row)) if row else None

    def drop_pending_alert(self, fingerprint: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM pending_alerts WHERE fingerprint=?", (fingerprint,))

    def alert_by_message(self, message_id: str) -> Alert | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM alerts WHERE message_id=? ORDER BY id DESC LIMIT 1",
                (str(message_id),),
            ).fetchone()
        return Alert(**dict(row)) if row else None

    def link_issue(self, alert_id: int, url: str) -> bool:
        """Link an issue to an alert unless one is linked already; True if linked now."""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE alerts SET issue_url=? WHERE id=? AND issue_url IS NULL", (url, alert_id)
            )
            return cur.rowcount == 1

    # findings and recommendations
    def add_finding(self, kind: str, summary: str, evidence: str) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO findings (kind, summary, evidence) VALUES (?,?,?)",
                (kind, summary, evidence),
            )
            return cur.lastrowid

    def search_findings(self, text: str, limit: int = 10) -> list[Finding]:
        pat = _like(text)
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM findings WHERE summary LIKE ? ESCAPE '\\'"
                " OR evidence LIKE ? ESCAPE '\\' OR kind LIKE ? ESCAPE '\\'"
                " ORDER BY id DESC LIMIT ?",
                (pat, pat, pat, limit),
            ).fetchall()
        return [Finding(**dict(r)) for r in rows]

    def findings_after(self, after_id: int, limit: int) -> tuple[list[Finding], int]:
        """Oldest-first findings with id > ``after_id`` (at most ``limit``) and the total count."""
        with self._conn() as c:
            total = c.execute(
                "SELECT COUNT(*) FROM findings WHERE id>?", (after_id,)
            ).fetchone()[0]
            rows = c.execute(
                "SELECT * FROM findings WHERE id>? ORDER BY id LIMIT ?", (after_id, limit)
            ).fetchall()
        return [Finding(**dict(r)) for r in rows], total

    def add_recommendation(
        self,
        finding_id: int,
        action: str,
        metric_name: str,
        metric_params: dict,
        baseline: str,
        check_on: date,
    ) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO recommendations (finding_id, action, metric_name,"
                " metric_params, baseline, check_on) VALUES (?,?,?,?,?,?)",
                (
                    finding_id,
                    action,
                    metric_name,
                    json.dumps(metric_params),
                    baseline,
                    check_on.isoformat(),
                ),
            )
            return cur.lastrowid

    @staticmethod
    def _rec(row: sqlite3.Row) -> Recommendation:
        d = dict(row)
        d["metric_params"] = json.loads(d["metric_params"])
        d["check_on"] = date.fromisoformat(d["check_on"])
        return Recommendation(**d)

    def due_recommendations(self, today: date) -> list[Recommendation]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM recommendations WHERE outcome IS NULL AND check_on<=?"
                " ORDER BY check_on, id",
                (today.isoformat(),),
            ).fetchall()
        return [self._rec(r) for r in rows]

    def close_recommendation(self, rec_id: int, outcome: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE recommendations SET outcome=? WHERE id=?", (outcome, rec_id))

    # threads and feedback
    def thread_history(self, chat_id: str, root: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT role, text FROM thread_turns WHERE chat_id=? AND root=?"
                " ORDER BY id DESC LIMIT ?",
                (str(chat_id), str(root), THREAD_TURNS),
            ).fetchall()
        return [{"role": r["role"], "text": r["text"]} for r in reversed(rows)]

    def append_thread(self, chat_id: str, root: str, role: str, text: str) -> None:
        chat_id, root = str(chat_id), str(root)
        with self._conn() as c:
            c.execute(
                "INSERT INTO thread_turns (chat_id, root, role, text) VALUES (?,?,?,?)",
                (chat_id, root, role, text),
            )
            c.execute(
                "DELETE FROM thread_turns WHERE chat_id=? AND root=? AND id NOT IN"
                " (SELECT id FROM thread_turns WHERE chat_id=? AND root=?"
                " ORDER BY id DESC LIMIT ?)",
                (chat_id, root, chat_id, root, THREAD_TURNS),
            )

    def add_feedback(
        self, message_id: str, run_id: int | None, value: int, user_id: int = 0
    ) -> None:
        """Record a user's current vote on a message; replaces that user's earlier vote."""
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO feedback_votes (message_id, user_id, run_id, value)"
                " VALUES (?,?,?,?)",
                (str(message_id), user_id, run_id, value),
            )

    def remove_feedback(self, message_id: str, user_id: int = 0) -> None:
        with self._conn() as c:
            c.execute(
                "DELETE FROM feedback_votes WHERE message_id=? AND user_id=?",
                (str(message_id), user_id),
            )

    # key/value metadata
    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)", (key, value))

    def get_meta(self, key: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    # bot messages, once-per-thread notices and alert statistics (chat adapter)
    def record_bot_message(
        self, chat_id: str, message_id: str, root: str, run_id: int | None = None
    ) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO bot_messages (chat_id, message_id, root, run_id)"
                " VALUES (?,?,?,?)",
                (str(chat_id), str(message_id), str(root), run_id),
            )

    def bot_message(self, chat_id: str, message_id: str) -> tuple[str, int | None] | None:
        """``(thread root, run id)`` of a message the bot posted, or None."""
        with self._conn() as c:
            row = c.execute(
                "SELECT root, run_id FROM bot_messages WHERE chat_id=? AND message_id=?",
                (str(chat_id), str(message_id)),
            ).fetchone()
        return (row["root"], row["run_id"]) if row else None

    def mark_notice(self, chat_id: str, root: str, kind: str) -> bool:
        """Record that a notice was sent in a thread; True only the first time."""
        with self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO thread_notices (chat_id, root, kind) VALUES (?,?,?)",
                (str(chat_id), str(root), kind),
            )
            return cur.rowcount == 1

    def clear_notice(self, chat_id: str, root: str, kind: str) -> None:
        with self._conn() as c:
            c.execute(
                "DELETE FROM thread_notices WHERE chat_id=? AND root=? AND kind=?",
                (str(chat_id), str(root), kind),
            )

    def alert_stats(self, since: datetime) -> tuple[int, int, int]:
        """``(alerts, thumbs up, thumbs down)`` for alerts created at or after ``since``."""
        with self._conn() as c:
            n = c.execute(
                "SELECT COUNT(*) FROM alerts WHERE created_at>=?", (iso(since),)
            ).fetchone()[0]
            rows = c.execute(
                "SELECT f.value AS value, COUNT(*) AS n FROM feedback_votes f"
                " JOIN alerts a ON a.message_id=f.message_id AND a.created_at>=?"
                " GROUP BY f.value",
                (iso(since),),
            ).fetchall()
        counts = {r["value"]: r["n"] for r in rows}
        return n, counts.get(1, 0), counts.get(-1, 0)
