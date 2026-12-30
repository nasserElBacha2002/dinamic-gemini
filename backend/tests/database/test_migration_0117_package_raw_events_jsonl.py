"""Migration 0117 — durable JSONL bytes for local inventory packages."""

from __future__ import annotations

from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "src" / "database" / "migrations" / "versions"


def test_migration_0117_adds_raw_events_jsonl_column() -> None:
    sql = (MIGRATIONS / "0117_din735_package_raw_events_jsonl.sql").read_text(
        encoding="utf-8"
    )
    assert "raw_events_jsonl" in sql
    assert "NVARCHAR(MAX)" in sql
    assert "COL_LENGTH" in sql
    assert "ADD raw_events_jsonl" in sql


def test_migration_0117_down_drops_additive_column() -> None:
    down = (MIGRATIONS / "0117_din735_package_raw_events_jsonl.down.sql").read_text(
        encoding="utf-8"
    )
    assert "DROP COLUMN raw_events_jsonl" in down
