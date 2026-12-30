"""DIN-757 — device registry, heartbeat, and remote package transfers."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, BinaryIO

from src.application.dto.access_principal import AccessPrincipal
from src.application.errors import ClientNotFoundError, InventoryNotFoundError
from src.application.ports.clock import Clock
from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.application.ports.repositories import ClientRepository, InventoryRepository
from src.application.services.raspberry_device_token_crypto import (
    hash_raspberry_device_token,
    mint_raspberry_device_token,
)
from src.application.use_cases.inventories.manage_local_inventory_package import (
    ConfirmLocalInventoryPackage,
    GetLocalInventoryPackage,
    PreviewLocalInventoryPackage,
)
from src.domain.raspberry_scanner.entities import (
    RaspberryScannerDevice,
    RemotePackageTransferRequest,
)

DEFAULT_TRANSFER_TTL = timedelta(hours=24)
DEFAULT_TRANSFERING_STALE_AFTER = timedelta(minutes=10)


@dataclass(frozen=True)
class RegisterRaspberryDeviceCommand:
    client_id: str
    device_id: str
    display_name: str


@dataclass(frozen=True)
class RegisterRaspberryDeviceResult:
    device: RaspberryScannerDevice
    device_token: str


class RegisterRaspberryDeviceUseCase:
    def __init__(
        self,
        *,
        repo: RaspberryScannerRepository,
        client_repo: ClientRepository,
        clock: Clock,
    ) -> None:
        self._repo = repo
        self._client_repo = client_repo
        self._clock = clock

    def execute(self, command: RegisterRaspberryDeviceCommand) -> RegisterRaspberryDeviceResult:
        client_id = command.client_id.strip()
        device_id = command.device_id.strip()
        display_name = command.display_name.strip() or device_id
        if not client_id or not device_id:
            raise ValueError("client_id and device_id are required")
        if self._client_repo.get_by_id(client_id) is None:
            raise ClientNotFoundError(client_id)
        if self._repo.get_device_by_id(device_id) is not None:
            raise ValueError("device_id already registered")
        now = self._clock.now()
        raw_token = mint_raspberry_device_token()
        device = RaspberryScannerDevice(
            device_id=device_id,
            client_id=client_id,
            display_name=display_name,
            token_hash=hash_raspberry_device_token(raw_token),
            created_at=now,
            updated_at=now,
        )
        self._repo.save_device(device)
        return RegisterRaspberryDeviceResult(device=device, device_token=raw_token)


@dataclass(frozen=True)
class RevokeRaspberryDeviceCommand:
    client_id: str
    device_id: str


class RevokeRaspberryDeviceUseCase:
    def __init__(self, *, repo: RaspberryScannerRepository, clock: Clock) -> None:
        self._repo = repo
        self._clock = clock

    def execute(self, command: RevokeRaspberryDeviceCommand) -> RaspberryScannerDevice:
        client_id = command.client_id.strip()
        device = self._repo.get_device_by_id(command.device_id.strip())
        if device is None or device.client_id != client_id:
            raise ValueError("device not found")
        now = self._clock.now()
        revoked = RaspberryScannerDevice(
            device_id=device.device_id,
            client_id=device.client_id,
            display_name=device.display_name,
            token_hash=device.token_hash,
            created_at=device.created_at,
            updated_at=now,
            revoked_at=now,
            last_heartbeat_at=device.last_heartbeat_at,
            software_version=device.software_version,
            metadata=device.metadata,
        )
        self._repo.save_device(revoked)
        return revoked


@dataclass(frozen=True)
class RaspberryHeartbeatCommand:
    device_id: str
    software_version: str | None
    catalog: dict[str, Any] | None


class RaspberryHeartbeatUseCase:
    def __init__(self, *, repo: RaspberryScannerRepository, clock: Clock) -> None:
        self._repo = repo
        self._clock = clock

    def execute(self, command: RaspberryHeartbeatCommand) -> RaspberryScannerDevice:
        device_id = command.device_id.strip()
        device = self._repo.get_device_by_id(device_id)
        if device is None or device.is_revoked:
            raise ValueError("device not registered or revoked")
        now = self._clock.now()
        metadata = dict(device.metadata or {})
        if command.catalog is not None:
            catalog_client = str(command.catalog.get("client_id") or "").strip()
            if catalog_client and catalog_client != device.client_id:
                raise ValueError("catalog client_id mismatch")
            metadata["catalog"] = command.catalog
        software = (command.software_version or "").strip() or device.software_version
        updated = self._repo.try_update_device_heartbeat(
            device_id,
            last_heartbeat_at=now,
            software_version=software,
            metadata=metadata,
            updated_at=now,
        )
        if updated is None:
            raise ValueError("device not registered or revoked")
        return updated


@dataclass(frozen=True)
class CreateRemotePackageTransferCommand:
    client_id: str
    device_id: str
    target_inventory_id: str
    source_capture_session_id: str
    source_export_id: str
    source_inventory_id: str | None
    idempotency_key: str
    created_by: AccessPrincipal


@dataclass(frozen=True)
class CreateRemotePackageTransferResult:
    transfer: RemotePackageTransferRequest
    duplicate: bool


class CreateRemotePackageTransferUseCase:
    def __init__(
        self,
        *,
        repo: RaspberryScannerRepository,
        inventory_repo: InventoryRepository,
        client_repo: ClientRepository,
        clock: Clock,
        transfer_ttl: timedelta = DEFAULT_TRANSFER_TTL,
    ) -> None:
        self._repo = repo
        self._inventory_repo = inventory_repo
        self._client_repo = client_repo
        self._clock = clock
        self._transfer_ttl = transfer_ttl

    def execute(
        self, command: CreateRemotePackageTransferCommand
    ) -> CreateRemotePackageTransferResult:
        client_id = command.client_id.strip()
        device_id = command.device_id.strip()
        if self._client_repo.get_by_id(client_id) is None:
            raise ClientNotFoundError(client_id)
        device = self._repo.get_device_by_id(device_id)
        if device is None or device.client_id != client_id or device.is_revoked:
            raise ValueError("device not found for client")
        inventory = self._inventory_repo.get_by_id(command.target_inventory_id.strip())
        if inventory is None:
            raise InventoryNotFoundError(command.target_inventory_id)
        inv_client = (inventory.client_id or "").strip()
        if inv_client != client_id:
            raise ValueError("target inventory client mismatch")
        idem = command.idempotency_key.strip()
        if not idem:
            raise ValueError("idempotency_key required")
        existing = self._repo.get_transfer_by_idempotency(client_id=client_id, idempotency_key=idem)
        if existing is not None:
            if (
                existing.device_id != device_id
                or existing.target_inventory_id != inventory.id
                or existing.source_capture_session_id != command.source_capture_session_id.strip()
                or existing.source_export_id != command.source_export_id.strip()
            ):
                raise ValueError("idempotency key reused with different transfer parameters")
            return CreateRemotePackageTransferResult(transfer=existing, duplicate=True)
        now = self._clock.now()
        self._repo.expire_stale_transfers(now=now)
        transfer = RemotePackageTransferRequest(
            id=str(uuid.uuid4()),
            client_id=client_id,
            device_id=device_id,
            target_inventory_id=inventory.id,
            source_capture_session_id=command.source_capture_session_id.strip(),
            source_export_id=command.source_export_id.strip(),
            idempotency_key=idem,
            status="pending",
            expires_at=now + self._transfer_ttl,
            created_at=now,
            updated_at=now,
            source_inventory_id=(
                command.source_inventory_id.strip() if command.source_inventory_id else None
            ),
            created_by_user_id=command.created_by.actor_id,
        )
        self._repo.save_transfer(transfer)
        return CreateRemotePackageTransferResult(transfer=transfer, duplicate=False)


@dataclass(frozen=True)
class DevicePreviewRemoteTransferCommand:
    device_id: str
    transfer_id: str
    zip_content: bytes | BinaryIO


class DevicePreviewRemoteTransferUseCase:
    def __init__(
        self,
        *,
        repo: RaspberryScannerRepository,
        preview_use_case: PreviewLocalInventoryPackage,
        clock: Clock,
    ) -> None:
        self._repo = repo
        self._preview = preview_use_case
        self._clock = clock

    def execute(self, command: DevicePreviewRemoteTransferCommand):
        now = self._clock.now()
        transfer = self._repo.get_transfer_by_id(command.transfer_id.strip())
        if transfer is None or transfer.device_id != command.device_id.strip():
            raise ValueError("transfer not found")
        if transfer.status not in {"pending", "transferring", "received"}:
            raise ValueError("transfer not open for upload")
        if transfer.expires_at <= now:
            raise ValueError("transfer expired")
        claimed = self._repo.try_claim_transfer(
            transfer.id,
            expected_status="pending",
            new_status="transferring",
            now=now,
        )
        if claimed is None and transfer.status != "transferring":
            raise ValueError("transfer already claimed")
        working = claimed or transfer
        received = RemotePackageTransferRequest(
            id=working.id,
            client_id=working.client_id,
            device_id=working.device_id,
            target_inventory_id=working.target_inventory_id,
            source_capture_session_id=working.source_capture_session_id,
            source_export_id=working.source_export_id,
            idempotency_key=working.idempotency_key,
            status="received",
            expires_at=working.expires_at,
            created_at=working.created_at,
            updated_at=now,
            source_inventory_id=working.source_inventory_id,
            package_id=working.package_id,
            server_export_id=working.server_export_id,
            created_by_user_id=working.created_by_user_id,
        )
        self._repo.save_transfer(received)
        try:
            package = self._preview.execute(
                inventory_id=received.target_inventory_id,
                content=command.zip_content,
                authorized_client_id=received.client_id,
            )
        except Exception as exc:
            self._repo.save_transfer(
                RemotePackageTransferRequest(
                    id=received.id,
                    client_id=received.client_id,
                    device_id=received.device_id,
                    target_inventory_id=received.target_inventory_id,
                    source_capture_session_id=received.source_capture_session_id,
                    source_export_id=received.source_export_id,
                    idempotency_key=received.idempotency_key,
                    status="pending",
                    expires_at=received.expires_at,
                    created_at=received.created_at,
                    updated_at=now,
                    source_inventory_id=received.source_inventory_id,
                    package_id=received.package_id,
                    server_export_id=received.server_export_id,
                    error_code="PREVIEW_FAILED",
                    error_message=str(exc)[:500],
                    created_by_user_id=received.created_by_user_id,
                )
            )
            raise
        if package.export_id != received.source_export_id:
            self._fail_transfer(
                received,
                now=now,
                error_code="PACKAGE_EXPORT_MISMATCH",
                error_message="uploaded package export_id does not match transfer request",
            )
            raise ValueError("package export_id mismatch")
        if (received.source_capture_session_id or "").strip() and (
            package.capture_session_id or ""
        ).strip() != received.source_capture_session_id.strip():
            self._fail_transfer(
                received,
                now=now,
                error_code="PACKAGE_SESSION_MISMATCH",
                error_message="uploaded package capture_session_id does not match transfer request",
            )
            raise ValueError("package capture_session_id mismatch")
        updated = RemotePackageTransferRequest(
            id=received.id,
            client_id=received.client_id,
            device_id=received.device_id,
            target_inventory_id=received.target_inventory_id,
            source_capture_session_id=received.source_capture_session_id,
            source_export_id=received.source_export_id,
            idempotency_key=received.idempotency_key,
            status="preview_ready",
            expires_at=received.expires_at,
            created_at=received.created_at,
            updated_at=now,
            source_inventory_id=received.source_inventory_id,
            package_id=package.id,
            server_export_id=package.export_id,
            created_by_user_id=received.created_by_user_id,
        )
        self._repo.save_transfer(updated)
        return updated, package

    def _fail_transfer(
        self,
        transfer: RemotePackageTransferRequest,
        *,
        now,
        error_code: str,
        error_message: str,
    ) -> None:
        self._repo.save_transfer(
            RemotePackageTransferRequest(
                id=transfer.id,
                client_id=transfer.client_id,
                device_id=transfer.device_id,
                target_inventory_id=transfer.target_inventory_id,
                source_capture_session_id=transfer.source_capture_session_id,
                source_export_id=transfer.source_export_id,
                idempotency_key=transfer.idempotency_key,
                status="failed",
                expires_at=transfer.expires_at,
                created_at=transfer.created_at,
                updated_at=now,
                source_inventory_id=transfer.source_inventory_id,
                package_id=transfer.package_id,
                server_export_id=transfer.server_export_id,
                error_code=error_code,
                error_message=error_message[:500],
                created_by_user_id=transfer.created_by_user_id,
            )
        )


@dataclass(frozen=True)
class ConfirmRemotePackageTransferCommand:
    client_id: str
    transfer_id: str
    conflict_policy: str
    client_supplier_id: str | None


class ConfirmRemotePackageTransferUseCase:
    def __init__(
        self,
        *,
        repo: RaspberryScannerRepository,
        confirm_use_case: ConfirmLocalInventoryPackage,
        clock: Clock,
    ) -> None:
        self._repo = repo
        self._confirm = confirm_use_case
        self._clock = clock

    def execute(self, command: ConfirmRemotePackageTransferCommand):
        transfer = self._repo.get_transfer_by_id(command.transfer_id.strip())
        if transfer is None or transfer.client_id != command.client_id.strip():
            raise ValueError("transfer not found")
        if transfer.status != "preview_ready":
            raise ValueError("transfer not ready for confirm")
        if not transfer.server_export_id:
            raise ValueError("missing server export id")
        result = self._confirm.execute(
            inventory_id=transfer.target_inventory_id,
            export_id=transfer.server_export_id,
            conflict_policy=command.conflict_policy,
            client_supplier_id=command.client_supplier_id,
        )
        now = self._clock.now()
        updated = RemotePackageTransferRequest(
            id=transfer.id,
            client_id=transfer.client_id,
            device_id=transfer.device_id,
            target_inventory_id=transfer.target_inventory_id,
            source_capture_session_id=transfer.source_capture_session_id,
            source_export_id=transfer.source_export_id,
            idempotency_key=transfer.idempotency_key,
            status="confirmed",
            expires_at=transfer.expires_at,
            created_at=transfer.created_at,
            updated_at=now,
            source_inventory_id=transfer.source_inventory_id,
            package_id=transfer.package_id,
            server_export_id=transfer.server_export_id,
            created_by_user_id=transfer.created_by_user_id,
        )
        self._repo.save_transfer(updated)
        return updated, result


@dataclass(frozen=True)
class GetClientRemotePackageTransferPackagePreviewCommand:
    client_id: str
    transfer_id: str


class GetClientRemotePackageTransferPackagePreviewUseCase:
    def __init__(
        self,
        *,
        repo: RaspberryScannerRepository,
        get_package: GetLocalInventoryPackage,
    ) -> None:
        self._repo = repo
        self._get_package = get_package

    def execute(self, command: GetClientRemotePackageTransferPackagePreviewCommand):
        transfer = self._repo.get_transfer_by_id(command.transfer_id.strip())
        if transfer is None or transfer.client_id != command.client_id.strip():
            raise ValueError("transfer not found")
        if transfer.status not in {"preview_ready", "confirmed"}:
            raise ValueError("transfer has no preview package available")
        if not transfer.package_id:
            raise ValueError("preview package missing")
        return self._get_package.execute(
            inventory_id=transfer.target_inventory_id,
            package_id=transfer.package_id,
        )


class ListClientRaspberryDevicesUseCase:
    def __init__(self, *, repo: RaspberryScannerRepository, client_repo: ClientRepository) -> None:
        self._repo = repo
        self._client_repo = client_repo

    def execute(self, client_id: str) -> list[RaspberryScannerDevice]:
        cid = client_id.strip()
        if self._client_repo.get_by_id(cid) is None:
            raise ClientNotFoundError(cid)
        return self._repo.list_devices_for_client(cid)


class ListPendingRemoteTransfersUseCase:
    def __init__(self, *, repo: RaspberryScannerRepository, clock: Clock) -> None:
        self._repo = repo
        self._clock = clock

    def execute(self, device_id: str) -> list[RemotePackageTransferRequest]:
        now = self._clock.now()
        self._repo.expire_stale_transfers(now=now)
        self._repo.recover_stale_transfers_for_device(
            device_id.strip(),
            now=now,
            stale_after=DEFAULT_TRANSFERING_STALE_AFTER,
        )
        return self._repo.list_pending_transfers_for_device(device_id.strip(), now=now)
