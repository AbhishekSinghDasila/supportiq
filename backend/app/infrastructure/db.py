"""Engine, session factory and the SQLAlchemy Unit of Work."""
from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.infrastructure.orm import Base
from app.infrastructure.repositories import (
    SqlAuditRepository,
    SqlKnowledgeRepository,
    SqlOutboxRepository,
    SqlTenantRepository,
    SqlTicketRepository,
    SqlUserRepository,
)


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool  # share one in-memory DB across threads (tests)
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # SQLite needs FK enforcement switched on
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        return engine
    # Postgres: pooled connections; pre_ping drops dead connections after failover.
    return create_engine(url, pool_size=10, max_overflow=20, pool_pre_ping=True, pool_recycle=1800)


def create_schema(engine: Engine) -> None:
    """Dev/test convenience. Production uses migrations (Alembic) in an init job."""
    Base.metadata.create_all(engine)


class SqlUnitOfWork:
    def __init__(self, session_factory: sessionmaker[Session]):
        self._session_factory = session_factory

    def __enter__(self) -> SqlUnitOfWork:
        self.session = self._session_factory()
        s = self.session
        self.tenants = SqlTenantRepository(s)
        self.users = SqlUserRepository(s)
        self.tickets = SqlTicketRepository(s)
        self.kb = SqlKnowledgeRepository(s)
        self.audit = SqlAuditRepository(s)
        self.outbox = SqlOutboxRepository(s)
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is not None:
            self.session.rollback()
        self.session.close()

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
