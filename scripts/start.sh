#!/usr/bin/env bash
# Start the Phase 7 paper-trading runner in the background.
# PAPER TRADING ONLY — simulated capital, no wallet, no signing.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

LOG_DIR="$PROJECT_ROOT/logs"
PID_FILE="$LOG_DIR/runner.pid"
LOG_FILE="$LOG_DIR/runner.log"
mkdir -p "$LOG_DIR" "$PROJECT_ROOT/data/exports" "$PROJECT_ROOT/data/backups"

if [[ -f "$PID_FILE" ]]; then
  EXISTING_PID="$(cat "$PID_FILE" || true)"
  if [[ -n "${EXISTING_PID:-}" ]] && kill -0 "$EXISTING_PID" 2>/dev/null; then
    echo "runner already running (pid $EXISTING_PID); refusing to double-start" >&2
    exit 1
  fi
  echo "removing stale pid file (pid ${EXISTING_PID:-unknown} not alive)"
  rm -f "$PID_FILE"
fi

# Local config (dashboard sync token etc.) — values are never printed.
if [[ -f "$PROJECT_ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  . "$PROJECT_ROOT/.env"
  set +a
fi

nohup "$PROJECT_ROOT/.venv/bin/python" -m runner.paper_trader \
  >> "$LOG_FILE" 2>&1 &
PID=$!
echo "$PID" > "$PID_FILE"
sleep 2
if kill -0 "$PID" 2>/dev/null; then
  echo "paper-trading runner started (pid $PID); log: $LOG_FILE"
else
  echo "runner failed to start; last log lines:" >&2
  tail -20 "$LOG_FILE" >&2 || true
  rm -f "$PID_FILE"
  exit 1
fi
