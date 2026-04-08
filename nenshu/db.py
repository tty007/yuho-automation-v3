"""SQLAlchemy models and session helpers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker


class Base(DeclarativeBase):
    pass


class Company(Base):
    __tablename__ = "companies"

    edinet_code = Column(String(8), primary_key=True)
    securities_code = Column(String(8), index=True, nullable=True)
    name = Column(String(255), nullable=False)
    name_en = Column(String(255), nullable=True)
    listing_segment = Column(String(64), nullable=True)
    sector = Column(String(64), nullable=True)
    fiscal_year_end = Column(String(8), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    documents = relationship("Document", back_populates="company")


class Document(Base):
    __tablename__ = "documents"

    doc_id = Column(String(32), primary_key=True)
    edinet_code = Column(String(8), ForeignKey("companies.edinet_code"), index=True)
    doc_type_code = Column(String(8), nullable=False)
    doc_description = Column(String(255), nullable=True)
    period_start = Column(String(16), nullable=True)
    period_end = Column(String(16), nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    xbrl_path = Column(String(512), nullable=True)
    status = Column(String(32), default="discovered")  # discovered/downloaded/extracted/failed
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    company = relationship("Company", back_populates="documents")
    facts = relationship("Fact", back_populates="document", cascade="all, delete-orphan")
    articles = relationship("Article", back_populates="document", cascade="all, delete-orphan")


class Fact(Base):
    __tablename__ = "facts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    doc_id = Column(String(32), ForeignKey("documents.doc_id"), index=True)
    key = Column(String(128), nullable=False, index=True)
    value_text = Column(Text, nullable=True)
    value_num = Column(Float, nullable=True)
    unit = Column(String(32), nullable=True)
    period = Column(String(32), nullable=True)
    context_ref = Column(String(64), nullable=True)

    document = relationship("Document", back_populates="facts")


class Article(Base):
    __tablename__ = "articles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    doc_id = Column(String(32), ForeignKey("documents.doc_id"), index=True)
    status = Column(String(32), default="draft")
    # draft / generated / approved / published / failed / rejected
    wp_post_id = Column(Integer, nullable=True)
    title = Column(String(255), nullable=True)
    slug = Column(String(255), nullable=True)
    body_md = Column(Text, nullable=True)
    body_html = Column(Text, nullable=True)
    eyecatch_path = Column(String(512), nullable=True)
    model = Column(String(64), nullable=True)
    tokens_in = Column(Integer, default=0)
    tokens_out = Column(Integer, default=0)
    cost_usd = Column(Float, default=0.0)
    generated_at = Column(DateTime, nullable=True)
    published_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)

    document = relationship("Document", back_populates="articles")


class Run(Base):
    __tablename__ = "runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    type = Column(String(32), nullable=False)  # fetch/extract/generate/publish/run-all
    started_at = Column(DateTime, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)
    ok = Column(Integer, default=0)  # 0/1
    items_processed = Column(Integer, default=0)
    error = Column(Text, nullable=True)


_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def init_db(db_path: Path) -> None:
    global _engine, _SessionLocal
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _engine = create_engine(f"sqlite:///{db_path}", future=True)
    Base.metadata.create_all(_engine)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope() -> Iterator[Session]:
    if _SessionLocal is None:
        raise RuntimeError("DB not initialized. Call init_db() first.")
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
