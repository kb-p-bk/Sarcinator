"""SQLite connection and transaction management."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def open_db(db_path: Path | str) -> sqlite3.Connection:
    """Open a SQLite connection configured for Sarcinator workloads."""
    path = Path(db_path)
    if str(db_path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if str(db_path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block inside a SQLite transaction, committing or rolling back cleanly."""
    if conn.in_transaction:
        yield conn
        return
    try:
        conn.execute("BEGIN;")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
