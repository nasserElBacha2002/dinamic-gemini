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


def test_migration_0119_adds_transfer_checksum_columns() -> None:
    sql = (MIGRATIONS / "0119_din757_transfer_package_checksums.sql").read_text(encoding="utf-8")
    assert "expected_package_checksum_sha256" in sql
    assert "expected_csv_checksum_sha256" in sql


def test_migration_0120_adds_transfer_claim_fencing() -> None:
    sql = (MIGRATIONS / "0120_din757_transfer_claim_fencing.sql").read_text(encoding="utf-8")
    assert "claim_owner_id" in sql
    assert "claim_fencing_token" in sql
    assert "FK_remote_package_transfer_requests_inventory" in sql


def test_migration_0118_down_drops_tables() -> None:
    down = (
        MIGRATIONS / "0118_din757_raspberry_online_remote_import.down.sql"
    ).read_text(encoding="utf-8")
    assert "DROP TABLE dbo.remote_package_transfer_requests" in down
    assert "DROP TABLE dbo.raspberry_scanner_devices" in down
