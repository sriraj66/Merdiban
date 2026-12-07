#!/usr/bin/env bash
# Start the Merdiban MASTER (Accounts + sync API) on Linux.
# First run: creates deploy/master.conf from the example and stops so you can edit it.
set -euo pipefail

cd "$(dirname "$0")/.."   # scripts live in shell/, run from the project root
ROOT="$(pwd)"
CONF="$ROOT/deploy/master.conf"

if [[ ! -f "$CONF" ]]; then
    cp "$ROOT/deploy/master.conf.example" "$CONF"
    echo "Created $CONF"
    echo "Edit it (LAN IP, secret key, PostgreSQL password), then run this script again."
    exit 1
fi

# Load KEY=VALUE lines (skip comments / blanks), export them.
while IFS='=' read -r key value; do
    key="${key//[[:space:]]/}"
    [[ -z "$key" || "$key" == \#* ]] && continue
    value="${value%$'\r'}"
    export "$key=$value"
done < "$CONF"

export DJANGO_SETTINGS_MODULE=merdiban.settings.master
export PYTHONUNBUFFERED=1
HOST="${MERDIBAN_HOST:-0.0.0.0}"
PORT="${MERDIBAN_PORT:-8000}"
THREADS="${MERDIBAN_THREADS:-8}"

# Python environment (created once)
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "Creating Python environment (first run only)…"
    python3 -m venv "$ROOT/.venv"
    "$ROOT/.venv/bin/pip" install -q --upgrade pip
    "$ROOT/.venv/bin/pip" install -q -r "$ROOT/requirements.txt"
fi
PY="$ROOT/.venv/bin/python"

echo "Checking database…"
"$PY" manage.py migrate --noinput -v 0
"$PY" manage.py collectstatic --noinput -v 0

echo
echo "  Merdiban MASTER running on http://$HOST:$PORT  (Ctrl+C to stop)"
echo "  Counters use MERDIBAN_MASTER_URL=http://<this-PC-LAN-IP>:$PORT"
echo
exec "$PY" -m waitress --listen="$HOST:$PORT" --threads="$THREADS" merdiban.wsgi:application
