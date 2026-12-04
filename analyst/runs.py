"""Run records for every agent invocation, with an OpenTelemetry-style export."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from analyst._db import connect

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    config_version TEXT NOT NULL,
    model TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_write INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    iterations INTEGER NOT NULL DEFAULT 0,
    tools TEXT NOT NULL DEFAULT '[]',
    tool_errors INTEGER NOT NULL DEFAULT 0,
    stop_reason TEXT,
    error TEXT
);
"""


@dataclass(frozen=True)
class RunRecord:
    id: int
    kind: str
    config_version: str
    model: str
    started_at: str
    finished_at: str | None
    input_tokens: int
    output_tokens: int
    cache_read: int
    cache_write: int
    cost: float
    iterations: int
    tools: list[str]
    tool_errors: int
    stop_reason: str | None
    error: str | None


def _record(row) -> RunRecord:
    d = dict(row)
    d["tools"] = json.loads(d["tools"])
    return RunRecord(**d)


class RunRecorder:
    def __init__(self, memory_path: str | Path):
        self.path = Path(memory_path)
        with self._conn():
            pass

    def _conn(self):
        return connect(self.path, _SCHEMA)

    def start(self, kind: str, config_version: str, model: str) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO runs (kind, config_version, model, started_at) VALUES (?,?,?,?)",
                (kind, config_version, model, datetime.now(UTC).isoformat()),
            )
            return cur.lastrowid

    def finish(
        self,
        run_id: int,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_read: int,
        cache_write: int,
        cost: float,
        iterations: int,
        tools: list[str],
        tool_errors: int,
        stop_reason: str | None,
        error: str | None = None,
    ) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE runs SET finished_at=?, input_tokens=?, output_tokens=?,"
                " cache_read=?, cache_write=?, cost=?, iterations=?, tools=?,"
                " tool_errors=?, stop_reason=?, error=? WHERE id=?",
                (
                    datetime.now(UTC).isoformat(),
                    input_tokens,
                    output_tokens,
                    cache_read,
                    cache_write,
                    cost,
                    iterations,
                    json.dumps(tools),
                    tool_errors,
                    stop_reason,
                    error,
                    run_id,
                ),
            )

    def get(self, run_id: int) -> RunRecord:
        with self._conn() as c:
            row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return _record(row)

    def recent(self, n: int) -> list[RunRecord]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [_record(r) for r in rows]

    def to_otel(self, run_id: int) -> dict:
        r = self.get(run_id)
        return {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.request.model": r.model,
            "gen_ai.usage.input_tokens": r.input_tokens,
            "gen_ai.usage.output_tokens": r.output_tokens,
            "gen_ai.response.finish_reasons": [r.stop_reason] if r.stop_reason else [],
        }
