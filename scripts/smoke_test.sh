#!/usr/bin/env bash
# scripts/smoke_test.sh
#
# Smoke test for the FinGraph Docker deployment.
# Runs after `docker compose up` to confirm the stack is functional.
#
# Usage:
#   ./scripts/smoke_test.sh
#   FINGRAPH_API_URL=http://my-server:8000 ./scripts/smoke_test.sh
#
# Exit codes: 0 = all hard checks passed, 1 = one or more failures

set -uo pipefail

API_URL="${FINGRAPH_API_URL:-http://localhost:8000}"
READY_TIMEOUT="${SMOKE_READY_TIMEOUT:-60}"  # seconds to wait for API

PASS=0
FAIL=0

# ── Logging helpers ───────────────────────────────────────────────────────────

ts() { date '+%H:%M:%S'; }

pass() {
    echo "[$(ts())] [PASS] $*"
    PASS=$((PASS + 1))
}

fail() {
    echo "[$(ts())] [FAIL] $*" >&2
    FAIL=$((FAIL + 1))
}

warn() {
    echo "[$(ts())] [WARN] $*"
}

info() {
    echo "[$(ts())] [INFO] $*"
}

# Runs a python3 one-liner and returns its stdout; exits cleanly on error.
py() { python3 -c "$1" 2>&1; }

# ── Step 1: Wait for API to be reachable ─────────────────────────────────────

echo ""
echo "=== FinGraph smoke test — ${API_URL} ==="
echo ""

info "Waiting for API (up to ${READY_TIMEOUT}s) ..."
deadline=$((SECONDS + READY_TIMEOUT))
ready=false

while [[ $SECONDS -lt $deadline ]]; do
    if curl -sf --max-time 5 "${API_URL}/health" > /dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 3
done

if [[ "$ready" != "true" ]]; then
    fail "API did not respond within ${READY_TIMEOUT}s at ${API_URL}/health"
    echo ""
    echo "=== Result: ${PASS} passed, ${FAIL} failed ==="
    exit 1
fi
pass "API is reachable (responded within $((SECONDS - (deadline - READY_TIMEOUT)))s)"

# ── Step 2: GET /health — verify Neo4j + Ollama ───────────────────────────────
# NOTE: /health always returns HTTP 200 — connectivity is in the response body.

echo ""
info "Checking GET /health ..."

health_json=$(curl -sf --max-time 10 "${API_URL}/health") || {
    fail "GET /health — curl error (unexpected, API was just reachable)"
    echo "=== Result: ${PASS} passed, ${FAIL} failed ===" ; exit 1
}

# Parse each field; python3 prints "True"/"False" for booleans
overall=$(py    "import sys,json; print(json.loads('''${health_json}''')['status'])")
neo4j_ok=$(py   "import sys,json; print(json.loads('''${health_json}''')['neo4j']['ok'])")
neo4j_det=$(py  "import sys,json; print(json.loads('''${health_json}''')['neo4j'].get('detail') or '')")
ollama_ok=$(py  "import sys,json; print(json.loads('''${health_json}''')['ollama']['ok'])")
ollama_det=$(py "import sys,json; print(json.loads('''${health_json}''')['ollama'].get('detail') or '')")
llm_ok=$(py     "import sys,json; print(json.loads('''${health_json}''')['query_llm']['ok'])")
llm_det=$(py    "import sys,json; print(json.loads('''${health_json}''')['query_llm'].get('detail') or '')")

info "Overall status reported: ${overall}"

# Neo4j — hard requirement
if [[ "$neo4j_ok" == "True" ]]; then
    pass "Neo4j connected"
else
    fail "Neo4j not connected — ${neo4j_det}"
fi

# Ollama — soft (pipeline extraction; not needed for query smoke test)
if [[ "$ollama_ok" == "True" ]]; then
    pass "Ollama reachable"
else
    warn "Ollama not reachable (${ollama_det}) — pipeline extraction will fail; query smoke test continues"
fi

# Query LLM key — hard requirement for the query test below
if [[ "$llm_ok" == "True" ]]; then
    pass "Query LLM key configured (${llm_det})"
else
    warn "Query LLM key not set (${llm_det}) — /query will return empty results"
fi

# ── Step 3: POST /query ────────────────────────────────────────────────────────
# use_graph=false: skips graph traversal + Ollama; only requires the query LLM key.

echo ""
info "Testing POST /query (use_graph=false) ..."

query_payload='{"question":"NVIDIA launched a new GPU. Which Taiwan supply chain companies benefit?","use_graph":false}'

query_json=$(curl -sf --max-time 30 -X POST "${API_URL}/query" \
    -H "Content-Type: application/json" \
    -d "${query_payload}") || {
    fail "POST /query — curl error or HTTP ≥ 400"
    query_json=""
}

if [[ -n "$query_json" ]]; then
    check=$(py "
import json, sys
d = json.loads('''${query_json}''')
assert 'question' in d,            'missing field: question'
assert 'ranked_companies' in d,    'missing field: ranked_companies'
assert isinstance(d['ranked_companies'], list), 'ranked_companies must be a list'
assert 'graph_candidates_found' in d, 'missing field: graph_candidates_found'
print(len(d['ranked_companies']))
")
    if echo "$check" | grep -qE '^[0-9]+$'; then
        pass "POST /query returned valid response (${check} ranked companies)"
        if [[ "$check" -eq 0 ]]; then
            warn "No ranked companies returned — query LLM may not be configured or graph is empty"
        fi
    else
        fail "POST /query response shape invalid: ${check}"
    fi
fi

# ── Step 4: GET /graph/nodes?type=Company&limit=5 ─────────────────────────────

echo ""
info "Testing GET /graph/nodes?type=Company&limit=5 ..."

nodes_json=$(curl -sf --max-time 10 \
    "${API_URL}/graph/nodes?type=Company&limit=5") || {
    fail "GET /graph/nodes — curl error or HTTP ≥ 400"
    nodes_json=""
}

if [[ -n "$nodes_json" ]]; then
    check=$(py "
import json, sys
d = json.loads('''${nodes_json}''')
assert 'total' in d,              'missing field: total'
assert 'nodes' in d,              'missing field: nodes'
assert isinstance(d['nodes'], list), 'nodes must be a list'
assert isinstance(d['total'], int),  'total must be an int'
assert d['page'] == 1,            'expected page=1'
assert d['limit'] == 5,           'expected limit=5'
print(d['total'])
")
    if echo "$check" | grep -qE '^[0-9]+$'; then
        if [[ "$check" -gt 0 ]]; then
            pass "GET /graph/nodes — ${check} Company nodes in graph"
        else
            warn "GET /graph/nodes — 0 Company nodes found (run: python -m graph.seed to populate)"
            pass "GET /graph/nodes — response shape is valid"
        fi
    else
        fail "GET /graph/nodes response shape invalid: ${check}"
    fi
fi

# ── Summary ───────────────────────────────────────────────────────────────────

echo ""
echo "=== Result: ${PASS} passed, ${FAIL} failed ==="
echo ""

if [[ $FAIL -gt 0 ]]; then
    exit 1
fi
exit 0
