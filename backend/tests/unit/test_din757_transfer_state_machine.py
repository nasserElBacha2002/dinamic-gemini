"""DIN-757 — transfer claim fencing, idempotency, and use-case integration."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.application.dto.access_principal import AccessPrincipal
from src.application.errors import InventoryNotFoundError
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    ConfirmRemotePackageTransferCommand,
    ConfirmRemotePackageTransferUseCase,
    CreateRemotePackageTransferCommand,
    CreateRemotePackageTransferUseCase,
    DevicePreviewRemoteTransferCommand,
    DevicePreviewRemoteTransferUseCase,
    DEFAULT_PREVIEW_CLAIM_LEASE,
)
from src.domain.client.entities import Client, ClientStatus
from src.domain.inventory.entities import Inventory, InventoryStatus
from src.domain.raspberry_scanner.entities import (
    RaspberryScannerDevice,
    RemotePackageTransferRequest,
)
from src.infrastructure.repositories.memory_client_repository import MemoryClientRepository
from src.infrastructure.repositories.memory_inventory_repository import MemoryInventoryRepository
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _principal() -> AccessPrincipal:
    return AccessPrincipal(
        actor_id="user-1",
        client_id="client-a",
        roles=frozenset({"client"}),
        is_platform=False,
    )


def _seed_client_inventory(
    clients: MemoryClientRepository, inventories: MemoryInventoryRepository
) -> None:
    now = _now()
    clients.save(
        Client(id="client-a", name="A", status=ClientStatus.ACTIVE, created_at=now, updated_at=now)
    )
    inventories.save(
        Inventory(
            id="inv-web",
            name="Web warehouse",
            status=InventoryStatus.DRAFT,
            created_at=now,
            updated_at=now,
            client_id="client-a",
        )
    )


def _device_with_catalog() -> RaspberryScannerDevice:
    now = _now()
    return RaspberryScannerDevice(
        device_id="pi-1",
        client_id="client-a",
        display_name="Pi",
        token_hash="hash",
        created_at=now,
        updated_at=now,
        metadata={
            "catalog": {
                "client_id": "client-a",
                "inventories": [
                    {"id": "prov-1", "name": "Local", "status": "local_provisional"},
                ],
                "packages": [
                    {
                        "capture_session_id": "sess-1",
                        "export_id": "exp-1",
                        "inventory_id": "prov-1",
                        "package_checksum_sha256": "aa",
                        "csv_checksum_sha256": "bb",
                    }
                ],
            }
        },
    )


def _pending_transfer(*, target: str = "inv-web") -> RemotePackageTransferRequest:
    now = _now()
    return RemotePackageTransferRequest(
        id="transfer-1",
        client_id="client-a",
        device_id="pi-1",
        target_inventory_id=target,
        source_capture_session_id="sess-1",
        source_export_id="exp-1",
        idempotency_key="idem-1",
        status="pending",
        expires_at=now + timedelta(hours=1),
        created_at=now,
        updated_at=now,
        source_inventory_id="prov-1",
        expected_package_checksum_sha256="aa",
        expected_csv_checksum_sha256="bb",
    )


def test_create_allows_provisional_target_from_device_catalog() -> None:
    repo = MemoryRaspberryScannerRepository()
    clients = MemoryClientRepository()
    inventories = MemoryInventoryRepository()
    _seed_client_inventory(clients, inventories)
    repo.save_device(_device_with_catalog())
    clock = MagicMock()
    clock.now.return_value = _now()
    uc = CreateRemotePackageTransferUseCase(
        repo=repo,
        inventory_repo=inventories,
        client_repo=clients,
        clock=clock,
    )
    result = uc.execute(
        CreateRemotePackageTransferCommand(
            client_id="client-a",
            device_id="pi-1",
            target_inventory_id="prov-1",
            source_capture_session_id="sess-1",
            source_export_id="exp-1",
            source_inventory_id="prov-1",
            idempotency_key="idem-prov",
            created_by=_principal(),
        )
    )
    assert result.duplicate is False
    assert result.transfer.target_inventory_id == "prov-1"


def test_create_rejects_unknown_target_not_in_catalog() -> None:
    repo = MemoryRaspberryScannerRepository()
    clients = MemoryClientRepository()
    inventories = MemoryInventoryRepository()
    _seed_client_inventory(clients, inventories)
    repo.save_device(_device_with_catalog())
    uc = CreateRemotePackageTransferUseCase(
        repo=repo,
        inventory_repo=inventories,
        client_repo=clients,
        clock=MagicMock(now=lambda: _now()),
    )
    with pytest.raises(InventoryNotFoundError):
        uc.execute(
            CreateRemotePackageTransferCommand(
                client_id="client-a",
                device_id="pi-1",
                target_inventory_id="missing-inv",
                source_capture_session_id="sess-1",
                source_export_id="exp-1",
                source_inventory_id="prov-1",
                idempotency_key="idem-x",
                created_by=_principal(),
            )
        )


def test_preview_requires_exclusive_claim() -> None:
    repo = MemoryRaspberryScannerRepository()
    row = _pending_transfer()
    repo.save_transfer(row)
    preview = MagicMock()
    preview.execute.side_effect = AssertionError("preview should not run")
    preview._package_repo = MagicMock()
    clock = MagicMock(now=lambda: _now())
    uc = DevicePreviewRemoteTransferUseCase(repo=repo, preview_use_case=preview, clock=clock)
    repo.try_claim_transfer(
        row.id,
        claim_owner_id="device:other-worker",
        expected_status="pending",
        new_status="transferring",
        now=_now(),
        lease_duration=DEFAULT_PREVIEW_CLAIM_LEASE,
    )
    with (
        patch(
            "src.application.use_cases.raspberry.manage_raspberry_scanner.validate_local_inventory_package_zip_identity"
        ),
        pytest.raises(ValueError, match="already claimed"),
    ):
        uc.execute(
            DevicePreviewRemoteTransferCommand(
                device_id="pi-1",
                transfer_id=row.id,
                zip_content=b"zip",
            )
        )


def test_lost_claim_write_rejected_on_preview_complete() -> None:
    repo = MemoryRaspberryScannerRepository()
    repo.save_transfer(_pending_transfer())
    package = SimpleNamespace(id="pkg-1", export_id="exp-1")
    preview = MagicMock()
    preview.execute.return_value = package
    preview._package_repo = MagicMock()
    clock = MagicMock(now=lambda: _now())
    uc = DevicePreviewRemoteTransferUseCase(repo=repo, preview_use_case=preview, clock=clock)

    original_persist = repo.try_persist_transfer_with_claim

    def bump_fence(transfer, *, claim_owner_id: str, fencing_token: int):
        stored = repo.get_transfer_by_id(transfer.id)
        assert stored is not None
        repo.save_transfer(replace(stored, claim_fencing_token=stored.claim_fencing_token + 1))
        return original_persist(transfer, claim_owner_id=claim_owner_id, fencing_token=fencing_token)

    repo.try_persist_transfer_with_claim = bump_fence  # type: ignore[method-assign]
    with (
        patch(
            "src.application.use_cases.raspberry.manage_raspberry_scanner.validate_local_inventory_package_zip_identity"
        ),
        pytest.raises(ValueError, match="claim lost"),
    ):
        uc.execute(
            DevicePreviewRemoteTransferCommand(
                device_id="pi-1",
                transfer_id="transfer-1",
                zip_content=b"zip",
            )
        )


def test_renew_transfer_claim_extends_lease() -> None:
    repo = MemoryRaspberryScannerRepository()
    repo.save_transfer(_pending_transfer())
    now = _now()
    owner = "device:pi-1"
    claimed = repo.try_claim_transfer(
        "transfer-1",
        claim_owner_id=owner,
        expected_status="pending",
        new_status="transferring",
        now=now,
        lease_duration=timedelta(minutes=1),
    )
    assert claimed is not None
    renewed = repo.renew_transfer_claim(
        "transfer-1",
        claim_owner_id=owner,
        fencing_token=claimed.claim_fencing_token,
        now=now + timedelta(seconds=30),
        lease_duration=timedelta(minutes=5),
    )
    assert renewed is not None
    assert renewed.claim_expires_at is not None
    assert renewed.claim_expires_at > claimed.claim_expires_at


def test_abandoned_claim_recovers_to_pending() -> None:
    repo = MemoryRaspberryScannerRepository()
    repo.save_transfer(_pending_transfer())
    now = _now()
    owner = "device:pi-1"
    claimed = repo.try_claim_transfer(
        "transfer-1",
        claim_owner_id=owner,
        expected_status="pending",
        new_status="transferring",
        now=now - timedelta(minutes=20),
        lease_duration=timedelta(minutes=1),
    )
    assert claimed is not None
    stale = _now()
    repo._transfers["transfer-1"] = replace(
        claimed, updated_at=stale - timedelta(minutes=15)
    )
    count = repo.recover_stale_transfers_for_device("pi-1", now=stale, stale_after=timedelta(minutes=10))
    assert count == 1
    final = repo.get_transfer_by_id("transfer-1")
    assert final is not None
    assert final.status == "pending"
    assert final.claim_owner_id is None


def test_double_confirm_is_idempotent() -> None:
    repo = MemoryRaspberryScannerRepository()
    now = _now()
    repo.save_transfer(
        replace(
            _pending_transfer(),
            status="preview_ready",
            server_export_id="srv-exp",
            package_id="pkg-1",
        )
    )
    confirm = MagicMock()
    confirm.execute.return_value = {"ok": True}
    uc = ConfirmRemotePackageTransferUseCase(
        repo=repo, confirm_use_case=confirm, clock=MagicMock(now=lambda: _now())
    )
    cmd = ConfirmRemotePackageTransferCommand(
        client_id="client-a",
        transfer_id="transfer-1",
        conflict_policy="SKIP",
        client_supplier_id=None,
    )
    first = uc.execute(cmd)
    second = uc.execute(cmd)
    assert first[0].status == "confirmed"
    assert second[0].status == "confirmed"
    assert confirm.execute.call_count == 2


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
            claim_owner_id="worker-a",
            expected_status="pending",
            new_status="transferring",
            now=now,
            lease_duration=timedelta(minutes=5),
        )
        results.append(claimed is not None)

    threads = [threading.Thread(target=claim_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert results.count(True) == 1
    assert results.count(False) == 1