"""Message formatting helpers: splitting for the chat limit and the /status text."""

import html as _html
import json
import re as _re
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


# --- Markdown to Telegram HTML ---------------------------------------------------
# Models write Markdown; Telegram renders only a small HTML subset (b, i, s, code,
# pre, a, blockquote) and has no tables or headings. Convert what we can, flatten
# the rest, and escape everything else so stray "<" or "&" never breaks a message.


_FENCE = _re.compile(r"^\s*```")
_HEADING = _re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BULLET = _re.compile(r"^(\s*)[-*+]\s+(.*)$")
_TABLE_SEP = _re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_RULE = _re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_CODE = _re.compile(r"`([^`\n]+)`")
_LINK = _re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_BOLD = _re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
_ITALIC = _re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])"
                      r"|(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")
_STRIKE = _re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")


def _inline(text: str) -> str:
    """Escape ``text`` and convert inline Markdown (code, links, bold, italic, strike)."""
    codes: list[str] = []

    def keep_code(m: _re.Match) -> str:
        codes.append(f"<code>{_html.escape(m.group(1), quote=False)}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = _CODE.sub(keep_code, text)
    text = _html.escape(text, quote=False)
    text = _LINK.sub(lambda m: m.group(1), text)  # URLs were already filtered; keep the label
    text = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    text = _ITALIC.sub(lambda m: f"<i>{m.group(1) or m.group(2)}</i>", text)
    text = _STRIKE.sub(lambda m: f"<s>{m.group(1)}</s>", text)
    return _re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], text)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table(rows: list[str]) -> list[str]:
    """A Markdown table as bullet lines: "• first cell — header: value · header: value"."""
    body = [r for r in rows if not _TABLE_SEP.match(r)]
    if not body:
        return []
    has_header = len(rows) > 1 and bool(_TABLE_SEP.match(rows[1]))
    header = _cells(body[0]) if has_header else []
    out = []
    for row in body[1:] if has_header else body:
        cells = _cells(row)
        first = f"<b>{_inline(cells[0])}</b>" if cells and cells[0] else ""
        rest = []
        for i, cell in enumerate(cells[1:], start=1):
            if not cell or cell in ("-", "—"):
                continue
            name = header[i] if i < len(header) and header[i] else ""
            rest.append(f"{_inline(name)}: {_inline(cell)}" if name else _inline(cell))
        out.append("• " + " — ".join(p for p in (first, " · ".join(rest)) if p))
    return out


def to_telegram_html(text: str) -> str:
    """Convert model Markdown to the HTML subset Telegram accepts (``parse_mode=HTML``)."""
    out: list[str] = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            block = []
            i += 1
            while i < len(lines) and not _FENCE.match(lines[i]):
                block.append(lines[i])
                i += 1
            i += 1  # closing fence (or end of text)
            out.append(f"<pre>{_html.escape(chr(10).join(block), quote=False)}</pre>")
            continue
        if line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.extend(_table(rows))
            continue
        i += 1
        if m := _HEADING.match(line):
            out.append(f"<b>{_inline(m.group(1))}</b>")
        elif _RULE.match(line):
            out.append("")
        elif m := _BULLET.match(line):
            level = len(m.group(1).expandtabs(4)) // 2
            out.append(("    " * level) + ("• " if level == 0 else "◦ ") + _inline(m.group(2)))
        else:
            out.append(_inline(line))
    return "\n".join(out)


def strip_markdown(text: str) -> str:
    """Plain-text fallback: the HTML conversion with all tags removed and entities decoded."""
    return _html.unescape(_re.sub(r"</?(b|i|s|code|pre)>", "", to_telegram_html(text)))
