#!/usr/bin/env bash
#
# dev_down.sh — stop the local FinGraph API + dashboard started by dev_up.sh.
#
# Reads PIDs from .dev_pids when present; otherwise falls back to whatever is
# listening on the API/dashboard ports.
#
# Usage:  ./scripts/dev_down.sh
#
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
API_PORT="${API_PORT:-8000}"
DASH_PORT="${DASH_PORT:-8501}"
PID_FILE="$ROOT/.dev_pids"

stopped=0

if [ -f "$PID_FILE" ]; then
  for pid in $(cat "$PID_FILE"); do
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null && echo "  stopped pid ${pid}" && stopped=1
    fi
  done
  rm -f "$PID_FILE"
fi

# Fallback: kill by port in case PIDs were stale
for port in "$API_PORT" "$DASH_PORT"; do
  for pid in $(lsof -i ":${port}" -sTCP:LISTEN -t 2>/dev/null); do
    kill "$pid" 2>/dev/null && echo "  stopped pid ${pid} on :${port}" && stopped=1
  done
done

if [ "$stopped" = "1" ]; then
  echo "✓ FinGraph stopped"
else
  echo "Nothing to stop — FinGraph wasn't running."
fi
