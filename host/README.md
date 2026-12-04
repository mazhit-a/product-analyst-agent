# Host log shipper

`log_shipper.py` runs on the Docker host (the analyst container has no Docker
socket). It reads `docker logs` for the listed containers, drops request/response
bodies, scrubs personal data and secrets, and appends lines to
`<out>/<container>/<YYYY-MM-DD>.log`. A cursor file (`<out>/.cursors.json`) records
the last shipped timestamp; files older than the retention window are deleted.
Mount `<out>` read-only into the analyst container.

It uses only the Python standard library and `scrub_vendored.py`, which must stay
byte-identical to `analyst/scrub.py` (a test enforces this; refresh with
`cp analyst/scrub.py host/scrub_vendored.py`).

```
python3 /opt/analyst-host/log_shipper.py \
    --containers my-api,my-worker --out /var/lib/analyst/logs --retention-days 30
```

## systemd units (placeholders: adjust names and paths)

`/etc/systemd/system/analyst-log-shipper.service`

```ini
[Unit]
Description=Ship scrubbed container logs for the analyst
After=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/analyst-host/log_shipper.py \
    --containers my-api,my-worker \
    --out /var/lib/analyst/logs \
    --retention-days 30
```

`/etc/systemd/system/analyst-log-shipper.timer`

```ini
[Unit]
Description=Run the analyst log shipper every minute

[Timer]
OnCalendar=minutely
AccuracySec=10s
Persistent=true

[Install]
WantedBy=timers.target
```

Enable with `systemctl enable --now analyst-log-shipper.timer`. The container list
here must be a superset of `[logs] containers` in the profile; `logs_search` only
reads containers the profile lists.

## Watchdog

`watchdog.sh` warns the team chat when the agent's heartbeat is missing or older than
60 minutes (at most once per 6 hours). Run it from cron with an env file of plain
`KEY=value` lines; the script sources and exports it itself:

```
*/15 * * * * sh /opt/analyst/host/watchdog.sh --env-file /etc/analyst/watchdog.env
```

See [operations](../docs/operations.md#host-watchdog) for the variables.

## Delivery semantics

Delivery is at-least-once. Each container's cursor is saved right after its lines
are written, so a crash between the write and the cursor save can duplicate a few
lines on the next run but never loses any. A failing container (docker error or
OSError) is skipped and reported on stderr; the others still ship.
