#!/usr/bin/env bash
# Health check: is the runner process alive, and is its DB heartbeat fresh?
set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"
PID_FILE="$PROJECT_ROOT/logs/runner.pid"

if [[ -f "$PID_FILE" ]]; then
  PID="$(cat "$PID_FILE" || true)"
  if [[ -n "${PID:-}" ]] && kill -0 "$PID" 2>/dev/null; then
    echo "process: ALIVE (pid $PID)"
  else
    echo "process: NOT RUNNING (stale pid file, pid ${PID:-unknown})"
  fi
else
  echo "process: NOT RUNNING (no pid file)"
fi

# Heartbeat / provider status from the database (stored rows only).
"$PROJECT_ROOT/.venv/bin/python" -m monitoring.health
HEALTH_RC=$?
"$PROJECT_ROOT/.venv/bin/python" -m monitoring.alerts --no-write || true
exit "$HEALTH_RC"
