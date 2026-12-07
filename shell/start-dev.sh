#!/usr/bin/env bash
# Start EVERYTHING on one laptop for development / testing (debug mode, SQLite, no PostgreSQL needed):
#   Master (Accounts + sync API)  http://127.0.0.1:8000   admin / admin123
#   Counter T5 (all companies)    http://127.0.0.1:8100   biller / biller123
#   + the counter's sync worker
# Data lives in var/dev/. First start creates it with demo data.
#
#   shell/start-dev.sh           start (code changes reload automatically)
#   shell/start-dev.sh --reset   wipe var/dev and start again with fresh demo data
#   shell/start-dev.sh --dummy   wipe var/dev, demo data + ~6 weeks of dummy bills, purchases, receipts, expenses
#   shell/start-dev.sh --flush   wipe var/dev and start EMPTY: no companies, items, customers, counters or bills.
#                            Only login admin / admin123. Create your companies, counter T5 (secret t5secret)
#                            and users in Setup, then run shell/start-dev.sh again to start the counter too.
#
#   shell/start-dev.sh --stop-master   (other terminal) stop only the Master -> counter goes offline, keep billing
#   shell/start-dev.sh --master-only   (other terminal) start the Master again -> waiting bills sync
#
# Also runs on macOS (its old bash 3.2) — on an Intel / low-spec Mac use shell/start-dev-mac.sh.
# Optional settings (environment):  DEV_PYTHON=python3.12 (Python used to create .venv)
#   DEV_NORELOAD=1 (no auto-reload: less CPU, restart to pick up code changes)
#   DEV_SYNC_INTERVAL=3 (seconds between counter syncs)   DEV_OPEN_BROWSER=1 (open the app when ready)
set -euo pipefail

cd "$(dirname "$0")/.."   # scripts live in shell/, run from the project root
ROOT="$(pwd)"
DEV="${DEV_DIR:-$ROOT/var/dev}"   # DEV_DIR=… to use another folder (e.g. for testing)
MASTER_PORT="${MASTER_PORT:-8000}"
COUNTER_PORT="${COUNTER_PORT:-8100}"
TERMINAL="${DEV_TERMINAL:-T5}"                                       # counter code used on this laptop
TERMINAL_SECRET="${DEV_TERMINAL_SECRET:-$(echo "$TERMINAL" | tr 'A-Z' 'a-z')secret}"  # t5secret
SYNC_INTERVAL="${DEV_SYNC_INTERVAL:-3}"
RELOAD_ARG=""
[[ "${DEV_NORELOAD:-0}" == "1" ]] && RELOAD_ARG="--noreload"

kill_tree() {  # stop a process and everything it started (runserver's auto-reloader runs a child process)
    local child
    for child in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$child"; done
    kill -TERM "$1" 2>/dev/null || true
}

MODE=all
DUMMY=0
FLUSH=0
case "${1:-}" in
    --reset) echo "Wiping $DEV"; rm -rf "$DEV" ;;
    --dummy) echo "Wiping $DEV (fresh start with dummy data)"; rm -rf "$DEV"; DUMMY=1 ;;
    --flush) echo "Wiping $DEV (fresh start, no data at all)"; rm -rf "$DEV"; FLUSH=1 ;;
    --master-only) MODE=master ;;
    --stop-master)
        if [[ -f "$DEV/master.pid" ]]; then
            pid=$(cat "$DEV/master.pid")
            kill_tree "$pid"
            rm -f "$DEV/master.pid"; echo "Master stopped — the counter keeps billing offline."
        else
            echo "Master is not running (no $DEV/master.pid)."
        fi
        exit 0 ;;
    "") ;;
    *) echo "Usage: $0 [--reset | --dummy | --flush | --master-only | --stop-master]"; exit 2 ;;
esac

export MERDIBAN_DEBUG=1 PYTHONUNBUFFERED=1
unset MERDIBAN_DB MERDIBAN_SECRET_KEY  # debug -> SQLite, dev key

# (Re)create .venv when missing or broken — e.g. a folder copied from Linux to a Mac.
if ! "$ROOT/.venv/bin/python" -c "import django, waitress, whitenoise, rest_framework, requests" >/dev/null 2>&1; then
    echo "Creating Python environment (first run only, takes a few minutes)…"
    "${DEV_PYTHON:-python3}" -m venv --clear "$ROOT/.venv"
    "$ROOT/.venv/bin/pip" install -q --upgrade pip
    if ! "$ROOT/.venv/bin/pip" install -q -r "$ROOT/requirements.txt"; then
        # psycopg (PostgreSQL) has no wheel for some old machines; dev mode uses SQLite and doesn't need it.
        echo "Install failed — retrying without psycopg (not needed in dev, which uses SQLite)…"
        grep -v '^psycopg' "$ROOT/requirements.txt" > "$ROOT/.venv/requirements-nopg.txt"
        "$ROOT/.venv/bin/pip" install -q -r "$ROOT/.venv/requirements-nopg.txt"
    fi
fi
PY="$ROOT/.venv/bin/python"
mkdir -p "$DEV/master" "$DEV/counter-$TERMINAL"

master() { MERDIBAN_VAR_DIR="$DEV/master" DJANGO_SETTINGS_MODULE=merdiban.settings.master "$PY" manage.py "$@"; }
counter() { MERDIBAN_VAR_DIR="$DEV/counter-$TERMINAL" DJANGO_SETTINGS_MODULE=merdiban.settings.biller "$PY" manage.py "$@"; }

# Stop everything we started, however the script ends (Ctrl+C, closed terminal, kill).
PIDS=()
cleanup() {
    trap - EXIT INT TERM HUP
    echo; echo "Stopping…"
    for p in ${PIDS[@]+"${PIDS[@]}"}; do kill_tree "$p"; done   # (bash 3.2-safe when empty)
    # Safety net: anything we started that lost its parent (e.g. runserver's reloader child) still has
    # our process-group id, so stop that group's python servers too — but never this shell itself.
    local pg; pg=$(ps -o pgid= -p $$ | tr -d ' ')
    for p in $(ps -eo pid=,pgid=,args= | awk -v g="$pg" -v me="$$" '$2==g && $1!=me && /manage.py (runserver|sync_worker)/ {print $1}'); do
        kill -TERM "$p" 2>/dev/null || true
    done
    wait 2>/dev/null || true
    [[ "$(cat "$DEV/master.pid" 2>/dev/null)" == "${MASTER_PID:-x}" ]] && rm -f "$DEV/master.pid"
    return 0
}
trap cleanup EXIT INT TERM HUP

wait_for() {  # wait until a URL answers (max ~30 s)
    for _ in $(seq 1 60); do
        "$PY" -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1], timeout=1)" "$1" 2>/dev/null && return 0
        sleep 0.5
    done
    echo "Timed out waiting for $1 — see the logs in $DEV"; return 1
}

# ---------------------------------------------------------------- Master
echo "Master: preparing database…"
master migrate --noinput -v 0
if [[ "$FLUSH" == "1" ]]; then
    # Empty start: only an admin login, nothing else. The .empty marker stops demo data appearing later.
    master shell -c "
from django.contrib.auth import get_user_model
get_user_model().objects.create_superuser('admin', '', 'admin123', first_name='Admin')
" && touch "$DEV/master/.empty"
    echo "Empty database ready. Login: admin / admin123"
elif [[ ! -f "$DEV/master/.seeded" && ! -f "$DEV/master/.empty" ]]; then
    master seed_demo && touch "$DEV/master/.seeded"
fi
if [[ "$DUMMY" == "1" ]]; then
    echo "Creating dummy data (about 20 seconds)…"
    master seed_dummy
fi
master runserver $RELOAD_ARG "127.0.0.1:$MASTER_PORT" >> "$DEV/master.log" 2>&1 &
MASTER_PID=$!; PIDS+=($MASTER_PID); echo $MASTER_PID > "$DEV/master.pid"
wait_for "http://127.0.0.1:$MASTER_PORT/login/"

COUNTER_NOTE=""
if [[ "$MODE" == "all" ]] && ! master shell -c "
import sys
from masters.models import Terminal
t = Terminal.objects.filter(code='$TERMINAL').first()
sys.exit(0 if t and t.secret_hash and t.check_secret('$TERMINAL_SECRET') and t.companies.exists() else 1)
" >/dev/null 2>&1; then
    # The counter can only start once the Master knows it (empty start, or counter not set up yet).
    MODE=master
    COUNTER_NOTE="Counter not started: in Setup > Counters create counter $TERMINAL with secret $TERMINAL_SECRET,
    tick its companies, then run shell/start-dev.sh again (no --flush)."
fi

if [[ "$MODE" == "all" ]]; then
    # ------------------------------------------------------------ Counter
    echo "Counter $TERMINAL: preparing database…"
    counter migrate --noinput -v 0
    counter biller_setup --if-needed --master "http://127.0.0.1:$MASTER_PORT" \
        --terminal "$TERMINAL" --secret "$TERMINAL_SECRET"
    counter runserver $RELOAD_ARG "127.0.0.1:$COUNTER_PORT" >> "$DEV/counter.log" 2>&1 &
    PIDS+=($!)
    counter sync_worker $RELOAD_ARG --interval "$SYNC_INTERVAL" >> "$DEV/sync.log" 2>&1 &
    PIDS+=($!)
    wait_for "http://127.0.0.1:$COUNTER_PORT/login/"
fi

COUNTER_LOGIN="biller / biller123"
[[ -f "$DEV/master/.empty" ]] && COUNTER_LOGIN="the users you create in Setup > Users"
cat <<EOF

  ┌───────────────────────────────────────────────────────────────────────┐
    Master   (Accounts)   http://127.0.0.1:$MASTER_PORT      admin  / admin123
EOF
[[ "$MODE" == "all" ]] && cat <<EOF
    Counter $TERMINAL (billing)  http://127.0.0.1:$COUNTER_PORT      $COUNTER_LOGIN
    Sync worker every $SYNC_INTERVAL s — offline test: shell/start-dev.sh --stop-master
EOF
[[ -n "$COUNTER_NOTE" ]] && cat <<EOF
    $COUNTER_NOTE
EOF
cat <<EOF
    Logs: ${DEV#$ROOT/}/*.log          Ctrl+C stops everything
  └───────────────────────────────────────────────────────────────────────┘

EOF

# Wait until a program stops (or Ctrl+C); then cleanup stops the rest.
# With the counter running, stopping only the Master (offline test) does not end this script.
if [[ "${DEV_OPEN_BROWSER:-0}" == "1" ]]; then
    APP_URL="http://127.0.0.1:$MASTER_PORT"; [[ "$MODE" == "all" ]] && APP_URL="http://127.0.0.1:$COUNTER_PORT"
    if command -v open >/dev/null 2>&1 && [[ "$(uname)" == "Darwin" ]]; then open "$APP_URL"
    elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$APP_URL" >/dev/null 2>&1 & fi
fi

if [[ "$MODE" == "all" ]]; then
    # Until the counter or its sync worker stops (polling: macOS bash 3.2 has no `wait -n`).
    while kill -0 "${PIDS[1]}" 2>/dev/null && kill -0 "${PIDS[2]}" 2>/dev/null; do sleep 1; done
else
    wait "$MASTER_PID" 2>/dev/null || true
fi
