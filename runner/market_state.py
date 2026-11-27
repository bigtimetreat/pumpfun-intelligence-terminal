"""Reconstructed market state for the paper-trading runner (Phase 7).

WHY THIS MODULE EXISTS
----------------------
The fill engine prices simulated orders against a bonding-curve
``CurveState`` or a PumpSwap ``PoolState``. In live operation there is NO
free per-trade stream for pump.fun (PumpPortal's free websocket gives
creates + migrations only; per-trade data is metered), so the true
on-chain curve state at any instant is NOT observable. This provider
reconstructs the best state the actually-available data supports, and
returns ``None`` — never a fabricated state — when it cannot.

STATE RECONSTRUCTION (the mapping, documented as required)
----------------------------------------------------------
Sources, in order of authority:

0. **Live chain state (data-pipeline programme, 2026-11-26).** The
   Solana websocket ``accountSubscribe`` stream
   (``ingestion/curve_stream.py``) delivers the bonding-curve
   account itself on every trade; :meth:`apply_chain_state` installs
   those exact reserves. For a mint with a fresh stream update this
   is the state — no reconstruction is involved. DexScreener ratio
   rescaling (source 3) stands down while the stream is fresh
   (``STREAM_FRESH_SECONDS``) and resumes automatically if the
   stream goes stale, so the poller remains the fallback. Semantic
   note: chain state is the TRUE curve — our own paper fills
   (source 2) no longer persist into a stream-covered mint's mark,
   because a simulated fill never moved the real curve; the
   executor's accounting is independent of the mark and unaffected.

1. **Create event -> launch state.** A mint's curve starts at the verified
   pump.fun launch constants (30 virtual SOL / 1,073,000,000 virtual
   tokens / 793,100,000 real tokens). If the create payload itself carries
   virtual-reserve fields (``vSolInBondingCurve`` / ``vTokensInBondingCurve``,
   as PumpPortal create messages do), those values are used instead and
   ``real_tokens_remaining`` is derived from the constant virtual/real
   offset (279,900,000 tokens). Payload fields that are absent or
   non-numeric are ignored — the launch constants are the fallback, never
   a guess at some other state.

2. **Our own simulated fills.** The paper executor calls ``set_state``
   with the post-fill state after every simulated fill, so subsequent
   orders price against the curve/pool exactly as our fills left it.

3. **DexScreener observations -> implied state (ratio mapping).**
   ``market_observations`` carry USD prices only, so an observation cannot
   be converted to an absolute SOL price without a SOL/USD rate we do not
   store. What IS currency-independent is the price *ratio* between
   consecutive observations. Moving a constant-product state to
   ``spot * ratio`` while preserving ``k`` gives
   ``virtual_sol' = virtual_sol * sqrt(ratio)`` and
   ``virtual_tokens' = k / virtual_sol'``; the token delta is applied to
   ``real_tokens_remaining`` (virtual/real offset is constant on the
   curve). The same rescale applies to PumpSwap pools. Documented
   approximations: (a) all observed price movement is attributed to trades
   on this venue; (b) other traders' fees are ignored in the rescale;
   (c) the FIRST observation for a mint only anchors the ratio baseline —
   it does not move the state, because its absolute SOL level is unknown.
   Consequence: state spot prices are exact at create time and track
   observed *relative* movement thereafter.

4. **Migration event -> PumpSwap pool.** When a migration is observed, the
   tracked curve state converts to a ``PoolState`` preserving the spot
   price, with ``sol_reserve`` = the curve's net SOL bought (the SOL
   actually raised on the curve — a conservative lower bound for pool
   depth, since the real migration also seeds the token side from
   reserves we cannot observe) and ``token_reserve = sol_reserve / spot``.
   If no curve state was ever tracked for the mint (create missed), the
   provider returns ``None`` for it: strategies WAIT/REJECT with
   "no reconstructable market state" and the executor fails orders with
   ``stale_or_missing_market_state`` rather than inventing reserves.

``intervening_trades`` is deliberately NOT implemented: with no per-trade
stream there are no intervening trades to apply, so the fill engine falls
back to the landing-time ``get_state`` — which by then includes any
observation-driven rescaling. Queue-position cost is therefore captured
only at observation granularity, not per-trade. That is a known,
documented limitation of the free data set, not a hidden one.

PAPER TRADING ONLY: this module only reconstructs state for simulation.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Optional

from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from ingestion.data_classification import MARKET_STATE_CLASS
from intelligence.common import naive

log = logging.getLogger("runner.market_state")

# virtual_tokens - real_tokens at launch is a constant offset on the curve.
VIRTUAL_REAL_OFFSET = curve.LAUNCH_VIRTUAL_TOKENS - curve.LAUNCH_REAL_TOKENS


def _as_float(value) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


#: While a mint's last chain-stream update is younger than this, the
#: streamed state is authoritative and DexScreener ratio rescaling
#: stands down. Matches the 120 s staleness threshold used for exits
#: (EXIT_STALE_THRESHOLD_SECONDS in runner/paper_trader.py).
STREAM_FRESH_SECONDS = 120.0


class ReconstructedStateProvider:
    """State-provider protocol (see execution/fill_engine) over stored data."""

    def __init__(self):
        self._states: dict[str, object] = {}
        self._last_usd_price: dict[str, float] = {}
        self._last_observation_at: dict[str, datetime] = {}
        self._seed_source: dict[str, str] = {}
        self._state_source: dict[str, str] = {}
        self._last_stream_at: dict[str, datetime] = {}

    # ------------------------------------------------------------------
    # Seeding
    # ------------------------------------------------------------------

    def seed_create(self, mint: str, raw_payload: Optional[dict] = None):
        """Seed the launch curve state for a newly created mint.

        Idempotent: an existing (possibly fill/observation-evolved) state
        is never reset by a duplicate create.
        """
        existing = self._states.get(mint)
        if existing is not None:
            return existing
        payload = raw_payload or {}
        vsol = _as_float(payload.get("vSolInBondingCurve"))
        vtok = _as_float(payload.get("vTokensInBondingCurve"))
        if vsol is not None and vtok is not None:
            state = curve.CurveState(
                virtual_sol=vsol,
                virtual_tokens=vtok,
                real_tokens_remaining=max(vtok - VIRTUAL_REAL_OFFSET, 0.0),
            )
            self._seed_source[mint] = "create_payload_virtual_reserves"
        else:
            state = curve.launch_state()
            self._seed_source[mint] = "create_launch_constants"
        self._states[mint] = state
        self._state_source.setdefault(mint, "reconstructed")
        return state

    def seed_graduated(self, mint: str):
        """Convert a tracked curve state to a PumpSwap pool at migration.

        Returns the PoolState, the existing pool state, or None when no
        curve state exists to convert (state stays unreconstructable).
        """
        state = self._states.get(mint)
        if state is None or isinstance(state, pumpswap.PoolState):
            return state
        spot = state.spot_price
        # On-chain, the 0.015 SOL migration fee is deducted from the curve
        # before the SOL moves to the pool (Phase 7 / F-37): seed the pool
        # with what actually arrives, not what the curve raised.
        sol_reserve = max(state.net_sol_bought - curve.MIGRATION_FEE_SOL, 0.0)
        if spot <= 0 or sol_reserve <= 0:
            # Graduated with no SOL raised on our tracked curve: no honest
            # pool can be derived.
            log.info("migration for %s: curve raised no tracked SOL; "
                     "pool state unreconstructable", mint)
            return None
        pool = pumpswap.PoolState(
            sol_reserve=sol_reserve,
            token_reserve=sol_reserve / spot,
            canonical=True,
        )
        self._states[mint] = pool
        self._seed_source[mint] = "migration_from_tracked_curve"
        return pool

    # ------------------------------------------------------------------
    # Live chain state (curve stream — see module docs, source 0)
    # ------------------------------------------------------------------

    def apply_chain_state(self, mint: str, state,
                          observed_at: Optional[datetime] = None) -> bool:
        """Install an exact bonding-curve state delivered by the
        account stream. Returns False (no change) when the tracked
        state is a PumpSwap pool — a graduated mint's curve account
        no longer prices it — or when ``state`` is not a CurveState.
        """
        if not isinstance(state, curve.CurveState):
            return False
        existing = self._states.get(mint)
        if isinstance(existing, pumpswap.PoolState):
            return False
        self._states[mint] = state.copy()
        self._state_source[mint] = "chain_stream"
        when = naive(observed_at) if observed_at is not None else None
        if when is not None:
            self._last_stream_at[mint] = when
            self._last_observation_at[mint] = when
        return True

    def state_source(self, mint: str) -> Optional[str]:
        return self._state_source.get(mint)

    def last_stream_at(self, mint: str) -> Optional[datetime]:
        return self._last_stream_at.get(mint)

    def stream_fresh(self, mint: str,
                     at: Optional[datetime] = None) -> bool:
        """True while the mint's last stream update is within
        STREAM_FRESH_SECONDS of ``at`` (default: the last stream
        update's own frame — callers pass the observation time)."""
        last = self._last_stream_at.get(mint)
        if last is None:
            return False
        if at is None:
            return True
        return (naive(at) - last).total_seconds() <= STREAM_FRESH_SECONDS

    # ------------------------------------------------------------------
    # Observation-driven implied state (ratio mapping — see module docs)
    # ------------------------------------------------------------------

    def apply_observation(self, mint: str, mark_price_usd: Optional[float],
                          observed_at: Optional[datetime] = None) -> bool:
        """Fold one DexScreener observation into the tracked state.

        Returns True when the state was rescaled. The first observation
        only anchors the USD baseline (returns False).

        While the mint's chain-stream state is fresh (see
        :meth:`stream_fresh`), the streamed reserves are authoritative:
        the USD baseline is still recorded (so a later fallback resumes
        from the latest anchor) but NO rescale is applied — rescaling
        exact chain state by a poll-ratio would double-count the very
        trades the stream already delivered, and the observation does
        not refresh ``_last_observation_at`` (the stream owns freshness
        for the mint; if the stream dies, its timestamp ages out and
        this method resumes its pre-stream behaviour unchanged).
        """
        if mark_price_usd is None or mark_price_usd <= 0:
            return False
        if self.stream_fresh(mint, observed_at):
            self._last_usd_price[mint] = float(mark_price_usd)
            return False
        if observed_at is not None:
            self._last_observation_at[mint] = naive(observed_at)
        previous = self._last_usd_price.get(mint)
        self._last_usd_price[mint] = float(mark_price_usd)
        state = self._states.get(mint)
        if state is None or previous is None or previous <= 0:
            return False
        ratio = float(mark_price_usd) / previous
        if ratio == 1.0:
            return False
        factor = math.sqrt(ratio)
        if isinstance(state, curve.CurveState):
            new_vsol = state.virtual_sol * factor
            new_vtok = state.k / new_vsol
            delta_tokens = state.virtual_tokens - new_vtok
            self._states[mint] = curve.CurveState(
                virtual_sol=new_vsol,
                virtual_tokens=new_vtok,
                real_tokens_remaining=min(
                    max(state.real_tokens_remaining - delta_tokens, 0.0),
                    curve.LAUNCH_REAL_TOKENS),
            )
        else:  # PoolState
            new_sol = state.sol_reserve * factor
            new_tokens = (state.sol_reserve * state.token_reserve) / new_sol
            self._states[mint] = pumpswap.PoolState(
                sol_reserve=new_sol,
                token_reserve=new_tokens,
                canonical=state.canonical,
            )
        return True

    # ------------------------------------------------------------------
    # Fill-engine provider protocol
    # ------------------------------------------------------------------

    def get_state(self, mint: str, at_time: Optional[datetime] = None):
        """Current reconstructed state (a copy), or None if unreconstructable.

        Historical states are not kept: ``at_time`` is accepted for the
        protocol and the current state is returned — decision and landing
        states differ only by fills/observations applied in between, which
        is exactly the landing-time repricing the fill engine performs.
        """
        state = self._states.get(mint)
        return state.copy() if state is not None else None

    def set_state(self, mint: str, state) -> None:
        """Called by the paper executor with the post-fill state."""
        if state is not None:
            self._states[mint] = state.copy()

    # NOTE: no intervening_trades() — see module docstring.

    # ------------------------------------------------------------------
    # Introspection for the runner / health checks
    # ------------------------------------------------------------------

    def has_state(self, mint: str) -> bool:
        return mint in self._states

    def seed_source(self, mint: str) -> Optional[str]:
        return self._seed_source.get(mint)

    def last_observation_at(self, mint: str) -> Optional[datetime]:
        return self._last_observation_at.get(mint)

    def observation_age_seconds(
        self, mint: str, now: Optional[datetime] = None,
    ) -> Optional[float]:
        """Seconds since this mint's state last absorbed a real
        observation. None when it never has — the state is then pure
        launch-constant reconstruction and must not be read as a
        current market value."""
        last = self._last_observation_at.get(mint)
        if last is None:
            return None
        from datetime import datetime as _dt, timezone as _tz
        current = naive(now) if now is not None else naive(
            _dt.now(_tz.utc))
        return max(0.0, (current - last).total_seconds())

    def is_stale(
        self, mint: str, max_age_seconds: float,
        now: Optional[datetime] = None,
    ) -> bool:
        """True when the state has no observation at all, or its last
        observation is older than ``max_age_seconds``. Stale
        reconstructed state is never a current price (Phase 3 rule)."""
        age = self.observation_age_seconds(mint, now)
        return age is None or age > max_age_seconds

    def last_usd_price(self, mint: str) -> Optional[float]:
        return self._last_usd_price.get(mint)

    def tracked_mints(self) -> list[str]:
        return sorted(self._states)

    def export_state(self, mint: str) -> Optional[dict]:
        """Serialize the tracked state for ``mint`` (dashboard pricing).

        Returns the reserve fields the bonding-curve / PumpSwap
        simulators need to price an exit for any quantity, or None when
        no state is tracked. Prices are SOL-denominated.
        """
        state = self._states.get(mint)
        if state is None:
            return None
        # Phase 3: exported snapshots are RECONSTRUCTED model state —
        # labelled as such, with the last real observation time so
        # consumers can judge staleness instead of trusting the export
        # timestamp as freshness.
        common = {
            "seed_source": self._seed_source.get(mint),
            "data_class": MARKET_STATE_CLASS,
            "last_observation_at": self._last_observation_at.get(mint),
        }
        if isinstance(state, curve.CurveState):
            return {
                "mint": mint, "venue": "curve",
                "virtual_sol": state.virtual_sol,
                "virtual_tokens": state.virtual_tokens,
                "real_tokens_remaining": state.real_tokens_remaining,
                "sol_reserve": None, "token_reserve": None,
                "spot_price_sol": state.spot_price,
                **common,
            }
        return {
            "mint": mint, "venue": "pumpswap",
            "virtual_sol": None, "virtual_tokens": None,
            "real_tokens_remaining": None,
            "sol_reserve": state.sol_reserve,
            "token_reserve": state.token_reserve,
            "spot_price_sol": state.spot_price,
            **common,
        }
