#!/usr/bin/env bash
# Watchdog: if the runner heartbeat is stale > 15 min, restart the service.
set -uo pipefail
cd /home/hatch/workspace/projects/pumpfun-intelligence
AGE=$(python3 - << 'PY'
import sqlite3, datetime
try:
    db = sqlite3.connect('data/pumpfun.db')
    row = db.execute("SELECT MAX(created_at) FROM component_heartbeats").fetchone()
    hb = datetime.datetime.fromisoformat(row[0])
    now = datetime.datetime.now(hb.tzinfo) if hb.tzinfo else datetime.datetime.utcnow()
    print(int((now - hb).total_seconds()))
except Exception:
    print(999999)
PY
)
if [ "${AGE:-999999}" -gt 900 ]; then
  echo "$(date -u +%FT%TZ) watchdog: heartbeat age ${AGE}s > 900s, restarting pumpfun-terminal" >> logs/watchdog.log
  systemctl restart pumpfun-terminal.service
fi
