"""SQL Server integration — remote_package_transfer_requests MERGE parameter binding."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from src.domain.raspberry_scanner.entities import RemotePackageTransferRequest
from src.infrastructure.repositories.sql_raspberry_scanner_repository import (
    SqlRaspberryScannerRepository,
)
from tests.support.sql_integration import sql_server_client_or_skip
from tests.support.sqlserver_test_connection import resolved_sqlserver_connection_string_for_tests

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def sql_client():
    return sql_server_client_or_skip(resolved_sqlserver_connection_string_for_tests())


def _require_transfer_table(sql_client) -> None:
    with sql_client.cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM sys.columns
            WHERE object_id = OBJECT_ID('remote_package_transfer_requests')
              AND name = 'expected_package_checksum_sha256'
            """
        )
        if cur.fetchone() is None:
            pytest.skip("remote transfer checksum columns missing; apply migration 0119")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def test_sql_save_transfer_round_trip_checksums_and_claim(sql_client) -> None:
    _require_transfer_table(sql_client)
    repo = SqlRaspberryScannerRepository(sql_client)
    now = _now()
    transfer_id = f"t-sql-{uuid.uuid4().hex[:12]}"
    row = RemotePackageTransferRequest(
        id=transfer_id,
        client_id="client-a",
        device_id="pi-sql-test",
        target_inventory_id="inv-provisional-sql",
        source_capture_session_id="sess-sql",
        source_export_id=f"exp-{uuid.uuid4().hex[:8]}",
        idempotency_key=f"idem-{uuid.uuid4().hex[:8]}",
        status="pending",
        expires_at=now + timedelta(hours=2),
        created_at=now,
        updated_at=now,
        source_inventory_id="inv-provisional-sql",
        expected_package_checksum_sha256="a" * 64,
        expected_csv_checksum_sha256="b" * 64,
        claim_owner_id=None,
        claim_fencing_token=0,
        claim_expires_at=None,
    )
    repo.save_transfer(row)
    loaded = repo.get_transfer_by_id(transfer_id)
    assert loaded is not None
    assert loaded.expected_package_checksum_sha256 == "a" * 64
    assert loaded.expected_csv_checksum_sha256 == "b" * 64

    claim_until = now + timedelta(minutes=5)
    claimed = repo.try_claim_transfer(
        transfer_id,
        claim_owner_id="device:pi:attempt-1",
        expected_status="pending",
        new_status="transferring",
        now=now,
        lease_duration=timedelta(minutes=5),
    )
    assert claimed is not None
    assert claimed.claim_owner_id == "device:pi:attempt-1"
    assert claimed.claim_fencing_token >= 1
    assert claimed.claim_expires_at is not None
    assert claimed.claim_expires_at >= claim_until - timedelta(seconds=2)

    updated = RemotePackageTransferRequest(
        id=transfer_id,
        client_id=row.client_id,
        device_id=row.device_id,
        target_inventory_id=row.target_inventory_id,
        source_capture_session_id=row.source_capture_session_id,
        source_export_id=row.source_export_id,
        idempotency_key=row.idempotency_key,
        status="preview_ready",
        expires_at=row.expires_at,
        created_at=row.created_at,
        updated_at=now,
        source_inventory_id=row.source_inventory_id,
        package_id="pkg-sql-1",
        server_export_id=row.source_export_id,
        expected_package_checksum_sha256=row.expected_package_checksum_sha256,
        expected_csv_checksum_sha256=row.expected_csv_checksum_sha256,
        claim_owner_id=None,
        claim_fencing_token=claimed.claim_fencing_token + 1,
        claim_expires_at=None,
    )
    persisted = repo.try_persist_transfer_with_claim(
        updated,
        claim_owner_id=claimed.claim_owner_id,
        fencing_token=claimed.claim_fencing_token,
    )
    assert persisted is not None
    assert persisted.status == "preview_ready"
    assert persisted.package_id == "pkg-sql-1"

    with sql_client.cursor() as cur:
        cur.execute(
            "DELETE FROM remote_package_transfer_requests WHERE id = ?",
            (transfer_id,),
        )
