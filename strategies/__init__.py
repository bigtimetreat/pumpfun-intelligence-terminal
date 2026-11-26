"""Five independent paper-trading strategies — spec Part 10.

Deterministic Python only; no LLM is ever in the decision or execution
path. Every strategy returns BUY / WAIT / REJECT / EXIT / HOLD with a
timestamp, strategy id, reason and confidence, and persists every decision
(including REJECT/WAIT) to strategy_decisions.
"""
