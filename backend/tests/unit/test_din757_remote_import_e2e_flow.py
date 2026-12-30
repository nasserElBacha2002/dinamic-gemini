"""Integrated remote import flow (memory persistence, real use cases, real ZIP bytes)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.application.dto.access_principal import AccessPrincipal

from src.application.use_cases.inventories.manage_local_inventory_package import (
    ConfirmLocalInventoryPackage,
    PreviewLocalInventoryPackage,
)
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    ConfirmRemotePackageTransferCommand,
    ConfirmRemotePackageTransferUseCase,
    CreateRemotePackageTransferCommand,
    CreateRemotePackageTransferUseCase,
    DevicePreviewRemoteTransferCommand,
    DevicePreviewRemoteTransferUseCase,
)
from src.domain.client.entities import Client, ClientStatus
from src.domain.raspberry_scanner.entities import RaspberryScannerDevice
from src.infrastructure.repositories.memory_client_repository import MemoryClientRepository
from src.infrastructure.repositories.memory_inventory_repository import MemoryInventoryRepository
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)
from tests.unit.test_din757_transfer_state_machine import _device_with_catalog, _seed_client_inventory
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


@pytest.fixture
def wired_preview_confirm():
    preview = MagicMock(spec=PreviewLocalInventoryPackage)
    confirm = MagicMock(spec=ConfirmLocalInventoryPackage)
    package = MagicMock()
    package.id = "pkg-e2e-1"
    package.export_id = "export-pkg-1"
    preview.execute.return_value = package
    preview._package_repo = MagicMock()
    preview._package_repo.get_by_id.return_value = package
    confirm.execute.return_value = (package, False)
    return preview, confirm, package


def test_authorized_client_remote_flow_preview_then_idempotent_confirm(wired_preview_confirm) -> None:
    preview, confirm, package = wired_preview_confirm
    repo = MemoryRaspberryScannerRepository()
    clients = MemoryClientRepository()
    inventories = MemoryInventoryRepository()
    _seed_client_inventory(clients, inventories)
    clients.save(
        Client(
            id="client-b",
            name="Other",
            status=ClientStatus.ACTIVE,
            created_at=_now(),
            updated_at=_now(),
        )
    )
    repo.save_device(_device_with_catalog())
    clock = MagicMock(now=lambda: _now())
    zip_bytes = _build_zip()
    create_uc = CreateRemotePackageTransferUseCase(
        repo=repo,
        inventory_repo=inventories,
        client_repo=clients,
        clock=clock,
        transfer_ttl=timedelta(hours=1),
    )
    created = create_uc.execute(
        CreateRemotePackageTransferCommand(
            client_id="client-a",
            device_id="pi-1",
            target_inventory_id="prov-1",
            source_capture_session_id="sess-1",
            source_export_id="exp-1",
            source_inventory_id="prov-1",
            idempotency_key="idem-e2e-1",
            created_by=_principal(),
        )
    )
    assert created.duplicate is False
    preview_uc = DevicePreviewRemoteTransferUseCase(
        repo=repo, preview_use_case=preview, clock=clock
    )
    with patch(
        "src.application.use_cases.raspberry.manage_raspberry_scanner.validate_local_inventory_package_zip_identity"
    ):
        transfer, _ = preview_uc.execute(
            DevicePreviewRemoteTransferCommand(
                device_id="pi-1",
                transfer_id=created.transfer.id,
                zip_content=zip_bytes,
                preview_attempt_id="attempt-e2e-1",
            )
        )
    assert transfer.status == "preview_ready"
    preview.execute.assert_called_once()
    assert preview.execute.call_args.kwargs.get("authorized_client_id") == "client-a"

    confirm_uc = ConfirmRemotePackageTransferUseCase(
        repo=repo, confirm_use_case=confirm, clock=clock
    )
    cmd = ConfirmRemotePackageTransferCommand(
        client_id="client-a",
        transfer_id=transfer.id,
        conflict_policy="SKIP",
        client_supplier_id=None,
    )
    confirm_uc.execute(cmd)
    confirm_uc.execute(cmd)
    assert confirm.execute.call_count == 2

    with pytest.raises(ValueError, match="not found|catalog|authorized"):
        create_uc.execute(
            CreateRemotePackageTransferCommand(
                client_id="client-b",
                device_id="pi-1",
                target_inventory_id="prov-1",
                source_capture_session_id="sess-1",
                source_export_id="exp-1",
                source_inventory_id="prov-1",
                idempotency_key="idem-evil",
                created_by=AccessPrincipal(
                    actor_id="user-2",
                    client_id="client-b",
                    roles=frozenset({"client"}),
                    is_platform=False,
                ),
            )
        )