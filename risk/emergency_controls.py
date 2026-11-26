"""Emergency controls — global and per-strategy paper-entry halts (Part 19).

File-backed JSON flag (default ``data/emergency_halt.json``) so a halt
survives restarts and can be set by any process. When halted, ALL new paper
entries are blocked; existing positions continue to be tracked and exited.
"""
from __future__ import annotations

import json
import pathlib

from backend.core.config import PROJECT_ROOT

DEFAULT_PATH = PROJECT_ROOT / "data" / "emergency_halt.json"


class EmergencyControls:
    def __init__(self, path=None):
        self.path = pathlib.Path(path) if path else DEFAULT_PATH

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"global_halt": False, "strategies": {}}

    def _write(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state, indent=2), encoding="utf-8")

    def set_global_halt(self, halted: bool, reason: str = "") -> None:
        state = self._read()
        state["global_halt"] = bool(halted)
        state["global_reason"] = reason
        self._write(state)

    def set_strategy_halt(self, strategy: str, halted: bool, reason: str = "") -> None:
        state = self._read()
        state.setdefault("strategies", {})[strategy] = {"halted": bool(halted), "reason": reason}
        self._write(state)

    def is_globally_halted(self) -> bool:
        return bool(self._read().get("global_halt"))

    def is_strategy_halted(self, strategy: str) -> bool:
        state = self._read()
        return bool(state.get("global_halt")
                    or state.get("strategies", {}).get(strategy, {}).get("halted"))

    def entries_allowed(self, strategy: str) -> tuple[bool, str]:
        state = self._read()
        if state.get("global_halt"):
            return False, f"global_emergency_halt: {state.get('global_reason', '')}"
        strat = state.get("strategies", {}).get(strategy, {})
        if strat.get("halted"):
            return False, f"strategy_emergency_halt: {strat.get('reason', '')}"
        return True, ""
