"""DIN-757 — device registry, heartbeat, and remote package transfers."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, BinaryIO

from src.application.dto.access_principal import AccessPrincipal
from src.application.errors import ClientNotFoundError, InventoryNotFoundError
from src.application.ports.clock import Clock
from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.application.ports.repositories import ClientRepository, InventoryRepository
from src.application.services.local_inventory_package_parser import (
    LocalInventoryPackageError,
    LocalInventoryPackageTransferExpectations,
    rewind_zip_content,
    validate_local_inventory_package_zip_identity,
)
from src.application.services.raspberry_device_catalog import (
    catalog_checksum_fields,
    find_device_catalog_package,
    provisional_inventory_in_device_catalog,
    sanitize_device_catalog_for_client,
)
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
DEFAULT_TRANSFER_CLAIM_LEASE = timedelta(minutes=5)
DEFAULT_PREVIEW_CLAIM_LEASE = timedelta(minutes=15)


def _preview_claim_owner(device_id: str, attempt_id: str) -> str:
    """Unique owner per preview attempt (SQL column max 64 chars)."""
    raw = f"device:{device_id.strip()}:{attempt_id.strip()}"
    return raw[:64]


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
            metadata["catalog"] = sanitize_device_catalog_for_client(
                command.catalog,
                client_id=device.client_id,
            )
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

    def _resolve_target_inventory_id(
        self,
        *,
        client_id: str,
        device: RaspberryScannerDevice,
        target_inventory_id: str,
        source_inventory_id: str | None,
    ) -> str:
        target_id = target_inventory_id.strip()
        inventory = self._inventory_repo.get_by_id(target_id)
        if inventory is not None:
            inv_client = (inventory.client_id or "").strip()
            if inv_client != client_id:
                raise ValueError("target inventory client mismatch")
            return inventory.id
        source_id = (source_inventory_id or "").strip()
        if not source_id or source_id != target_id:
            raise InventoryNotFoundError(target_id)
        if not provisional_inventory_in_device_catalog(device, target_id):
            raise InventoryNotFoundError(target_id)
        return target_id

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
        target_id = command.target_inventory_id.strip()
        inventory = self._inventory_repo.get_by_id(target_id)
        if inventory is not None:
            inv_client = (inventory.client_id or "").strip()
            if inv_client != client_id:
                raise ValueError("target inventory client mismatch")
            resolved_target_id = inventory.id
        else:
            source_inv = (command.source_inventory_id or "").strip()
            if not source_inv or source_inv != target_id:
                raise InventoryNotFoundError(command.target_inventory_id)
            if not provisional_inventory_in_device_catalog(device, target_id):
                raise InventoryNotFoundError(command.target_inventory_id)
            resolved_target_id = target_id
        idem = command.idempotency_key.strip()
        if not idem:
            raise ValueError("idempotency_key required")
        existing = self._repo.get_transfer_by_idempotency(client_id=client_id, idempotency_key=idem)
        if existing is not None:
            if (
                existing.device_id != device_id
                or existing.target_inventory_id != resolved_target_id
                or existing.source_capture_session_id != command.source_capture_session_id.strip()
                or existing.source_export_id != command.source_export_id.strip()
            ):
                raise ValueError("idempotency key reused with different transfer parameters")
            if existing.status == "failed":
                now = self._clock.now()
                retried = replace(
                    existing,
                    status="pending",
                    updated_at=now,
                    expires_at=now + self._transfer_ttl,
                    error_code=None,
                    error_message=None,
                    claim_owner_id=None,
                    claim_expires_at=None,
                    claim_fencing_token=existing.claim_fencing_token + 1,
                )
                self._repo.save_transfer(retried)
                return CreateRemotePackageTransferResult(transfer=retried, duplicate=True)
            return CreateRemotePackageTransferResult(transfer=existing, duplicate=True)
        meta = device.metadata or {}
        raw_catalog = meta.get("catalog")
        catalog = raw_catalog if isinstance(raw_catalog, dict) else None
        catalog_pkg = find_device_catalog_package(
            catalog,
            client_id=client_id,
            source_export_id=command.source_export_id.strip(),
            source_capture_session_id=command.source_capture_session_id.strip(),
            source_inventory_id=command.source_inventory_id,
        )
        if catalog_pkg is None:
            raise ValueError("package not authorized in device catalog")
        expected_pkg_checksum, expected_csv_checksum = catalog_checksum_fields(catalog_pkg)
        now = self._clock.now()
        self._repo.expire_stale_transfers(now=now)
        transfer = RemotePackageTransferRequest(
            id=str(uuid.uuid4()),
            client_id=client_id,
            device_id=device_id,
            target_inventory_id=resolved_target_id,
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
            expected_package_checksum_sha256=expected_pkg_checksum,
            expected_csv_checksum_sha256=expected_csv_checksum,
            created_by_user_id=command.created_by.actor_id,
        )
        self._repo.save_transfer(transfer)
        return CreateRemotePackageTransferResult(transfer=transfer, duplicate=False)


@dataclass(frozen=True)
class DevicePreviewRemoteTransferCommand:
    device_id: str
    transfer_id: str
    zip_content: bytes | BinaryIO
    preview_attempt_id: str | None = None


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
        self._repo.expire_stale_transfers(now=now)
        transfer = self._repo.get_transfer_by_id(command.transfer_id.strip())
        if transfer is None or transfer.device_id != command.device_id.strip():
            raise ValueError("transfer not found")
        if transfer.status == "preview_ready" and transfer.package_id and transfer.server_export_id:
            package = self._preview._package_repo.get_by_id(transfer.package_id)
            if package is not None:
                return transfer, package
        if transfer.status not in {"pending", "transferring"}:
            raise ValueError("transfer not open for upload")
        if transfer.expires_at <= now:
            raise ValueError("transfer expired")
        attempt_id = (command.preview_attempt_id or "").strip() or str(uuid.uuid4())
        claim_owner = _preview_claim_owner(command.device_id.strip(), attempt_id)
        expectations = LocalInventoryPackageTransferExpectations(
            export_id=transfer.source_export_id.strip(),
            inventory_id=(transfer.source_inventory_id or "").strip() or None,
            capture_session_id=(transfer.source_capture_session_id or "").strip() or None,
            package_checksum_sha256=transfer.expected_package_checksum_sha256,
            csv_checksum_sha256=transfer.expected_csv_checksum_sha256,
            client_id=transfer.client_id,
            device_id=command.device_id.strip(),
            target_inventory_id=transfer.target_inventory_id,
        )
        try:
            validate_local_inventory_package_zip_identity(
                command.zip_content,
                expectations=expectations,
            )
        except LocalInventoryPackageError as exc:
            raise ValueError(str(exc)) from exc
        claimed = self._repo.try_claim_transfer(
            transfer.id,
            claim_owner_id=claim_owner,
            expected_status="pending",
            new_status="transferring",
            now=now,
            lease_duration=DEFAULT_PREVIEW_CLAIM_LEASE,
            renew_if_owner_matches=False,
        )
        if claimed is None:
            raise ValueError("transfer already claimed")
        working = claimed
        try:
            rewind_zip_content(command.zip_content)
            package = self._preview.execute(
                inventory_id=working.target_inventory_id,
                content=command.zip_content,
                authorized_client_id=working.client_id,
            )
        except Exception as exc:
            failed = replace(
                working,
                status="pending",
                updated_at=now,
                claim_owner_id=None,
                claim_expires_at=None,
                claim_fencing_token=working.claim_fencing_token + 1,
                error_code="PREVIEW_FAILED",
                error_message=str(exc)[:500],
            )
            self._repo.try_persist_transfer_with_claim(
                failed,
                claim_owner_id=claim_owner,
                fencing_token=working.claim_fencing_token,
            )
            raise
        updated = RemotePackageTransferRequest(
            id=working.id,
            client_id=working.client_id,
            device_id=working.device_id,
            target_inventory_id=working.target_inventory_id,
            source_capture_session_id=working.source_capture_session_id,
            source_export_id=working.source_export_id,
            idempotency_key=working.idempotency_key,
            status="preview_ready",
            expires_at=working.expires_at,
            created_at=working.created_at,
            updated_at=now,
            source_inventory_id=working.source_inventory_id,
            package_id=package.id,
            server_export_id=package.export_id,
            expected_package_checksum_sha256=working.expected_package_checksum_sha256,
            expected_csv_checksum_sha256=working.expected_csv_checksum_sha256,
            claim_owner_id=None,
            claim_fencing_token=working.claim_fencing_token + 1,
            claim_expires_at=None,
            created_by_user_id=working.created_by_user_id,
        )
        persisted = self._repo.try_persist_transfer_with_claim(
            updated,
            claim_owner_id=claim_owner,
            fencing_token=working.claim_fencing_token,
        )
        if persisted is None:
            raise ValueError("transfer claim lost during preview")
        return persisted, package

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
                expected_package_checksum_sha256=transfer.expected_package_checksum_sha256,
                expected_csv_checksum_sha256=transfer.expected_csv_checksum_sha256,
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
        now = self._clock.now()
        self._repo.expire_stale_transfers(now=now)
        transfer = self._repo.get_transfer_by_id(command.transfer_id.strip())
        if transfer is None or transfer.client_id != command.client_id.strip():
            raise ValueError("transfer not found")
        if not transfer.server_export_id:
            raise ValueError("missing server export id")
        if transfer.status == "confirmed":
            result = self._confirm.execute(
                inventory_id=transfer.target_inventory_id,
                export_id=transfer.server_export_id,
                conflict_policy=command.conflict_policy,
                client_supplier_id=command.client_supplier_id,
            )
            return transfer, result
        if transfer.status != "preview_ready":
            raise ValueError("transfer not ready for confirm")
        if transfer.expires_at <= now:
            raise ValueError("transfer expired")
        result = self._confirm.execute(
            inventory_id=transfer.target_inventory_id,
            export_id=transfer.server_export_id,
            conflict_policy=command.conflict_policy,
            client_supplier_id=command.client_supplier_id,
        )
        finalized, already_confirmed = self._repo.try_finalize_transfer_confirm(
            transfer.id,
            client_id=command.client_id.strip(),
            now=now,
        )
        if finalized is None:
            raise ValueError("transfer not ready for confirm")
        if already_confirmed:
            return finalized, result
        return finalized, result


@dataclass(frozen=True)
class GetClientRemotePackageTransferCommand:
    client_id: str
    transfer_id: str


class GetClientRemotePackageTransferUseCase:
    def __init__(self, *, repo: RaspberryScannerRepository) -> None:
        self._repo = repo

    def execute(self, command: GetClientRemotePackageTransferCommand) -> RemotePackageTransferRequest:
        transfer = self._repo.get_transfer_by_id(command.transfer_id.strip())
        if transfer is None or transfer.client_id != command.client_id.strip():
            raise ValueError("transfer not found")
        return transfer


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
