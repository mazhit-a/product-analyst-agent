"""Message formatting helpers: splitting for the chat limit and the /status text."""

from dataclasses import dataclass, field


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


def format_status(d: StatusData) -> str:
    lines = [
        f"Budget: ${d.spent:.2f} of ${d.cap:.2f} used this month",
        f"Last monitor run: {d.last_monitor or 'none yet'}",
        f"Last review: {d.last_review or 'none yet'}",
        "Last runs:",
    ]
    lines += [f"  {r}" for r in d.recent_runs] or ["  none yet"]
    lines.append(f"Errors in the last 24 h: {d.errors_24h}")
    lines.append(
        f"Alerts this month: {d.alerts} (\U0001F44D {d.thumbs_up}, \U0001F44E {d.thumbs_down})"
    )
    return "\n".join(lines)
