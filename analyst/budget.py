"""Monthly spend ledger: cost from token usage, warning and cap decisions."""

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from analyst._db import connect, iso, utc
from analyst.profile import Profile

_SCHEMA = """
CREATE TABLE IF NOT EXISTS budget_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    month TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    cost REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS budget_ledger_month ON budget_ledger (month);
CREATE TABLE IF NOT EXISTS budget_warned (month TEXT PRIMARY KEY);
"""


@dataclass(frozen=True)
class Prices:
    """USD per million tokens.

    With ``long_prompt_threshold`` and ``long`` set, a call whose prompt (input +
    cache read + cache write tokens) exceeds the threshold is priced at ``long``.
    """

    input: float = 4.0
    output: float = 20.0
    cache_read: float = 0.2
    cache_write: float = 8.0
    long_prompt_threshold: int | None = None
    long: "Prices | None" = None


def month_key(value: datetime | date | str) -> str:
    """Calendar month (UTC) as ``YYYY-MM``; strings pass through."""
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        value = utc(value)
    return f"{value.year:04d}-{value.month:02d}"


def _n(usage, name: str) -> int:
    return getattr(usage, name, None) or 0


class Budget:
    def __init__(self, memory_path: str | Path, profile: Profile, prices: Prices = Prices()):
        self.path = Path(memory_path)
        self.monthly_usd = profile.budget.monthly_usd
        self.warn_ratio = profile.budget.warn_ratio
        self.prices = prices
        with self._conn():
            pass

    def _conn(self):
        return connect(self.path, _SCHEMA)

    def cost_of(self, usage, prices: Prices | None = None) -> float:
        p = prices or self.prices
        prompt = (
            _n(usage, "input_tokens")
            + _n(usage, "cache_read_input_tokens")
            + _n(usage, "cache_creation_input_tokens")
        )
        if p.long is not None and p.long_prompt_threshold is not None:
            if prompt > p.long_prompt_threshold:
                p = p.long
        return (
            _n(usage, "input_tokens") * p.input
            + _n(usage, "output_tokens") * p.output
            + _n(usage, "cache_read_input_tokens") * p.cache_read
            + _n(usage, "cache_creation_input_tokens") * p.cache_write
        ) / 1_000_000

    def record(
        self, usage, run_id: int | None, now: datetime, prices: Prices | None = None
    ) -> float:
        cost = self.cost_of(usage, prices)
        with self._conn() as c:
            c.execute(
                "INSERT INTO budget_ledger (run_id, month, recorded_at, cost) VALUES (?,?,?,?)",
                (run_id, month_key(now), iso(now), cost),
            )
        return cost

    def spent(self, month: datetime | date | str) -> float:
        with self._conn() as c:
            row = c.execute(
                "SELECT COALESCE(SUM(cost), 0) FROM budget_ledger WHERE month=?",
                (month_key(month),),
            ).fetchone()
        return float(row[0])

    def mode(self, now: datetime) -> Literal["normal", "capped"]:
        return "capped" if self.spent(now) >= self.monthly_usd else "normal"

    def should_warn(self, now: datetime) -> bool:
        """True once per calendar month, when spend first reaches the warn ratio."""
        month = month_key(now)
        if self.spent(month) < self.monthly_usd * self.warn_ratio:
            return False
        with self._conn() as c:
            cur = c.execute("INSERT OR IGNORE INTO budget_warned (month) VALUES (?)", (month,))
            return cur.rowcount == 1
