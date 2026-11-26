"""Monitoring for the paper-trading terminal (Phase 7).

health.py    — DB + heartbeat + provider status summary (CLI + callable).
alerts.py    — alert conditions (provider outage, halts, daily-loss halt).
audit_log.py — append-only audit_logs writer for runner lifecycle events.

PAPER TRADING ONLY: monitoring observes and records; it never trades.
"""
