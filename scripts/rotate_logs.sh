#!/usr/bin/env bash
# Log rotation for the terminal's file logs (Phase 2, requirement 14).
#
# This VM has no logrotate binary, so this script implements the same
# policy as scripts/logrotate/pumpfun-terminal (kept for environments
# that do have logrotate): daily rotation, keep 7 compressed generations,
# copytruncate semantics — the runner's log fd is opened by systemd in
# append mode, so the file is copied aside and truncated in place rather
# than renamed (renaming would leave the runner writing to the old inode).
set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="$PROJECT_ROOT/logs"
KEEP=7
STAMP="$(date +%Y%m%d)"

for name in runner.log watchdog.log backup.log; do
  file="$LOG_DIR/$name"
  [[ -f "$file" ]] || continue
  [[ -s "$file" ]] || continue
  dest="$LOG_DIR/${name}.${STAMP}.gz"
  n=1
  while [[ -e "$dest" ]]; do
    dest="$LOG_DIR/${name}.${STAMP}.$n.gz"
    n=$((n + 1))
  done
  if gzip -c "$file" > "$dest"; then
    : > "$file"
  else
    rm -f "$dest"
    echo "rotate_logs: gzip failed for $file" >&2
    continue
  fi
  # Prune generations beyond KEEP (oldest first).
  ls -t "$LOG_DIR/${name}".*.gz 2>/dev/null | tail -n "+$((KEEP + 1))" | while read -r old; do
    rm -f "$old"
  done
done
