"""Message formatting helpers: splitting for the chat limit and the /status text."""

import json
from dataclasses import dataclass, field

from analyst.scrub import scrub


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split ``text`` into non-empty chunks of at most ``limit`` characters.

    Prefers breaking at a blank line, then a newline, then a space, else cuts hard.
    """
    if limit < 1:
        raise ValueError("limit must be positive")
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        window = rest[: limit + 1]
        cut = next(
            (i for i in (window.rfind(sep, 1) for sep in ("\n\n", "\n", " ")) if i > 0), limit
        )
        head = rest[:cut]
        rest = rest[cut:]
        if cut != limit:
            rest = rest.lstrip()
        if head.strip():
            chunks.append(head if cut == limit else head.rstrip())
    if rest.strip():
        chunks.append(rest)
    return chunks


@dataclass
class StatusData:
    spent: float
    cap: float
    last_monitor: str | None
    last_review: str | None
    recent_runs: list[str] = field(default_factory=list)
    errors_24h: int = 0
    alerts: int = 0
    thumbs_up: int = 0
    thumbs_down: int = 0
    monitors: list[str] = field(default_factory=list)


def format_status(d: StatusData) -> str:
    lines = [
        f"Budget: ${d.spent:.2f} of ${d.cap:.2f} used this month",
        f"Last monitor run: {d.last_monitor or 'none yet'}",
        f"Last review: {d.last_review or 'none yet'}",
        "Last runs:",
    ]
    lines += [f"  {r}" for r in d.recent_runs] or ["  none yet"]
    lines += d.monitors
    lines.append(f"Errors in the last 24 h: {d.errors_24h}")
    lines.append(
        f"Alerts this month: {d.alerts} (\U0001F44D {d.thumbs_up}, \U0001F44E {d.thumbs_down})"
    )
    return "\n".join(lines)


def monitor_health_lines(memory) -> list[str]:
    """Monitor health from memory meta ``monitor_health`` (``/status`` and the review)."""
    raw = memory.get_meta("monitor_health")
    health = json.loads(raw) if raw else {}
    if not health:
        return ["Monitors: no pass recorded yet"]
    failing = {n: h for n, h in health.items() if h.get("failures")}
    lines = [f"Monitors: {len(health) - len(failing)} ok, {len(failing)} failing"]
    for name, h in sorted(failing.items()):
        lines.append(
            f"  {name}: {h['failures']} failed passes in a row, last success "
            f"{(h.get('last_success') or 'never')[:16]}, last error: "
            f"{scrub(h.get('last_error') or '')[:120]}"
        )
    return lines
