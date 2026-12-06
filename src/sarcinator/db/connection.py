"""SQLAlchemy Core engine, SQLite PRAGMA setup, and transaction management."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.pool import NullPool, StaticPool


def _configure_sqlite_connection(is_memory: bool) -> Any:
    def _on_connect(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute("PRAGMA busy_timeout = 5000;")
        if not is_memory:
            cursor.execute("PRAGMA journal_mode = WAL;")
            cursor.execute("PRAGMA synchronous = NORMAL;")
        cursor.close()

    return _on_connect


def create_db_engine(db_path: Path | str) -> Engine:
    """Create a SQLAlchemy Engine configured for Sarcinator SQLite workloads."""
    is_memory = str(db_path) == ":memory:"
    if is_memory:
        engine = create_engine(
            "sqlite:///:memory:",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    else:
        resolved = Path(db_path).resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            f"sqlite:///{resolved.as_posix()}",
            poolclass=NullPool,
            connect_args={"check_same_thread": False},
        )
    event.listen(engine, "connect", _configure_sqlite_connection(is_memory))
    return engine


def open_db(db_path: Path | str) -> Connection:
    """Open a configured SQLAlchemy Connection for the target SQLite database."""
    return create_db_engine(db_path).connect()


@contextmanager
def transaction(conn: Connection) -> Iterator[Connection]:
    """
    Run a block inside a committed transaction (supporting nested SAVEPOINTs).

    Handles SQLAlchemy 2.0 autobegin transparently so an earlier SELECT on `conn`
    never prevents an outer `with transaction(conn):` block from committing.
    """
    depth = int(conn.info.get("_tx_depth", 0))
    conn.info["_tx_depth"] = depth + 1
    try:
        if depth > 0:
            with conn.begin_nested():
                yield conn
        elif conn.in_transaction():
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        else:
            with conn.begin():
                yield conn
    finally:
        conn.info["_tx_depth"] = depth
