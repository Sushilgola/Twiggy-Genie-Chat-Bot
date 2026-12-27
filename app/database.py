"""
SQLAlchemy 2.0 database engine, session factory, and FastAPI dependency.

Supports MySQL (PyMySQL), PostgreSQL (psycopg), and SQLite test fallback
using the single `DB_ENGINE` env var in `.env`.
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from .config import DB_ENGINE, build_database_url

DATABASE_URL = build_database_url()

# SQLite requires `check_same_thread=False` for FastAPI background threads/TestClient
_connect_args = {"check_same_thread": False} if DB_ENGINE == "sqlite" else {}

engine = create_engine(
    DATABASE_URL,
    connect_args=_connect_args,
    pool_pre_ping=True,
    future=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
Base = declarative_base()


def get_db():
    """FastAPI dependency yielding a scoped SQLAlchemy session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Creates all Twiggy tables if they do not already exist."""
    from . import models  # noqa: F401 — ensure all ORM models are registered on Base

    Base.metadata.create_all(bind=engine)
