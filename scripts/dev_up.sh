#!/usr/bin/env bash
#
# dev_up.sh — start FinGraph locally (API + dashboard) in the background.
#
# Launches the FastAPI backend first, waits for it to report healthy, then
# starts the Streamlit dashboard pointed at it. Logs go to /tmp; PIDs are
# saved to .dev_pids so dev_down.sh can stop both.
#
# Usage:  ./scripts/dev_up.sh
#
set -euo pipefail

# Resolve project root (this script lives in scripts/)
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

API_PORT="${API_PORT:-8000}"
DASH_PORT="${DASH_PORT:-8501}"
API_URL="http://127.0.0.1:${API_PORT}"
API_LOG="/tmp/fingraph_api.log"
DASH_LOG="/tmp/fingraph_dash.log"
PID_FILE="$ROOT/.dev_pids"

# Refuse to double-start
if lsof -i ":${API_PORT}" -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "✗ Port ${API_PORT} already in use — is the API already running? (./scripts/dev_down.sh to stop)"
  exit 1
fi
if lsof -i ":${DASH_PORT}" -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "✗ Port ${DASH_PORT} already in use — is the dashboard already running? (./scripts/dev_down.sh to stop)"
  exit 1
fi

echo "→ Starting API on :${API_PORT} ..."
nohup uvicorn api.main:app --host 127.0.0.1 --port "${API_PORT}" > "$API_LOG" 2>&1 &
API_PID=$!

# Wait for the API to answer /health
for i in $(seq 1 30); do
  if curl -s -o /dev/null -m 3 "${API_URL}/health" 2>/dev/null; then
    echo "  API healthy after ${i}s"
    break
  fi
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "✗ API process died on startup — see $API_LOG"
    tail -20 "$API_LOG"
    exit 1
  fi
  sleep 1
done

echo "→ Starting dashboard on :${DASH_PORT} ..."
FINGRAPH_API_URL="${API_URL}" nohup streamlit run dashboard/app.py \
  --server.port "${DASH_PORT}" --server.address 127.0.0.1 --server.headless true \
  > "$DASH_LOG" 2>&1 &
DASH_PID=$!

# Wait for the dashboard to serve
for i in $(seq 1 30); do
  if [ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' "http://127.0.0.1:${DASH_PORT}/" 2>/dev/null)" = "200" ]; then
    echo "  Dashboard up after ${i}s"
    break
  fi
  sleep 1
done

# Save PIDs for dev_down.sh
echo "${API_PID} ${DASH_PID}" > "$PID_FILE"

echo ""
echo "✓ FinGraph is up"
echo "    Dashboard : http://localhost:${DASH_PORT}"
echo "    API docs  : ${API_URL}/docs"
echo "    Logs      : ${API_LOG} | ${DASH_LOG}"
echo "    Stop with : ./scripts/dev_down.sh"
