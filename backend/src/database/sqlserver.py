"""Stage 8 — SQL Server client using pyodbc (parameterized queries, context manager)."""

import logging
from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import pyodbc
except ImportError:
    pyodbc = None  # type: ignore


def now_utc() -> datetime:
    """Current UTC time for DB datetime2 columns."""
    return datetime.now(timezone.utc)


class SqlServerClient:
    """SQL Server client: connect via ODBC, provide cursor context manager."""

    def __init__(self, connection_string: str) -> None:
        if not connection_string or not connection_string.strip():
            raise ValueError(
                "connection_string is required. Configure SQLSERVER_CONNECTION_STRING or "
                "SQLSERVER_SERVER, SQLSERVER_DATABASE, SQLSERVER_UID, SQLSERVER_PWD "
                "(and SQLSERVER_DRIVER if no ODBC driver is auto-detected)."
            )
        if pyodbc is None:
            raise RuntimeError("pyodbc is not installed; install with: pip install pyodbc")
        self._connection_string = connection_string.strip()
        self._cursor_scope: ContextVar[Optional[pyodbc.Connection]] = ContextVar(
            "sqlserver_cursor_scope", default=None
        )

    @property
    def connection_string(self) -> str:
        return self._connection_string

    def begin_transaction(self):
        from src.infrastructure.database.sql_transaction import SqlServerTransaction

        return SqlServerTransaction(self.connection_string)

    @contextmanager
    def reuse_cursor_connection(self) -> Generator[None, None, None]:
        """Reuse a connection for sequential cursors, preserving each cursor's transaction."""
        if self._cursor_scope.get() is not None:
            yield
            return
        conn = pyodbc.connect(self._connection_string)
        token = self._cursor_scope.set(conn)
        try:
            yield
        finally:
            self._cursor_scope.reset(token)
            with suppress(Exception):
                conn.close()

    @contextmanager
    def cursor(self) -> Generator["pyodbc.Cursor", None, None]:
        """Yield a cursor. Commit on success, roll back on exception."""
        reused = self._cursor_scope.get()
        conn = reused
        cur: Optional[pyodbc.Cursor] = None
        try:
            if conn is None:
                conn = pyodbc.connect(self._connection_string)
            cur = conn.cursor()
            yield cur
            conn.commit()
        except Exception as e:
            if conn:
                try:
                    conn.rollback()
                except Exception:  # nosec B110
                    # On a broken scoped connection, subsequent cursors open their own connection.
                    if reused is not None:
                        self._cursor_scope.set(None)
            logger.exception("SQL Server operation failed: %s", e)
            raise
        finally:
            if reused is not None and cur is not None:
                with suppress(Exception):
                    cur.close()
            if conn is not None and reused is None:
                try:
                    conn.close()
                except Exception:  # nosec B110
                    # Best-effort close so original error still propagates.
                    pass
