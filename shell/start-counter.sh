#!/usr/bin/env bash
# Start a Merdiban COUNTER (biller) on Linux: local billing app + background sync to the Master.
# Billing works even when the Master / LAN is down; bills sync when it comes back.
# First run: creates deploy/counter.conf from the example and stops so you can edit it.
set -euo pipefail

cd "$(dirname "$0")/.."   # scripts live in shell/, run from the project root
ROOT="$(pwd)"
CONF="$ROOT/deploy/counter.conf"

if [[ ! -f "$CONF" ]]; then
    cp "$ROOT/deploy/counter.conf.example" "$CONF"
    echo "Created $CONF"
    echo "Edit it (Master address, counter code and secret), then run this script again."
    exit 1
fi

while IFS='=' read -r key value; do
    key="${key//[[:space:]]/}"
    [[ -z "$key" || "$key" == \#* ]] && continue
    value="${value%$'\r'}"
    export "$key=$value"
done < "$CONF"
[[ -z "${MERDIBAN_VAR_DIR:-}" ]] && unset MERDIBAN_VAR_DIR

export DJANGO_SETTINGS_MODULE=merdiban.settings.biller
export PYTHONUNBUFFERED=1  # so sync.log shows lines as they happen
PORT="${MERDIBAN_PORT:-8100}"
URL="http://127.0.0.1:$PORT"

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "Creating Python environment (first run only)…"
    python3 -m venv "$ROOT/.venv"
    "$ROOT/.venv/bin/pip" install -q --upgrade pip
    "$ROOT/.venv/bin/pip" install -q -r "$ROOT/requirements.txt"
fi
PY="$ROOT/.venv/bin/python"

echo "Checking local database…"
"$PY" manage.py migrate --noinput -v 0
"$PY" manage.py collectstatic --noinput -v 0

# First time only: connect to the Master and download companies, items, customers, users.
if ! "$PY" manage.py biller_setup --if-needed --master "$MERDIBAN_MASTER_URL" \
        --terminal "$MERDIBAN_TERMINAL" --secret "$MERDIBAN_TERMINAL_SECRET"; then
    echo
    echo "Could not set up this counter. The FIRST start needs the Master running and reachable."
    echo "Check MERDIBAN_MASTER_URL, MERDIBAN_TERMINAL and MERDIBAN_TERMINAL_SECRET in $CONF"
    exit 1
fi

# Background sync worker; stopped together with this script.
LOG_DIR="${MERDIBAN_VAR_DIR:-$ROOT/var}"
mkdir -p "$LOG_DIR"
"$PY" manage.py sync_worker >> "$LOG_DIR/sync.log" 2>&1 &
SYNC_PID=$!
WEB_PID=""
# Stop both programs together however this script ends (Ctrl+C, closed terminal, kill).
cleanup() {
    trap - EXIT INT TERM HUP
    kill $SYNC_PID $WEB_PID 2>/dev/null || true
    wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM HUP

if [[ "${MERDIBAN_OPEN_BROWSER:-1}" == "1" ]]; then
    (
        sleep 3
        for b in google-chrome google-chrome-stable chromium chromium-browser microsoft-edge; do
            if command -v "$b" >/dev/null 2>&1; then
                # --kiosk-printing: bills print straight to the default printer, no dialog
                "$b" --kiosk --kiosk-printing --no-first-run --user-data-dir="$LOG_DIR/browser" "$URL" >/dev/null 2>&1 &
                exit 0
            fi
        done
        command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL" >/dev/null 2>&1 &
    ) &
fi

echo
echo "  Merdiban COUNTER $MERDIBAN_TERMINAL running on $URL  (Ctrl+C to stop)"
echo "  Syncing with $MERDIBAN_MASTER_URL in the background — log: $LOG_DIR/sync.log"
echo
# Bound to 127.0.0.1 only: nobody else on the LAN can open this counter's app.
"$PY" -m waitress --listen="127.0.0.1:$PORT" --threads=4 merdiban.wsgi:application &
WEB_PID=$!
wait "$WEB_PID"   # returns at once on a signal, so cleanup runs straight away
