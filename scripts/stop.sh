#!/usr/bin/env bash
# Stop the Phase 7 paper-trading runner (SIGTERM, clean shutdown).
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="$PROJECT_ROOT/logs/runner.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "no pid file ($PID_FILE); runner does not appear to be running"
  exit 0
fi

PID="$(cat "$PID_FILE" || true)"
if [[ -z "${PID:-}" ]] || ! kill -0 "$PID" 2>/dev/null; then
  echo "runner pid ${PID:-unknown} is not alive; removing stale pid file"
  rm -f "$PID_FILE"
  exit 0
fi

echo "sending SIGTERM to runner (pid $PID)..."
kill -TERM "$PID"
for _ in $(seq 1 30); do
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "runner stopped cleanly"
    rm -f "$PID_FILE"
    exit 0
  fi
  sleep 1
done

echo "runner did not stop within 30s; sending SIGKILL (pid $PID)" >&2
kill -KILL "$PID" 2>/dev/null || true
rm -f "$PID_FILE"
exit 1
