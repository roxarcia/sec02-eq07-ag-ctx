"""SQLAlchemy database layer compatible with PostgreSQL and local SQLite fallback."""

from __future__ import annotations

import importlib.util
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Generator, Optional

from dotenv import load_dotenv
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    create_engine,
    event,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_SQLITE_PATH = PROJECT_ROOT / "ag_ctx.db"


def normalize_database_url(raw_url: Optional[str]) -> str:
    """Resolve DATABASE_URL with automatic SQLite fallback and PostgreSQL driver normalization."""
    url = (raw_url or "").strip()
    if not url:
        return f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"

    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]

    if url.startswith("postgresql://"):
        has_psycopg2 = importlib.util.find_spec("psycopg2") is not None
        has_psycopg3 = importlib.util.find_spec("psycopg") is not None
        if not has_psycopg2 and has_psycopg3:
            url = "postgresql+psycopg://" + url[len("postgresql://") :]

    return url


def get_database_url() -> str:
    """Read DATABASE_URL from environment or default to local SQLite."""
    return normalize_database_url(os.getenv("DATABASE_URL"))


def build_engine(database_url: Optional[str] = None) -> Engine:
    """Create a SQLAlchemy Engine configured for SQLite or PostgreSQL."""
    resolved_url = normalize_database_url(database_url) if database_url is not None else get_database_url()
    connect_args = {}
    if resolved_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False

    eng = create_engine(
        resolved_url,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )

    if resolved_url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return eng


class Base(DeclarativeBase):
    """Declarative base for AG-CTX relational tables."""


class BusinessProfile(Base):
    __tablename__ = "business_profiles"

    business_profile_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    company_name: Mapped[str] = mapped_column(String(150), nullable=False)
    industry: Mapped[str] = mapped_column(String(100), nullable=False)
    value_proposition: Mapped[str] = mapped_column(Text, nullable=False)
    country_market: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.current_timestamp(),
        nullable=False,
    )


class CatalogItem(Base):
    __tablename__ = "catalog_items"

    item_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    business_profile_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("business_profiles.business_profile_id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    subcategory: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    attributes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    list_price: Mapped[Optional[float]] = mapped_column(Numeric(12, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    is_available: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    stock_qty: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Promotion(Base):
    __tablename__ = "promotions"

    promo_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    business_profile_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("business_profiles.business_profile_id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    discount_pct: Mapped[Optional[float]] = mapped_column(Numeric(5, 2), nullable=True)
    target_category: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Audience(Base):
    __tablename__ = "audiences"

    audience_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    business_profile_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("business_profiles.business_profile_id", ondelete="CASCADE"), nullable=False, index=True
    )
    segment_name: Mapped[str] = mapped_column(String(100), nullable=False)
    demographics: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    interests_needs: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    preferred_channels: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)


class BrandGovernance(Base):
    __tablename__ = "brand_governance"

    governance_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_profile_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("business_profiles.business_profile_id", ondelete="CASCADE"), nullable=False, index=True
    )
    dimension: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    rule_key: Mapped[str] = mapped_column(String(100), nullable=False)
    rule_value: Mapped[str] = mapped_column(Text, nullable=False)
    valid_from: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    valid_to: Mapped[Optional[date]] = mapped_column(Date, nullable=True)


class CtxExecutionLog(Base):
    __tablename__ = "ctx_execution_logs"

    log_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    iteration: Mapped[int] = mapped_column(Integer, nullable=False)
    business_profile_id: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    user_request: Mapped[str] = mapped_column(Text, nullable=False)
    extracted_intent: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sql_queries_run: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    facts_delivered: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    gaps_detected: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


engine: Engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(target_engine: Optional[Engine] = None) -> None:
    """Create all tables if they do not exist."""
    Base.metadata.create_all(bind=target_engine or engine)


def check_db_connection(db: Session) -> bool:
    """Verify live database connectivity with a lightweight SELECT 1 query."""
    try:
        db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
