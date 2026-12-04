"""Ship scrubbed container logs to a directory the analyst container can read.

Standard library only; runs on the host from a systemd timer. It imports only
``scrub_vendored`` (a byte-identical copy of ``analyst/scrub.py``).
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scrub_vendored import drop_bodies  # noqa: E402

CURSORS = ".cursors.json"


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
        raise RuntimeError(f"docker logs {container} failed: {proc.stdout[:200]}")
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
        if path.stem < cutoff:
            path.unlink()


def ship(containers: list[str], out: Path, retention_days: int = 30,
         docker=docker_logs, now: datetime | None = None) -> dict[str, int]:
    """Append new scrubbed lines per container; return lines written per container."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    cursors = _load_cursors(out)
    written: dict[str, int] = {}
    for name in containers:
        cursor = cursors.get(name)
        try:
            raw = docker(name, cursor)
        except Exception as exc:  # one broken container must not stop the rest
            print(f"log_shipper: {name}: {exc}", file=sys.stderr)
            continue
        day = now.date().isoformat()
        last = cursor
        count = 0
        for line in raw.splitlines():
            ts, text = _split(line)
            if ts is not None:
                if cursor and ts <= cursor:
                    continue
                day = ts[:10]
                last = ts if last is None or ts > last else last
            elif cursor is None and last is None and not line.strip():
                continue
            clean = drop_bodies(line)
            if clean is None or not clean.strip():
                continue
            target = out / name
            target.mkdir(parents=True, exist_ok=True)
            with open(target / f"{day}.log", "a", encoding="utf-8") as fh:
                fh.write(clean + "\n")
            count += 1
        if last is not None:
            cursors[name] = last
        written[name] = count
    _save_cursors(out, cursors)
    _purge(out, retention_days, now)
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
