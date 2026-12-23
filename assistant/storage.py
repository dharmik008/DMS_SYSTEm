"""
Where the assistant reads from: the live database through a read-only session,
or the in-memory sandbox of dummy records (sandbox.py).

Read-only is enforced three ways, so a bug in the assistant cannot write:
  * ReadOnlySession refuses to flush, so no ORM change can reach the database;
  * on PostgreSQL every transaction is opened READ ONLY, with a statement timeout;
  * the sandbox connection is switched to PRAGMA query_only once seeded.
Every session is rolled back and closed when the request ends; nothing commits.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Callable, Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


class ReadOnlyViolation(RuntimeError):
    """Something tried to write through the assistant's session."""


class ReadOnlySession(Session):
    """A session for reading only (see module docstring)."""


@event.listens_for(ReadOnlySession, 'before_flush')
def _refuse_writes(session, flush_context, instances):
    raise ReadOnlyViolation('The assistant has read-only database access.')


@event.listens_for(ReadOnlySession, 'after_begin')
def _read_only_transaction(session, transaction, connection):
    if connection.dialect.name != 'postgresql':
        return
    connection.exec_driver_sql('SET TRANSACTION READ ONLY')
    timeout_ms = int(session.info.get('statement_timeout_ms') or 0)
    if timeout_ms > 0:
        connection.exec_driver_sql(f'SET LOCAL statement_timeout = {timeout_ms}')


@contextmanager
def read_only_session(engine: Engine, statement_timeout_ms: int = 0) -> Iterator[Session]:
    session = ReadOnlySession(bind=engine, autoflush=False, expire_on_commit=False)
    session.info['statement_timeout_ms'] = statement_timeout_ms
    try:
        yield session
    finally:
        session.rollback()
        session.close()


class Sandbox:
    """
    The dummy dataset, kept in memory by each web process.

    Nothing is written to disk and nothing connects to the live database. The
    records are dated relative to the day they are built, and the set is rebuilt
    when the date changes, so "today's leads" always has something to find.
    """

    def __init__(self, seed: Callable[[Engine, datetime], None]):
        self._seed = seed
        self._lock = threading.Lock()
        self._engine: Engine | None = None
        self._built_on = None

    @contextmanager
    def session(self, now: datetime) -> Iterator[Session]:
        # One in-memory connection is shared, so sandbox requests take turns.
        with self._lock:
            if self._engine is None or self._built_on != now.date():
                self._rebuild(now)
            with read_only_session(self._engine) as session:
                yield session

    def _rebuild(self, now: datetime) -> None:
        engine = create_engine('sqlite://', poolclass=StaticPool,
                               connect_args={'check_same_thread': False})
        self._seed(engine, now)
        with engine.connect() as connection:
            connection.exec_driver_sql('PRAGMA query_only = ON')
        if self._engine is not None:
            self._engine.dispose()
        self._engine, self._built_on = engine, now.date()
