"""Idempotent additive schema migrations.

The schema is created with ``Base.metadata.create_all``, which creates
missing *tables* but never adds *columns* to existing tables. Phase 3
added provenance/classification columns to three existing tables; this
module adds them to a live database in place.

Rules:
* ADDITIVE ONLY — columns are added, never dropped, renamed or
  re-typed; every added column is nullable, so existing rows and older
  code keep working (backwards compatible).
* IDEMPOTENT — safe to run on every startup; columns that already
  exist are skipped.
* Runs against SQLite via ``PRAGMA table_info`` inspection.
"""
from __future__ import annotations

import logging

from sqlalchemy import text

log = logging.getLogger(__name__)

# table -> {column: SQL type} added after the table's initial creation.
ADDED_COLUMNS: dict[str, dict[str, str]] = {
    # Phase 3: event provenance (processing time kept separate from
    # provider observation time) + data classification.
    "token_events": {
        "processed_at": "DATETIME",
        "data_class": "VARCHAR",
    },
    # Phase 3: observation classification + DexScreener buy/sell
    # transaction counts per window (activity counts, NOT unique
    # buyers — the provider does not report unique wallets).
    "market_observations": {
        "data_class": "VARCHAR",
        "txns_h1_buys": "INTEGER",
        "txns_h1_sells": "INTEGER",
        "txns_h24_buys": "INTEGER",
        "txns_h24_sells": "INTEGER",
    },
    # Phase 3: reconstructed-state classification + the age basis for
    # staleness (when the state last absorbed a real observation).
    "market_state_snapshots": {
        "data_class": "VARCHAR",
        "last_observation_at": "DATETIME",
    },
    # Phase 6: relationship evidence classification + observation
    # window (first/last observed) on wallet relationships.
    "wallet_relationships": {
        "classification": "VARCHAR",
        "first_observed_at": "DATETIME",
        "last_observed_at": "DATETIME",
    },
    # Phase 7: variant-independent portfolios (F-63) — the variant that
    # originated each order/position/trade; NULL on pre-Phase-7 rows.
    "paper_orders": {
        "variant": "VARCHAR",
    },
    "paper_trades": {
        "variant": "VARCHAR",
    },
    # Phase 7: variant (F-63) + persisted exit bookkeeping (F-35:
    # peak_price / sold_half_at_2x / cost_basis_sol) + recorded exit
    # staleness fact (F-34) on paper positions. All nullable; NULL on
    # pre-Phase-7 rows means the documented restore approximation.
    "paper_positions": {
        "variant": "VARCHAR",
        "peak_price": "FLOAT",
        "sold_half_at_2x": "INTEGER",
        "cost_basis_sol": "FLOAT",
        "exit_stale": "INTEGER",
        "exit_stale_at": "DATETIME",
        "exit_stale_age_seconds": "FLOAT",
        # Dynamic exits (DYNAMIC_EXIT_DESIGN.md §3): when the current
        # peak was set + the one-shot partial-harvest flag. Nullable;
        # NULL on pre-dynamic rows = the documented restore fallback.
        "peak_at": "DATETIME",
        "dynamic_harvested": "INTEGER",
    },
}


def ensure_added_columns(engine) -> list[str]:
    """Add any missing Phase-3 columns. Returns the columns added.

    Never raises for a single failed statement in a way that would
    block startup silently — failures are logged and re-raised so a
    half-migrated schema is loud, not silent.
    """
    added: list[str] = []
    with engine.begin() as conn:
        for table, columns in ADDED_COLUMNS.items():
            exists = conn.execute(
                text("SELECT name FROM sqlite_master "
                     "WHERE type='table' AND name=:t"),
                {"t": table},
            ).first()
            if exists is None:
                # Table not created yet; create_all will build it with
                # the full current schema, columns included.
                continue
            existing = {
                row[1]
                for row in conn.execute(text(f"PRAGMA table_info({table})"))
            }
            for column, sql_type in columns.items():
                if column in existing:
                    continue
                conn.execute(
                    text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
                )
                added.append(f"{table}.{column}")
                log.info("migration: added column %s.%s", table, column)
    return added
