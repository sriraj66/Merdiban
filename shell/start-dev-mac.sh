#!/usr/bin/env bash
# Development start for an Intel / low-spec Mac (works on Apple Silicon too).
# Same as shell/start-dev.sh — Master :8000 + counter T5 :8100 + sync worker, SQLite, demo data —
# but tuned for a slow machine:
#   * no auto-reload by default (Django's file watcher polls every file each second on a Mac without
#     watchman; that alone can keep an old dual-core busy). Restart the script after code changes,
#     or pass --reload to get auto-reload back.
#   * counter syncs every 5 s instead of 3 s
#   * uses a Python new enough for Django 5, or downloads one by itself (the Mac's built-in is often 3.9)
#   * keeps the Mac awake while it runs (caffeinate), opens the billing screen in the browser
#
#   shell/start-dev-mac.sh                 start
#   shell/start-dev-mac.sh --reload        start with auto-reload on code changes (uses more CPU)
#   shell/start-dev-mac.sh --dummy         any start-dev.sh option works: --reset --dummy --flush
#                                          --master-only --stop-master  (see shell/start-dev.sh)
#   shell/start-dev-mac.sh --no-browser    don't open the browser
#
# Nothing to install first: if the Mac has no Python 3.10+, the first run downloads a private copy into
# .mac-python/ and builds .venv (needs internet once, a few minutes). Run it with:   bash shell/start-dev-mac.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

RELOAD=0
BROWSER=1
ARGS=()
for a in "$@"; do
    case "$a" in
        --reload) RELOAD=1 ;;
        --no-browser) BROWSER=0 ;;
        *) ARGS+=("$a") ;;
    esac
done

if [[ "$(uname)" != "Darwin" ]]; then
    echo "Note: this is the macOS script — on Linux use shell/start-dev.sh (continuing anyway)."
fi

# ---------------------------------------------------------------- Python 3.10+ (only to create .venv)
py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; }

if [[ -z "${DEV_PYTHON:-}" ]]; then
    for c in python3.13 python3.12 python3.11 python3.10 \
             /usr/local/bin/python3 /opt/homebrew/bin/python3 \
             /Library/Frameworks/Python.framework/Versions/Current/bin/python3 python3; do
        if command -v "$c" >/dev/null 2>&1 && py_ok "$c"; then DEV_PYTHON="$(command -v "$c")"; break; fi
    done
fi
if [[ -z "${DEV_PYTHON:-}" ]] || ! py_ok "$DEV_PYTHON"; then
    DEV_PYTHON=""
fi
# No suitable Python on this Mac: download a private copy into .mac-python/ (once, ~25 MB, no admin
# password, nothing installed system-wide). Checked against a fixed SHA-256 before use.
LOCAL_PY="$ROOT/.mac-python/python/bin/python3"
if [[ -z "$DEV_PYTHON" ]] && ! "$ROOT/.venv/bin/python" -c "import django" >/dev/null 2>&1; then
    if ! py_ok "$LOCAL_PY"; then
        PBS_TAG=20261110
        case "$(uname -m)" in
            x86_64) PBS_ARCH=x86_64; PBS_SHA=83f2922437e6d546d0fcdb8c11f150a8e52787e8d9ea8651b1974e20908eb1bc ;;
            arm64)  PBS_ARCH=aarch64; PBS_SHA=e956e60bc9465d577ef8062059aa05cd3a2665b4b8678a2ed24e432368330b8f ;;
            *) echo "Unsupported Mac CPU: $(uname -m)"; exit 1 ;;
        esac
        PBS_FILE="cpython-3.12.16+$PBS_TAG-$PBS_ARCH-apple-darwin-install_only.tar.gz"
        echo "Python 3.10+ not found — downloading a private Python 3.12 for Merdiban (first run only)…"
        rm -rf "$ROOT/.mac-python"; mkdir -p "$ROOT/.mac-python"
        TGZ="$ROOT/.mac-python/python.tar.gz"
        if ! curl -fL --retry 3 --progress-bar -o "$TGZ" \
                "https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_TAG/$PBS_FILE"; then
            echo "Download failed — check the internet connection and run this again."; exit 1
        fi
        if [[ "$(shasum -a 256 "$TGZ" | cut -d' ' -f1)" != "$PBS_SHA" ]]; then
            echo "Downloaded Python is damaged (checksum mismatch) — run this again."; rm -rf "$ROOT/.mac-python"; exit 1
        fi
        tar -xzf "$TGZ" -C "$ROOT/.mac-python" && rm -f "$TGZ"
        rm -rf "$ROOT/.venv"   # rebuild the environment on the new Python
    fi
    DEV_PYTHON="$LOCAL_PY"
fi
export DEV_PYTHON="${DEV_PYTHON:-python3}"

# ---------------------------------------------------------------- light settings for a slow Mac
[[ "$RELOAD" == "1" ]] && export DEV_NORELOAD=0 || export DEV_NORELOAD="${DEV_NORELOAD:-1}"
export DEV_SYNC_INTERVAL="${DEV_SYNC_INTERVAL:-5}"
export DEV_OPEN_BROWSER="${DEV_OPEN_BROWSER:-$BROWSER}"
ulimit -n 4096 2>/dev/null || true  # macOS default of 256 open files is low for two servers + reloader

if [[ "$DEV_NORELOAD" == "1" ]]; then
    echo "Light mode: no auto-reload — restart after code changes (or use --reload). Sync every ${DEV_SYNC_INTERVAL}s."
fi

# Keep the Mac from idle-sleeping while the servers run (sleep would drop the counter "offline").
# Quick commands (--stop-master) don't need it.
case " ${ARGS[*]-} " in
    *" --stop-master "*) exec bash "$HERE/start-dev.sh" ${ARGS[@]+"${ARGS[@]}"} ;;
esac
if command -v caffeinate >/dev/null 2>&1; then
    exec caffeinate -i bash "$HERE/start-dev.sh" ${ARGS[@]+"${ARGS[@]}"}
fi
exec bash "$HERE/start-dev.sh" ${ARGS[@]+"${ARGS[@]}"}
