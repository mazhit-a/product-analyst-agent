#!/bin/sh
# Host watchdog for the product analyst agent. Run from host cron every 15 minutes:
#   */15 * * * * sh /opt/analyst/host/watchdog.sh --env-file /etc/analyst/watchdog.env
#
# The env file holds plain KEY=value lines (the same format as the container's env
# file); the script sources it with every variable exported. A path as the only
# argument works too. Without an env file the variables come from the environment.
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

fail() {
    echo "watchdog: $*" >&2
    exit 2
}

env_file=""
case "${1:-}" in
    --env-file) [ $# -ge 2 ] || fail "--env-file needs a path"; env_file="$2" ;;
    --env-file=*) env_file="${1#--env-file=}" ;;
    -*) fail "unknown option $1 (usage: watchdog.sh [--env-file FILE])" ;;
    "") ;;
    *) env_file="$1" ;;
esac
if [ -n "$env_file" ]; then
    [ -f "$env_file" ] && [ -r "$env_file" ] || fail "cannot read the env file $env_file"
    # "." searches PATH for a bare name: always give it a path.
    case "$env_file" in */*) ;; *) env_file="./$env_file" ;; esac
    set -a
    . "$env_file"
    set +a
fi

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
    fail "ANALYST_TELEGRAM_TOKEN and ANALYST_CHAT_IDS must be set"
fi
case "$chat" in
    ''|-|*[!0-9-]*|?*-*) fail "ANALYST_CHAT_IDS must start with a numeric chat id" ;;
esac
for pair in "WATCHDOG_STALE_MIN=$stale" "WATCHDOG_REPEAT_MIN=$repeat"; do
    value="${pair#*=}"
    case "$value" in
        ''|*[!0-9]*) fail "${pair%%=*} must be a positive whole number of minutes" ;;
    esac
    [ "$value" -gt 0 ] || fail "${pair%%=*} must be a positive whole number of minutes"
done

# older_than FILE MINUTES: true if FILE was modified more than MINUTES ago.
# A failing find (unreadable directory, bad argument) stops the script loudly
# instead of being mistaken for a fresh file.
older_than() {
    out=$(find "$1" -prune -mmin +"$2" 2>&1) || fail "cannot check the age of $1: $out"
    [ -n "$out" ]
}

# Fresh heartbeat: the agent is alive.
if [ -f "$beat" ] && ! older_than "$beat" "$stale"; then
    exit 0
fi

# Warned recently: stay quiet.
if [ -f "$state" ] && ! older_than "$state" "$repeat"; then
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
