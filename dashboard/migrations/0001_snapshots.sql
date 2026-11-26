-- Dashboard snapshots (Phase 8). Stores compact summary snapshots pushed by
-- the local engine only — never the authoritative trading data (Part 18).
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_json TEXT NOT NULL,
  generated_at TEXT,
  received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_received ON snapshots (received_at);
