"""Migration 0119 — expected checksum columns on remote transfers."""

from __future__ import annotations

from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "src" / "database" / "migrations" / "versions"


def test_migration_0119_adds_expected_checksum_columns() -> None:
    sql = (MIGRATIONS / "0119_din757_transfer_package_checksums.sql").read_text(encoding="utf-8")
    assert "expected_package_checksum_sha256" in sql
    assert "expected_csv_checksum_sha256" in sql


def test_migration_0119_down_drops_columns() -> None:
    down = (MIGRATIONS / "0119_din757_transfer_package_checksums.down.sql").read_text(
        encoding="utf-8"
    )
    assert "DROP COLUMN expected_package_checksum_sha256" in down
    assert "DROP COLUMN expected_csv_checksum_sha256" in down
