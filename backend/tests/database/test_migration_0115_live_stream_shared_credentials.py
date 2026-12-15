"""Migration 0115 — drop per-username UNIQUE on live channel credentials."""

from __future__ import annotations

from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "src" / "database" / "migrations" / "versions"


def test_migration_0115_drops_username_unique_constraints() -> None:
    sql = (MIGRATIONS / "0115_din687_live_stream_shared_credentials.sql").read_text(
        encoding="utf-8"
    )
    assert "UQ_aisle_live_channel_pub_user" in sql
    assert "UQ_aisle_live_channel_read_user" in sql
    assert "IX_aisle_live_channel_publish_username" in sql
    assert "IX_aisle_live_channel_read_username" in sql


def test_migration_0115_down_restores_unique_constraints() -> None:
    down = (
        MIGRATIONS / "0115_din687_live_stream_shared_credentials.down.sql"
    ).read_text(encoding="utf-8")
    assert "UQ_aisle_live_channel_pub_user" in down
    assert "UQ_aisle_live_channel_read_user" in down
