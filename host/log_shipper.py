"""Ship scrubbed container logs to a directory the analyst container can read.

Standard library only; runs on the host from a systemd timer. It imports only
``scrub_vendored`` (a byte-identical copy of ``analyst/scrub.py``).
"""

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scrub_vendored import drop_bodies, scrub  # noqa: E402

CURSORS = ".cursors.json"
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CONT = re.compile(r'^(?:\s+\S.*|[\]\[{}(),\s]*|"[^"]*"\s*:.*)$')


def _is_continuation(text: str) -> bool:
    """True for pretty-printed body fragments (indented, brackets, "key": value)."""
    return bool(_CONT.fullmatch(text))


def _body_start(text: str) -> bool:
    t = text.strip()
    # An unclosed opener at end of line starts a pretty-printed structure.
    return bool(t) and (t[-1] in "{[" or (t[0] in "{[" and t[-1] == ","))


def docker_logs(container: str, since: str | None) -> str:
    """Run ``docker logs`` for one container; stderr is merged into the output."""
    cmd = ["docker", "logs", "--timestamps"]
    if since:
        cmd += ["--since", since]
    cmd.append(container)
    proc = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"docker logs {container} failed: {scrub(proc.stdout[:200])}")
    return proc.stdout


def _load_cursors(out: Path) -> dict[str, str]:
    try:
        return json.loads((out / CURSORS).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_cursors(out: Path, cursors: dict[str, str]) -> None:
    tmp = out / (CURSORS + ".tmp")
    tmp.write_text(json.dumps(cursors, sort_keys=True), encoding="utf-8")
    tmp.replace(out / CURSORS)


def _split(line: str) -> tuple[str | None, str]:
    head, sep, rest = line.partition(" ")
    if sep and len(head) >= 20 and head[:4].isdigit() and head[4] == "-" and "T" in head:
        return head, rest
    return None, line


def _purge(out: Path, retention_days: int, now: datetime) -> None:
    cutoff = (now - timedelta(days=retention_days)).date().isoformat()
    for path in out.glob("*/*.log"):
        if _DAY.fullmatch(path.stem) and path.stem < cutoff:
            path.unlink()


def _ship_one(name, cursor, raw, out, now):
    day = now.date().isoformat()
    last = cursor
    count = 0
    in_body = False
    handle = None
    try:
        for line in raw.splitlines():
            ts, text = _split(line)
            if ts is not None:
                if cursor and ts <= cursor:
                    continue
                day = ts[:10]
                if last is None or ts > last:
                    last = ts
            clean = drop_bodies(text)
            if clean is None or _body_start(text):
                in_body = True
                continue
            if in_body:
                if _is_continuation(text):
                    continue
                in_body = False
            if not clean.strip():
                continue
            if handle is None or handle[0] != day:
                if handle:
                    handle[1].close()
                (out / name).mkdir(parents=True, exist_ok=True)
                handle = (day, open(out / name / f"{day}.log", "a", encoding="utf-8"))
            handle[1].write((f"{ts} " if ts else "") + clean + "\n")
            count += 1
    finally:
        if handle:
            handle[1].close()
    return last, count


def ship(containers: list[str], out: Path, retention_days: int = 30,
         docker=docker_logs, now: datetime | None = None) -> dict[str, int]:
    """Append new scrubbed lines per container; return lines written per container.

    Delivery is at-least-once: the cursor is saved after each container's lines
    are written, so a crash between write and save can repeat lines, never lose them.
    """
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    cursors = _load_cursors(out)
    written: dict[str, int] = {}
    for name in containers:
        if "/" in name or ".." in name or not name:
            print(f"log_shipper: rejected container name {scrub(name)!r}", file=sys.stderr)
            continue
        cursor = cursors.get(name)
        try:
            raw = docker(name, cursor)
            last, count = _ship_one(name, cursor, raw, out, now)
            if last is not None:
                cursors[name] = last
            _save_cursors(out, cursors)
        except Exception as exc:  # one broken container must not stop the rest
            print(f"log_shipper: {name}: {scrub(str(exc))}", file=sys.stderr)
            continue
        written[name] = count
    try:
        _purge(out, retention_days, now)
    except OSError as exc:
        print(f"log_shipper: purge: {scrub(str(exc))}", file=sys.stderr)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--containers", required=True, help="comma-separated names")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--retention-days", type=int, default=30)
    args = parser.parse_args(argv)
    names = [c.strip() for c in args.containers.split(",") if c.strip()]
    ship(names, args.out, args.retention_days)
    return 0


if __name__ == "__main__":
    sys.exit(main())
