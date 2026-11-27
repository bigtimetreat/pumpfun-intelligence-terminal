"""Engine / session factory for the local SQLite research database.

Reads the configured path from ``config/settings.yaml`` via
``backend.core.config``. ``create_all()`` creates every Part 18 table.
``get_db()`` is the FastAPI dependency.
"""
from __future__ import annotations

import pathlib

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.core.config import database_path
from backend.database.schema import Base


def make_engine(db_path: pathlib.Path | str | None = None):
    path = pathlib.Path(db_path) if db_path is not None else database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    eng = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _set_sqlite_pragmas(dbapi_connection, connection_record):
        # F-22: WAL + a generous busy timeout so concurrent writers
        # (runner, collectors, dashboard reads) wait instead of failing
        # with "database is locked"; NORMAL synchronous is safe under WAL.
        try:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
                cursor.execute("PRAGMA synchronous=NORMAL")
            finally:
                cursor.close()
        except Exception:
            pass

    return eng


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def create_all(bind=None) -> None:
    target = bind or engine
    Base.metadata.create_all(bind=target)
    # Phase 3: additive columns on existing tables (see migrations.py).
    from backend.database.migrations import ensure_added_columns
    ensure_added_columns(target)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
