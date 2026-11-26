#!/usr/bin/env bash
# Scheduled backup + verification + rotation (Phase 2, finding F-44).
#
# Runs scripts/backup.sh (SQLite online backup — safe against the live
# runner), then verifies the newest backup: PRAGMA integrity_check must
# return "ok" and core tables must be readable. Backups older than
# RETENTION_DAYS are pruned. Every step is logged to logs/backup.log.
# A failed verification exits non-zero and keeps the backup for inspection.
set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"
LOG="$PROJECT_ROOT/logs/backup.log"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
mkdir -p "$PROJECT_ROOT/logs" "$PROJECT_ROOT/data/backups"

ts() { date -u +%FT%TZ; }

echo "$(ts) backup: starting" >> "$LOG"
if ! "$PROJECT_ROOT/scripts/backup.sh" >> "$LOG" 2>&1; then
  echo "$(ts) backup: FAILED during backup.sh" >> "$LOG"
  echo "backup: FAILED during backup.sh" >&2
  exit 1
fi

NEWEST="$(ls -t "$PROJECT_ROOT"/data/backups/pumpfun-*.db 2>/dev/null | head -1)"
if [[ -z "${NEWEST:-}" ]]; then
  echo "$(ts) backup: FAILED no backup file found after backup.sh" >> "$LOG"
  echo "backup: FAILED no backup file found" >&2
  exit 1
fi

VERIFY_OUT="$("$PROJECT_ROOT/.venv/bin/python" - "$NEWEST" << 'PY'
import sqlite3
import sys

path = sys.argv[1]
db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
counts = {}
for table in ("tokens", "paper_trades", "system_health", "provider_health"):
    counts[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
db.close()
print(f"integrity={integrity} counts={counts}")
sys.exit(0 if integrity == "ok" else 1)
PY
)"
VERIFY_RC=$?
if [[ $VERIFY_RC -ne 0 ]]; then
  echo "$(ts) backup: VERIFY FAILED for $NEWEST ($VERIFY_OUT)" >> "$LOG"
  echo "backup: VERIFY FAILED for $NEWEST ($VERIFY_OUT)" >&2
  exit 1
fi
echo "$(ts) backup: verified $NEWEST ($VERIFY_OUT)" >> "$LOG"

PRUNED="$(find "$PROJECT_ROOT/data/backups" -name 'pumpfun-*.db' -mtime "+$RETENTION_DAYS" -print -delete | wc -l)"
echo "$(ts) backup: done; pruned $PRUNED backup(s) older than ${RETENTION_DAYS}d" >> "$LOG"
echo "backup: ok ($NEWEST, $VERIFY_OUT)"
