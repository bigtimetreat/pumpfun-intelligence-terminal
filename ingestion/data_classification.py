"""Data classification for ingestion (Phase 3).

Every datum the terminal stores carries one of five classes, so that
downstream consumers (auditor, strategies, backtests, dashboard) can
tell *how* a value is known — and can refuse to treat weakly-known
values as facts:

``CONFIRMED``
    Verified against the chain itself: decoded from a fetched
    transaction, or read from an on-chain account via RPC. Example: a
    create event decoded from its ``getTransaction`` result, including
    the slot's block time.
``OBSERVED``
    Reported by a provider or seen in a provider stream, but not
    independently verified against the chain. Example: a PumpPortal
    create message (the provider asserts the mint/creator; we did not
    fetch the transaction), a DexScreener price observation, a Solana
    ``logsSubscribe`` notification whose transaction fetch failed.
``RECONSTRUCTED``
    Derived by the system's own model from observations — never a
    direct measurement. Example: the bonding-curve / PumpSwap state in
    ``runner/market_state.py``, which is seeded from launch constants
    and rescaled by observed price *ratios*.
``INFERRED``
    A relationship or judgement inferred from observations by an
    analysis component. Example: a bundle detector's inferred wallet
    relationship (kept separate from the observed grouping, which is
    OBSERVED).
``UNKNOWN``
    Not known. Absence of data is UNKNOWN — never a default, never a
    pass, never zero.

HARD RULES (spec):
* UNKNOWN is never treated as safe.
* A stale OBSERVED value is still OBSERVED, but it must never be
  presented as a *current* value; staleness is carried alongside the
  class (see ``runner.market_state`` observation ages).
* Historical decisions may only use data whose timestamps place it at
  or before the decision time (point-in-time); classification does not
  license using future data.

PAPER TRADING ONLY: classification metadata only — no trading logic.
"""
from __future__ import annotations

from typing import Optional

CONFIRMED = "CONFIRMED"
OBSERVED = "OBSERVED"
RECONSTRUCTED = "RECONSTRUCTED"
INFERRED = "INFERRED"
UNKNOWN = "UNKNOWN"

ALL_CLASSES = (CONFIRMED, OBSERVED, RECONSTRUCTED, INFERRED, UNKNOWN)

# Sources (kept as literals here to avoid import cycles; they mirror
# ingestion.transaction_parser's SOURCE_* constants).
_SOURCE_PUMPPORTAL = "pumpportal"
_SOURCE_SOLANA_WS = "solana_rpc_ws"
_SOURCE_DEXSCREENER = "dexscreener"


def classify_token_event(
    source: Optional[str],
    event_type: Optional[str],
    *,
    mint_known: bool = False,
    has_chain_time: bool = False,
    decoded_from_transaction: bool = False,
) -> str:
    """Classify a ``token_events`` row from how it was obtained.

    * Solana WS fallback events whose transaction was fetched and
      decoded (mint identified from the transaction, chain block time
      present) are CONFIRMED — the chain itself is the evidence.
    * Solana WS fallback stubs (log notification seen, transaction
      fetch failed or undecodable) are OBSERVED: we observed the log
      line; the event's contents are unverified.
    * PumpPortal creates/migrations are OBSERVED: a provider assertion
      we did not verify against the chain (the free payload carries no
      slot and no chain timestamp).
    * DexScreener poll detections are OBSERVED.
    * Anything else is UNKNOWN rather than guessed.
    """
    if source == _SOURCE_SOLANA_WS:
        if decoded_from_transaction and mint_known:
            return CONFIRMED
        return OBSERVED
    if source in (_SOURCE_PUMPPORTAL, _SOURCE_DEXSCREENER):
        return OBSERVED
    return UNKNOWN


def classify_market_observation(source: Optional[str]) -> str:
    """Market observations are provider reports: OBSERVED when a known
    provider produced them, UNKNOWN otherwise."""
    if source in (_SOURCE_DEXSCREENER, _SOURCE_SOLANA_WS, _SOURCE_PUMPPORTAL):
        return OBSERVED
    return UNKNOWN


#: The reconstructed curve/pool state is model output, never a
#: measurement — every market_state_snapshots row carries this class.
MARKET_STATE_CLASS = RECONSTRUCTED

#: A bundle detector's *observed grouping* is OBSERVED; its *inferred
#: relationship* is INFERRED. The two are stored in separate columns
#: (bundle_observations.observed_grouping / .inferred_relationship)
#: precisely so the classes never blur.
BUNDLE_GROUPING_CLASS = OBSERVED
BUNDLE_RELATIONSHIP_CLASS = INFERRED
