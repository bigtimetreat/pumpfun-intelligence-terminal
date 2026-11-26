"""Engine / session factory for the local SQLite research database.

Reads the configured path from ``config/settings.yaml`` via
``backend.core.config``. ``create_all()`` creates every Part 18 table.
``get_db()`` is the FastAPI dependency.
"""
from __future__ import annotations

import pathlib

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.core.config import database_path
from backend.database.schema import Base


def make_engine(db_path: pathlib.Path | str | None = None):
    path = pathlib.Path(db_path) if db_path is not None else database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def create_all(bind=None) -> None:
    Base.metadata.create_all(bind=bind or engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
