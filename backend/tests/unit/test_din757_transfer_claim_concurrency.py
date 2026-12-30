"""DIN-757 — exclusive transfer claim under concurrent preview attempts."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from src.domain.raspberry_scanner.entities import RemotePackageTransferRequest
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _pending_transfer() -> RemotePackageTransferRequest:
    now = _now()
    return RemotePackageTransferRequest(
        id="transfer-1",
        client_id="client-a",
        device_id="pi-1",
        target_inventory_id="inv-target",
        source_capture_session_id="sess-1",
        source_export_id="exp-1",
        idempotency_key="idem-1",
        status="pending",
        expires_at=now + timedelta(hours=1),
        created_at=now,
        updated_at=now,
    )


def test_only_one_concurrent_claim_succeeds() -> None:
    repo = MemoryRaspberryScannerRepository()
    repo.save_transfer(_pending_transfer())
    now = _now()
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def claim_once() -> None:
        barrier.wait(timeout=5)
        claimed = repo.try_claim_transfer(
            "transfer-1",
            claim_owner_id="pi-1",
            expected_status="pending",
            new_status="transferring",
            now=now,
            lease_duration=timedelta(minutes=10),
        )
        results.append(claimed is not None)

    threads = [threading.Thread(target=claim_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert results.count(True) == 1
    assert results.count(False) == 1
    final = repo.get_transfer_by_id("transfer-1")
    assert final is not None
    assert final.status == "transferring"
