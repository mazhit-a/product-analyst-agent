"""``logs_search``: read shipped, already-scrubbed container logs."""

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

_logs_dir: Path | None = None
_allowed: frozenset[str] = frozenset()


def configure(logs_dir: Path, profile) -> None:
    """Set the log directory and the container allowlist from the profile."""
    global _logs_dir, _allowed
    _logs_dir = Path(logs_dir)
    _allowed = frozenset(profile.logs.containers)


def _parse_ts(ts: str) -> datetime | None:
    # Docker emits nanoseconds; datetime accepts at most microseconds.
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})", ts)
    if not m:
        return None
    frac = (m.group(2) or "0")[:6].ljust(6, "0")
    tz = "+00:00" if m.group(3) == "Z" else m.group(3)
    return datetime.fromisoformat(f"{m.group(1)}.{frac}{tz}")


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _fmt_span(a: datetime, b: datetime) -> str:
    if a.date() != b.date():
        return f"{a:%Y-%m-%d %H:%M:%S}..{b:%Y-%m-%d %H:%M:%S}"
    return f"{a:%H:%M:%S}..{b:%H:%M:%S}"


def logs_search(container: str, since: datetime, until: datetime,
                pattern: str | None = None, limit: int = 200,
                fmt: str = "concise") -> str:
    if _logs_dir is None or container not in _allowed or "/" in container or ".." in container:
        raise PermissionError(f"container not allowed: {container}")
    since, until = _utc(since), _utc(until)
    try:
        rx = re.compile(pattern) if pattern else None
    except re.error:
        rx = re.compile(re.escape(pattern))
    cdir = _logs_dir / container
    day = since.date()
    entries: list[tuple[str, str]] = []  # (timestamp, text)
    while day <= until.date():
        path = cdir / f"{day.isoformat()}.log"
        if path.is_file():
            keep = False
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                head, _, rest = line.partition(" ")
                ts = _parse_ts(head)
                if ts is not None:
                    keep = since <= ts <= until
                    ts_s, text = head, rest
                else:
                    ts_s, text = "", line
                if keep and (rx is None or rx.search(text)):
                    entries.append((ts_s, text))
        day += timedelta(days=1)
    if not entries:
        return "No matching log lines."
    if fmt == "detailed":
        lines = [f"{t} {x}".strip() for t, x in entries[:limit]]
        extra = len(entries) - len(lines)
    else:
        counts = Counter(x for _, x in entries)
        span: dict[str, list[datetime]] = {}
        for t, x in entries:
            ts = _parse_ts(t)
            if ts is not None:
                span.setdefault(x, []).append(ts)
        uniq = list(counts)
        lines = []
        for x in uniq[:limit]:
            line = f"{x} x{counts[x]}" if counts[x] > 1 else x
            if x in span:
                line += f" ({_fmt_span(min(span[x]), max(span[x]))})"
            lines.append(line)
        extra = len(uniq) - len(lines)
    if extra > 0:
        lines.append(f"... {extra} more not shown (raise limit or narrow the filter)")
    return "\n".join(lines)
