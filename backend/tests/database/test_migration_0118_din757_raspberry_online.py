"""Migration 0118 — Raspberry online / remote import tables."""

from __future__ import annotations

from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "src" / "database" / "migrations" / "versions"


def test_migration_0118_creates_device_and_transfer_tables() -> None:
    sql = (MIGRATIONS / "0118_din757_raspberry_online_remote_import.sql").read_text(
        encoding="utf-8"
    )
    assert "raspberry_scanner_devices" in sql
    assert "remote_package_transfer_requests" in sql
    assert "token_hash" in sql
    assert "idempotency_key" in sql


def test_migration_0118_down_drops_tables() -> None:
    down = (
        MIGRATIONS / "0118_din757_raspberry_online_remote_import.down.sql"
    ).read_text(encoding="utf-8")
    assert "DROP TABLE dbo.remote_package_transfer_requests" in down
    assert "DROP TABLE dbo.raspberry_scanner_devices" in down
