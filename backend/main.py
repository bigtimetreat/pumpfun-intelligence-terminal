"""FastAPI backend — Phase 1 foundation skeleton.

PAPER TRADING ONLY (spec Part 19): this app exposes read-only status/data
endpoints. There is no wallet, signing, or live-trading code anywhere.
"""
from __future__ import annotations

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.api.dashboard import router as dashboard_router
from backend.core.config import PAPER_ONLY, load_settings, load_strategies
from backend.database import session as db_session
from backend.database.schema import SystemHealth, Token

VERSION = "0.1.0"


def create_app() -> FastAPI:
    app = FastAPI(title="Pump.fun AI Trading Intelligence Terminal", version=VERSION)
    app.include_router(dashboard_router)

    @app.on_event("startup")
    def _startup() -> None:
        db_session.create_all()

    @app.get("/health")
    def health(db: Session = Depends(db_session.get_db)):
        db_ok = True
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            db_ok = False
        return {"status": "ok" if db_ok else "degraded", "paper_only": PAPER_ONLY,
                "db": "ok" if db_ok else "error", "version": VERSION}

    @app.get("/api/system/health")
    def system_health(db: Session = Depends(db_session.get_db)):
        rows = db.query(SystemHealth).order_by(SystemHealth.id.desc()).limit(50).all()
        return {"paper_only": PAPER_ONLY,
                "components": [{"component": r.component, "status": r.status,
                                "detail": r.detail} for r in rows]}

    @app.get("/api/tokens")
    def tokens(db: Session = Depends(db_session.get_db), limit: int = 50):
        rows = db.query(Token).order_by(Token.id.desc()).limit(limit).all()
        return {"tokens": [{"mint": t.mint, "name": t.name, "symbol": t.symbol,
                            "creator_wallet": t.creator_wallet, "slot": t.slot,
                            "status": t.status} for t in rows]}

    @app.get("/api/strategies/status")
    def strategies_status(db: Session = Depends(db_session.get_db)):
        # Phase 4 (fixes F-17): real per-strategy status from the
        # data-availability probes + the strategies' own decision
        # records — no longer a hard-coded "not_started".
        from strategies.status import strategy_statuses
        return {"paper_only": PAPER_ONLY,
                "strategies": strategy_statuses(db)}

    return app


app = create_app()
