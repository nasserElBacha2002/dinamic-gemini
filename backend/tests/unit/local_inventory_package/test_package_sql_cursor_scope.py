from unittest.mock import Mock

import pytest

from src.database import sqlserver


def test_confirm_cursor_scope_reuses_connection_with_independent_commits(monkeypatch) -> None:
    first, second = Mock(), Mock()
    connection = Mock()
    connection.cursor.side_effect = [first, second]
    connect = Mock(return_value=connection)
    monkeypatch.setattr(sqlserver.pyodbc, "connect", connect)
    client = sqlserver.SqlServerClient("test-double-no-network")
    with client.reuse_cursor_connection():
        with client.cursor() as cursor:
            assert cursor is first
        with pytest.raises(ValueError, match="injected"):
            with client.cursor() as cursor:
                assert cursor is second
                raise ValueError("injected")
        connection.close.assert_not_called()
        connection.commit.assert_called_once()
        connection.rollback.assert_called_once()
    connect.assert_called_once()
    first.close.assert_called_once()
    second.close.assert_called_once()
    connection.close.assert_called_once()
