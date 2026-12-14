#!/usr/bin/env bash
# FinGraph — daily pipeline trigger
#
# Calls the FastAPI /pipeline/trigger endpoint then polls /pipeline/status
# until the run completes (or times out after 30 minutes).
#
# Hetzner crontab example (runs at 02:00 server time):
#   0 2 * * * /opt/fingraph/scripts/daily_cron.sh >> /var/log/fingraph/daily.log 2>&1
#
# Environment:
#   FINGRAPH_API_URL  — defaults to http://localhost:8000
#   ADMIN_TOKEN       — required when the API is gated (public deploys)

set -euo pipefail

API_URL="${FINGRAPH_API_URL:-http://localhost:8000}"
POLL_INTERVAL=30   # seconds between status checks
MAX_POLLS=60       # 60 × 30s = 30 minutes max wait

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts())] [fingraph-cron] $*"; }

# Build curl auth args once — empty when ADMIN_TOKEN isn't set (dev mode).
AUTH_ARGS=()
if [[ -n "${ADMIN_TOKEN:-}" ]]; then
    AUTH_ARGS=(-H "X-Admin-Token: ${ADMIN_TOKEN}")
fi

log "=== Daily pipeline starting ==="
log "API: ${API_URL}"

# ── Trigger the pipeline ──────────────────────────────────────────────────────
response=$(curl -sf -X POST "${API_URL}/pipeline/trigger" \
    -H "Content-Type: application/json" \
    "${AUTH_ARGS[@]}" \
    --max-time 30) || {
    log "ERROR: failed to reach ${API_URL}/pipeline/trigger"
    exit 1
}
log "Trigger response: ${response}"

# ── Poll until done ───────────────────────────────────────────────────────────
for i in $(seq 1 "${MAX_POLLS}"); do
    sleep "${POLL_INTERVAL}"

    # /pipeline/status is a read endpoint — no auth needed even when gated.
    status_json=$(curl -sf "${API_URL}/pipeline/status" --max-time 15) || {
        log "WARNING: status check ${i}/${MAX_POLLS} failed (curl error), retrying..."
        continue
    }

    status=$(echo "${status_json}" | python3 -c \
        "import sys, json; print(json.load(sys.stdin).get('status', 'unknown'))")

    log "Status check ${i}/${MAX_POLLS}: ${status}"

    case "${status}" in
        completed)
            log "=== Pipeline completed successfully ==="
            exit 0
            ;;
        failed)
            log "=== Pipeline FAILED ==="
            # Print error detail if present
            echo "${status_json}" | python3 -c \
                "import sys, json; d=json.load(sys.stdin); print(d.get('error','(no detail)'))" || true
            exit 1
            ;;
        running|idle)
            # Still going — keep polling
            ;;
        *)
            log "WARNING: unexpected status '${status}'"
            ;;
    esac
done

log "=== Timed out after $((MAX_POLLS * POLL_INTERVAL / 60)) minutes ==="
exit 2
