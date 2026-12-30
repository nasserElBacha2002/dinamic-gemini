"""DIN-757 corrections — default-deny catalog and ZIP identity before persist."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.application.dto.access_principal import AccessPrincipal
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    CreateRemotePackageTransferCommand,
    CreateRemotePackageTransferUseCase,
    DevicePreviewRemoteTransferCommand,
    DevicePreviewRemoteTransferUseCase,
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
from tests.unit.test_local_inventory_package import _build_zip


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _principal() -> AccessPrincipal:
    return AccessPrincipal(
        actor_id="user-1",
        client_id="client-a",
        roles=frozenset({"client"}),
        is_platform=False,
    )


def test_create_transfer_rejects_package_missing_from_device_catalog() -> None:
    now = _now()
    repo = MemoryRaspberryScannerRepository()
    client_repo = MemoryClientRepository()
    inventory_repo = MemoryInventoryRepository()
    client_repo.save(
        Client(
            id="client-a",
            name="Client A",
            status=ClientStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
    )
    inventory_repo.save(
        Inventory(
            id="inv-target",
            client_id="client-a",
            name="Target",
            status=InventoryStatus.DRAFT,
            created_at=now,
            updated_at=now,
        )
    )
    device = RaspberryScannerDevice(
        device_id="pi-1",
        client_id="client-a",
        display_name="Pi",
        token_hash="hash",
        created_at=now,
        updated_at=now,
        metadata={
            "catalog": {
                "client_id": "client-a",
                "inventories": [{"id": "inv-src", "client_id": "client-a"}],
                "packages": [
                    {
                        "export_id": "exp-listed",
                        "capture_session_id": "sess-1",
                        "inventory_id": "inv-src",
                    }
                ],
            }
        },
    )
    repo.save_device(device)
    use_case = CreateRemotePackageTransferUseCase(
        repo=repo,
        inventory_repo=inventory_repo,
        client_repo=client_repo,
        clock=SimpleNamespace(now=lambda: now),
    )
    with pytest.raises(ValueError, match="not authorized"):
        use_case.execute(
            CreateRemotePackageTransferCommand(
                client_id="client-a",
                device_id="pi-1",
                target_inventory_id="inv-target",
                source_capture_session_id="sess-1",
                source_export_id="exp-other",
                source_inventory_id="inv-src",
                idempotency_key="idem-1",
                created_by=_principal(),
            )
        )
    assert repo.list_pending_transfers_for_device("pi-1", now=now) == []


def test_preview_rejects_invalid_zip_without_claim_or_preview_side_effects() -> None:
    now = _now()
    repo = MemoryRaspberryScannerRepository()
    transfer = RemotePackageTransferRequest(
        id="transfer-1",
        client_id="client-a",
        device_id="pi-1",
        target_inventory_id="inv-target",
        source_capture_session_id="session-1",
        source_export_id="export-pkg-1",
        idempotency_key="idem-1",
        status="pending",
        expires_at=now + timedelta(hours=1),
        created_at=now,
        updated_at=now,
        source_inventory_id="inventory-1",
        expected_package_checksum_sha256="abc",
    )
    repo.save_transfer(transfer)
    preview = MagicMock()
    use_case = DevicePreviewRemoteTransferUseCase(
        repo=repo,
        preview_use_case=preview,
        clock=SimpleNamespace(now=lambda: now),
    )
    with pytest.raises(ValueError):
        use_case.execute(
            DevicePreviewRemoteTransferCommand(
                device_id="pi-1",
                transfer_id="transfer-1",
                zip_content=b"not-a-zip",
            )
        )
    preview.execute.assert_not_called()
    after = repo.get_transfer_by_id("transfer-1")
    assert after is not None
    assert after.status == "pending"
    assert after.package_id is None


def test_preview_validates_checksum_before_claim() -> None:
    now = _now()
    repo = MemoryRaspberryScannerRepository()
    transfer = RemotePackageTransferRequest(
        id="transfer-2",
        client_id="client-a",
        device_id="pi-1",
        target_inventory_id="inventory-1",
        source_capture_session_id="session-1",
        source_export_id="export-pkg-1",
        idempotency_key="idem-2",
        status="pending",
        expires_at=now + timedelta(hours=1),
        created_at=now,
        updated_at=now,
        source_inventory_id="inventory-1",
        expected_package_checksum_sha256="wrong-fingerprint",
    )
    repo.save_transfer(transfer)
    preview = MagicMock()
    use_case = DevicePreviewRemoteTransferUseCase(
        repo=repo,
        preview_use_case=preview,
        clock=SimpleNamespace(now=lambda: now),
    )
    zip_bytes = _build_zip()
    with pytest.raises(ValueError, match="fingerprint|checksum|mismatch|client"):
        use_case.execute(
            DevicePreviewRemoteTransferCommand(
                device_id="pi-1",
                transfer_id="transfer-2",
                zip_content=zip_bytes,
            )
        )
    preview.execute.assert_not_called()
    after = repo.get_transfer_by_id("transfer-2")
    assert after is not None


def test_validate_rejects_manifest_client_not_authorized_for_transfer() -> None:
    from src.application.services.local_inventory_package_parser import (
        LocalInventoryPackageTransferExpectations,
        validate_local_inventory_package_zip_identity,
    )

    zip_bytes = _build_zip(export_id="export-client-test")
    expectations = LocalInventoryPackageTransferExpectations(
        export_id="export-client-test",
        inventory_id="inventory-1",
        target_inventory_id="inventory-1",
        client_id="client-authorized",
        package_checksum_sha256="abc",
    )
    from src.application.services.local_inventory_package_parser import LocalInventoryPackageError

    with pytest.raises(LocalInventoryPackageError, match="client"):
        validate_local_inventory_package_zip_identity(zip_bytes, expectations=expectations)
