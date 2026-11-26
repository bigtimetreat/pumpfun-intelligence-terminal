"""Trade journal (Part 16) — a permanent record of trades AND rejections.

For every paper trade and every rejected token a strategy evaluated, the
journal records: what was known at entry, which filters passed / failed,
the simulated price, the subsequent outcome when known, an
alternative-entry counterfactual where the data allows one, and the net
simulated result. Rejected tokens that later performed well are
MISSSED OPPORTUNITIES and are queryable — a strategy must not look good
merely by ignoring what it missed.

All results recorded here are SIMULATED (paper trading only).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from backend.database.schema import TradeJournal
from intelligence.common import naive


def alternative_entry_result(alternative_entry_price, exit_price,
                             position_size_sol: float = 0.5):
    """Counterfactual hook: net simulated P&L (SOL, before explicit
    costs) had we entered at ``alternative_entry_price`` instead and
    exited at ``exit_price``. Returns None when the data does not allow
    the comparison — never fabricates a counterfactual."""
    if not alternative_entry_price or not exit_price or alternative_entry_price <= 0:
        return None
    tokens = position_size_sol / alternative_entry_price
    return tokens * exit_price - position_size_sol


class JournalWriter:
    def __init__(self, session):
        self.session = session

    def record_trade(self, trade, entry_context: dict | None = None,
                     outcome_notes: dict | None = None) -> TradeJournal:
        """Journal one paper trade. ``trade`` may be a PaperTrade row or
        a backtesting TradeRecord."""
        ctx = dict(entry_context or {})
        outcome = dict(outcome_notes or {})
        if hasattr(trade, "entry_price"):
            ctx.setdefault("simulated_price", trade.entry_price)
        if "alternative_entry_price" in ctx and hasattr(trade, "exit_price"):
            cf = alternative_entry_result(ctx.get("alternative_entry_price"),
                                          trade.exit_price)
            if cf is not None:
                outcome.setdefault("alternative_entry_counterfactual_sol", cf)
        net = getattr(trade, "net_pnl_sol", None)
        if net is None:
            net = getattr(trade, "net_realized_simulated_sol", None)
        row = TradeJournal(
            trade_id=getattr(trade, "id", None) or getattr(trade, "db_trade_id", None),
            strategy=getattr(trade, "strategy", None) or ctx.get("strategy"),
            mint=getattr(trade, "mint", None),
            entry_context=json.dumps(ctx, default=str, sort_keys=True),
            outcome_notes=json.dumps(
                {**outcome, "simulated": True,
                 "status": getattr(trade, "status", "CLOSED"),
                 "unsellable": bool(getattr(trade, "unsellable", False))},
                default=str, sort_keys=True),
            net_realized_simulated_sol=net,
            journaled_at=getattr(trade, "exit_time", None)
                         or datetime.now(timezone.utc))
        self.session.add(row)
        self.session.commit()
        return row

    def record_rejection(self, strategy: str, mint: str, reason: str,
                         known_at_entry: dict | None = None,
                         filters_passed=None, filters_failed=None,
                         simulated_price: float | None = None,
                         subsequent_outcome: dict | None = None,
                         journaled_at: datetime | None = None) -> TradeJournal:
        """Journal a rejected token — including what happened to it
        afterwards, when known, so missed opportunities stay visible."""
        ctx = {"decision": "REJECT", "reason": reason,
               "known_at_entry": known_at_entry or {},
               "filters_passed": list(filters_passed or []),
               "filters_failed": list(filters_failed or []),
               "simulated_price": simulated_price}
        outcome = dict(subsequent_outcome or {})
        outcome["simulated"] = True
        row = TradeJournal(
            trade_id=None, strategy=strategy, mint=mint,
            entry_context=json.dumps(ctx, default=str, sort_keys=True),
            outcome_notes=json.dumps(outcome, default=str, sort_keys=True),
            net_realized_simulated_sol=None,
            journaled_at=journaled_at or datetime.now(timezone.utc))
        self.session.add(row)
        self.session.commit()
        return row


def _parse(text):
    try:
        return json.loads(text) if text else {}
    except (ValueError, TypeError):
        return {}


def missed_opportunities(session, min_return_pct: float = 50.0,
                         strategy: str | None = None):
    """Rejected tokens that subsequently performed: journal rows whose
    decision was REJECT and whose recorded subsequent return meets
    ``min_return_pct``. Returns a list of dicts (descriptive records)."""
    q = session.query(TradeJournal)
    if strategy:
        q = q.filter(TradeJournal.strategy == strategy)
    out = []
    for row in q.all():
        ctx = _parse(row.entry_context)
        if ctx.get("decision") != "REJECT":
            continue
        outcome = _parse(row.outcome_notes)
        ret = outcome.get("return_pct_after_rejection")
        if ret is None and outcome.get("final_price") and ctx.get("simulated_price"):
            ret = (outcome["final_price"] / ctx["simulated_price"] - 1.0) * 100.0
        if ret is not None and ret >= min_return_pct:
            out.append({"strategy": row.strategy, "mint": row.mint,
                        "reason": ctx.get("reason"),
                        "rejected_at_price": ctx.get("simulated_price"),
                        "final_price": outcome.get("final_price"),
                        "return_pct_after_rejection": ret,
                        "journaled_at": naive(row.journaled_at)})
    return sorted(out, key=lambda d: d["return_pct_after_rejection"], reverse=True)


def journal_entries(session, strategy: str | None = None, mint: str | None = None):
    q = session.query(TradeJournal)
    if strategy:
        q = q.filter(TradeJournal.strategy == strategy)
    if mint:
        q = q.filter(TradeJournal.mint == mint)
    return q.order_by(TradeJournal.id).all()
