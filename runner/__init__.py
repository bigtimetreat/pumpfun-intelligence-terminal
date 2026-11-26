"""Phase 7 — continuous paper trading runner.

``runner.paper_trader`` is ONE async process that runs ingestion, the
watchlist (audit + score), the five strategies, the paper executor, the
exit manager, heartbeats, the daily report and dashboard sync together.

PAPER TRADING ONLY. No wallet, keypair, signing or submission code exists
in this package or anywhere in this project; all capital is fictional.
"""
