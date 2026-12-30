"""Migration 0116 — RAW physical event evidence for local inventory packages."""

from __future__ import annotations

from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "src" / "database" / "migrations" / "versions"


def test_migration_0116_creates_raw_events_table() -> None:
    sql = (MIGRATIONS / "0116_din735_package_raw_events.sql").read_text(encoding="utf-8")
    assert "local_inventory_package_raw_events" in sql
    assert "raw_event_count" in sql
    assert "raw_events_checksum_sha256" in sql
    assert "UX_local_inventory_package_raw_events_inv_export_event" in sql
    assert "ON DELETE CASCADE" in sql


def test_migration_0116_down_drops_additive_objects() -> None:
    down = (MIGRATIONS / "0116_din735_package_raw_events.down.sql").read_text(
        encoding="utf-8"
    )
    assert "DROP TABLE dbo.local_inventory_package_raw_events" in down
    assert "DROP COLUMN raw_event_count" in down
    assert "DROP COLUMN raw_events_checksum_sha256" in down
