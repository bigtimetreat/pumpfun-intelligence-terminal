#!/usr/bin/env bash
# Back up the paper-trading database to data/backups/ with a timestamp.
# Uses SQLite's online backup when available so a running runner is safe.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB_PATH="${PUMPFUN_DB_PATH:-$PROJECT_ROOT/data/pumpfun.db}"
BACKUP_DIR="$PROJECT_ROOT/data/backups"
mkdir -p "$BACKUP_DIR"

if [[ ! -f "$DB_PATH" ]]; then
  echo "database not found: $DB_PATH" >&2
  exit 1
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="$BACKUP_DIR/pumpfun-$STAMP.db"

# Online backup via Python's sqlite3 (the same SQLite backup API the CLI
# uses, but without the CLI's give-up behaviour): Phase 2 drills on
# 2026-11-26 showed the sqlite3 CLI's .backup failing with "database is
# locked" at both 0 s and 60 s busy timeouts against the live DB, while
# the Python API — given time — completed (512.8 s against the pre-WAL,
# backlog-churning database; WAL mode, enabled in Phase 2, removes most
# of the restart churn). On failure remove the partial destination so a
# truncated file is never mistaken for a backup.
PYBIN="$PROJECT_ROOT/.venv/bin/python"
[[ -x "$PYBIN" ]] || PYBIN="python3"
if ! "$PYBIN" - "$DB_PATH" "$DEST" << 'PYEOF'
import sqlite3
import sys

src = sqlite3.connect(sys.argv[1], timeout=120.0)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst, pages=1024)
finally:
    dst.close()
    src.close()
PYEOF
then
  rm -f "$DEST"
  echo "backup failed: online backup did not complete" >&2
  exit 1
fi
echo "backup written: $DEST ($(du -h "$DEST" | cut -f1))"
