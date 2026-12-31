#!/usr/bin/env bash
# One-command demo: boot the specialist server on :9101, run all four acts,
# then run the strict conformance check. Cleans up the server on exit.
set -euo pipefail
cd "$(dirname "$0")/.."   # project root (this script lives in scripts/)

PY="${PYTHON:-.venv/bin/python}"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3)"
fi
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"

PORT="${A2A_PORT:-9101}"
BASE="http://127.0.0.1:${PORT}"

echo "== booting quote-parser on ${BASE} =="
A2A_BASE_URL="$BASE" "$PY" -m uvicorn specialist.app:app \
  --host 127.0.0.1 --port "$PORT" --log-level warning &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT

# wait for readiness
for _ in $(seq 1 100); do
  if curl -sf "${BASE}/.well-known/agent-card.json" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

echo
"$PY" -m orchestrator.cli --demo --endpoint "$BASE"
echo
echo "== strict conformance (official A2A v1.0.1 schema) =="
"$PY" scripts/conform_check.py --endpoint "$BASE"
