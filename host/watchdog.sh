#!/bin/sh
# Host watchdog for the product analyst agent. Run from host cron every 15 minutes:
#   */15 * * * * . /etc/analyst/watchdog.env && sh /opt/analyst/host/watchdog.sh
#
# If the agent's heartbeat file (written after every monitor pass into the
# bind-mounted data directory) is older than 60 minutes or missing, and no warning
# was sent in the last 6 hours, it sends one Telegram message to the first chat.
#
# Environment:
#   ANALYST_TELEGRAM_TOKEN   bot token (required; never printed)
#   ANALYST_CHAT_IDS         chat ids, comma separated; the first one is used (required)
#   ANALYST_DATA_DIR         host path of the data directory (default /srv/analyst/data)
#   WATCHDOG_STATE_FILE      when the last warning was sent (default $HOME/.analyst-watchdog)
#   WATCHDOG_STALE_MIN       heartbeat age that counts as silent (default 60)
#   WATCHDOG_REPEAT_MIN      minimum minutes between warnings (default 360)
#
# Needs POSIX sh, find with -mmin (GNU and BSD both have it) and curl.

set -u

token="${ANALYST_TELEGRAM_TOKEN:-}"
chat="${ANALYST_CHAT_IDS:-}"
chat="${chat%%,*}"
chat="${chat%%;*}"
data_dir="${ANALYST_DATA_DIR:-/srv/analyst/data}"
state="${WATCHDOG_STATE_FILE:-${HOME:-/tmp}/.analyst-watchdog}"
stale="${WATCHDOG_STALE_MIN:-60}"
repeat="${WATCHDOG_REPEAT_MIN:-360}"
beat="$data_dir/heartbeat"

if [ -z "$token" ] || [ -z "$chat" ]; then
    echo "watchdog: ANALYST_TELEGRAM_TOKEN and ANALYST_CHAT_IDS must be set" >&2
    exit 2
fi

# Fresh heartbeat: the agent is alive.
if [ -f "$beat" ] && [ -z "$(find "$beat" -mmin +"$stale" 2>/dev/null)" ]; then
    exit 0
fi

# Warned recently: stay quiet.
if [ -f "$state" ] && [ -z "$(find "$state" -mmin +"$repeat" 2>/dev/null)" ]; then
    exit 0
fi

if [ -f "$beat" ]; then
    detail="its last heartbeat is more than $stale minutes old"
else
    detail="no heartbeat file was found at $beat"
fi
text="Product analyst agent looks silent: $detail. Check the container (docker compose ps, docker compose logs). Next warning in at most $((repeat / 60)) h if it stays silent."

# The URL (with the token) goes to curl on stdin as a config line, so it never
# appears in the process list, in this script's output or in curl's errors.
if printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" \
    | curl -sS -f -m 20 -K - \
        --data-urlencode "chat_id=$chat" \
        --data-urlencode "text=$text" \
        --data-urlencode "disable_web_page_preview=true" >/dev/null 2>&1
then
    mkdir -p "$(dirname "$state")" && touch "$state"
    echo "watchdog: warning sent"
else
    echo "watchdog: could not send the warning (will retry on the next run)" >&2
    exit 1
fi
