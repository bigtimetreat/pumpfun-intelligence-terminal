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

if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$DB_PATH" ".backup '$DEST'"
else
  cp "$DB_PATH" "$DEST"
fi
echo "backup written: $DEST ($(du -h "$DEST" | cut -f1))"
