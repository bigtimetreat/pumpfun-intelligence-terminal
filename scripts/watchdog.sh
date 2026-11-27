#!/usr/bin/env bash
# Watchdog: restart the paper-trading runner if its REAL heartbeat is stale.
#
# Phase 2 rebuild. The previous version queried a non-existent table
# (component_heartbeats), read the heartbeat age as 999999 on every tick and
# restarted the runner every ~5 minutes (Phase 1 finding F-01). This version:
#   * reads MAX(last_heartbeat) for component 'paper_trader' from the real
#     table, system_health, opening the DB read-only;
#   * NEVER restarts on a measurement failure (missing DB/table/rows, parse
#     error): a watchdog that cannot measure must not act — it logs an ERROR
#     line and exits 0;
#   * logs every check (age, threshold, decision) to logs/watchdog.log;
#   * supports --dry-run: report the decision, never restart.
#
# Usage: watchdog.sh [--dry-run]
# Env:   WATCHDOG_STALE_SECONDS (default 900, matching the dashboard)
set -uo pipefail

PROJECT_ROOT="/home/hatch/workspace/projects/pumpfun-intelligence"
cd "$PROJECT_ROOT"
LOG="$PROJECT_ROOT/logs/watchdog.log"
THRESHOLD="${WATCHDOG_STALE_SECONDS:-900}"
DRY_RUN=0
if [[ "${1:-}" == "--dry-run" || "${1:-}" == "--observe" ]]; then
  DRY_RUN=1
fi

ts() { date -u +%FT%TZ; }

AGE="$("$PROJECT_ROOT/.venv/bin/python" - "$THRESHOLD" << 'PY'
import sqlite3
import sys
from datetime import datetime, timezone

try:
    db = sqlite3.connect(
        "file:/home/hatch/workspace/projects/pumpfun-intelligence/"
        "data/pumpfun.db?mode=ro",
        uri=True,
    )
    row = db.execute(
        "SELECT MAX(last_heartbeat) FROM system_health "
        "WHERE component = 'paper_trader'"
    ).fetchone()
    db.close()
    if row is None or row[0] is None:
        print("ERROR no paper_trader heartbeat rows in system_health")
        sys.exit(0)
    hb = datetime.fromisoformat(str(row[0]))
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - hb).total_seconds()
    print(f"AGE {int(age)}")
except Exception as exc:  # measurement failure: report, never act
    print(f"ERROR {type(exc).__name__}: {exc}")
PY
)"

case "$AGE" in
  ERROR*)
    echo "$(ts) watchdog: MEASUREMENT FAILED ($AGE); NOT restarting" >> "$LOG"
    echo "watchdog: MEASUREMENT FAILED ($AGE); NOT restarting"
    exit 0
    ;;
  AGE\ *)
    AGE_SECONDS="${AGE#AGE }"
    ;;
  *)
    echo "$(ts) watchdog: MEASUREMENT FAILED (unexpected output: $AGE); NOT restarting" >> "$LOG"
    echo "watchdog: MEASUREMENT FAILED (unexpected output); NOT restarting"
    exit 0
    ;;
esac

if [ "$AGE_SECONDS" -gt "$THRESHOLD" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "$(ts) watchdog: DRY-RUN heartbeat age ${AGE_SECONDS}s > ${THRESHOLD}s; would restart pumpfun-terminal" >> "$LOG"
    echo "watchdog: DRY-RUN heartbeat age ${AGE_SECONDS}s > ${THRESHOLD}s; would restart"
    exit 0
  fi
  echo "$(ts) watchdog: heartbeat age ${AGE_SECONDS}s > ${THRESHOLD}s, restarting pumpfun-terminal" >> "$LOG"
  echo "watchdog: heartbeat age ${AGE_SECONDS}s > ${THRESHOLD}s, restarting pumpfun-terminal"
  systemctl restart pumpfun-terminal.service
else
  echo "$(ts) watchdog: ok heartbeat age ${AGE_SECONDS}s <= ${THRESHOLD}s (dry-run=$DRY_RUN)" >> "$LOG"
  echo "watchdog: ok heartbeat age ${AGE_SECONDS}s <= ${THRESHOLD}s"
fi
