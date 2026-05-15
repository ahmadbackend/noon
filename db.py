"""Database engine / session helpers."""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import config
from models import Base

engine = create_engine(config.DB_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def init_db() -> None:
    """Create all tables if they do not exist."""
    Base.metadata.create_all(engine)


def get_session() -> Session:
    return SessionLocal()
