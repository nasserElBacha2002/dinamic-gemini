"""Client-scoped Raspberry device admin and remote import (DIN-757)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status

from src.api.deps.imports import get_get_local_inventory_package_use_case
from src.api.deps.raspberry_scanner import (
    get_confirm_remote_package_transfer_use_case,
    get_create_remote_package_transfer_use_case,
    get_list_client_raspberry_devices_use_case,
    get_raspberry_scanner_repo,
    get_register_raspberry_device_use_case,
    get_revoke_raspberry_device_use_case,
)
from src.api.deps.security import require_client_scope
from src.api.errors import reraise_if_mapped
from src.api.schemas.local_inventory_package_schemas import LocalInventoryPackageResponse
from src.api.schemas.raspberry_scanner_schemas import (
    ConfirmRemotePackageTransferRequest,
    CreateRemotePackageTransferRequest,
    RaspberryScannerDeviceListResponse,
    RaspberryScannerDeviceResponse,
    RegisterRaspberryDeviceRequest,
    RegisterRaspberryDeviceResponse,
    RemotePackageTransferResponse,
)
from src.application.dto.access_principal import AccessPrincipal
from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.application.use_cases.inventories.manage_local_inventory_package import (
    GetLocalInventoryPackage,
)
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    ConfirmRemotePackageTransferCommand,
    ConfirmRemotePackageTransferUseCase,
    CreateRemotePackageTransferCommand,
    CreateRemotePackageTransferUseCase,
    ListClientRaspberryDevicesUseCase,
    RegisterRaspberryDeviceCommand,
    RegisterRaspberryDeviceUseCase,
    RevokeRaspberryDeviceCommand,
    RevokeRaspberryDeviceUseCase,
)
from src.config import load_settings
from src.domain.raspberry_scanner.entities import (
    RaspberryScannerDevice,
    RemotePackageTransferRequest,
)

router = APIRouter(tags=["clients-v3-raspberry"])


def _catalog_for_client_view(
    catalog: dict[str, Any] | None, *, client_id: str
) -> dict[str, Any] | None:
    from src.application.services.raspberry_device_catalog import (
        sanitize_device_catalog_for_client,
    )

    return sanitize_device_catalog_for_client(catalog, client_id=client_id)


def _online_grace() -> timedelta:
    return timedelta(seconds=load_settings().raspberry_device_online_grace_seconds)


def _device_response(
    device: RaspberryScannerDevice, *, now: datetime
) -> RaspberryScannerDeviceResponse:
    meta = device.metadata or {}
    raw_catalog = meta.get("catalog") if isinstance(meta.get("catalog"), dict) else None
    catalog = _catalog_for_client_view(raw_catalog, client_id=device.client_id)
    online = (
        device.last_heartbeat_at is not None
        and not device.is_revoked
        and device.last_heartbeat_at >= now - _online_grace()
    )
    return RaspberryScannerDeviceResponse(
        device_id=device.device_id,
        client_id=device.client_id,
        display_name=device.display_name,
        revoked_at=device.revoked_at,
        last_heartbeat_at=device.last_heartbeat_at,
        software_version=device.software_version,
        online=online,
        catalog=catalog,
    )


def _transfer_response(
    transfer: RemotePackageTransferRequest, *, duplicate: bool = False
) -> RemotePackageTransferResponse:
    return RemotePackageTransferResponse(
        transfer_id=transfer.id,
        client_id=transfer.client_id,
        device_id=transfer.device_id,
        target_inventory_id=transfer.target_inventory_id,
        source_capture_session_id=transfer.source_capture_session_id,
        source_export_id=transfer.source_export_id,
        source_inventory_id=transfer.source_inventory_id,
        status=transfer.status,
        package_id=transfer.package_id,
        server_export_id=transfer.server_export_id,
        expected_package_checksum_sha256=transfer.expected_package_checksum_sha256,
        expected_csv_checksum_sha256=transfer.expected_csv_checksum_sha256,
        error_code=transfer.error_code,
        error_message=transfer.error_message,
        expires_at=transfer.expires_at,
        created_at=transfer.created_at,
        updated_at=transfer.updated_at,
        duplicate=duplicate,
    )


@router.get(
    "/{client_id}/raspberry-devices",
    response_model=RaspberryScannerDeviceListResponse,
    summary="List Raspberry scanner devices for a client",
)
def list_client_raspberry_devices(
    client_id: str,
    _principal: AccessPrincipal = Depends(require_client_scope),
    use_case: ListClientRaspberryDevicesUseCase = Depends(
        get_list_client_raspberry_devices_use_case
    ),
) -> RaspberryScannerDeviceListResponse:
    try:
        devices = use_case.execute(client_id)
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    now = datetime.now(timezone.utc)
    return RaspberryScannerDeviceListResponse(items=[_device_response(d, now=now) for d in devices])


@router.post(
    "/{client_id}/raspberry-devices",
    response_model=RegisterRaspberryDeviceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a Raspberry device for a client (returns one-time token)",
)
def register_raspberry_device(
    client_id: str,
    body: RegisterRaspberryDeviceRequest,
    _principal: AccessPrincipal = Depends(require_client_scope),
    use_case: RegisterRaspberryDeviceUseCase = Depends(get_register_raspberry_device_use_case),
) -> RegisterRaspberryDeviceResponse:
    try:
        result = use_case.execute(
            RegisterRaspberryDeviceCommand(
                client_id=client_id,
                device_id=body.device_id,
                display_name=body.display_name,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return RegisterRaspberryDeviceResponse(
        device_id=result.device.device_id,
        client_id=result.device.client_id,
        display_name=result.device.display_name,
        device_token=result.device_token,
        created_at=result.device.created_at,
    )


@router.post(
    "/{client_id}/raspberry-devices/{device_id}/revoke",
    response_model=RaspberryScannerDeviceResponse,
    summary="Revoke a Raspberry device token",
)
def revoke_raspberry_device(
    client_id: str,
    device_id: str,
    _principal: AccessPrincipal = Depends(require_client_scope),
    use_case: RevokeRaspberryDeviceUseCase = Depends(get_revoke_raspberry_device_use_case),
) -> RaspberryScannerDeviceResponse:
    try:
        device = use_case.execute(
            RevokeRaspberryDeviceCommand(client_id=client_id, device_id=device_id)
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    now = datetime.now(timezone.utc)
    return _device_response(device, now=now)


@router.post(
    "/{client_id}/raspberry-devices/{device_id}/remote-package-transfers",
    response_model=RemotePackageTransferResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Request a remote package import from a Raspberry device",
)
def create_remote_package_transfer(
    client_id: str,
    device_id: str,
    body: CreateRemotePackageTransferRequest,
    response: Response,
    principal: AccessPrincipal = Depends(require_client_scope),
    use_case: CreateRemotePackageTransferUseCase = Depends(
        get_create_remote_package_transfer_use_case
    ),
) -> RemotePackageTransferResponse:
    try:
        result = use_case.execute(
            CreateRemotePackageTransferCommand(
                client_id=client_id,
                device_id=device_id,
                target_inventory_id=body.target_inventory_id,
                source_capture_session_id=body.source_capture_session_id,
                source_export_id=body.source_export_id,
                source_inventory_id=body.source_inventory_id,
                idempotency_key=body.idempotency_key,
                created_by=principal,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    response.status_code = status.HTTP_200_OK if result.duplicate else status.HTTP_201_CREATED
    return _transfer_response(result.transfer, duplicate=result.duplicate)


@router.get(
    "/{client_id}/remote-package-transfers/{transfer_id}",
    response_model=RemotePackageTransferResponse,
    summary="Get remote package transfer status",
)
def get_remote_package_transfer(
    client_id: str,
    transfer_id: str,
    _principal: AccessPrincipal = Depends(require_client_scope),
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
) -> RemotePackageTransferResponse:
    transfer = repo.get_transfer_by_id(transfer_id.strip())
    if transfer is None or transfer.client_id != client_id.strip():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transfer not found")
    return _transfer_response(transfer)


@router.get(
    "/{client_id}/remote-package-transfers/{transfer_id}/package-preview",
    response_model=LocalInventoryPackageResponse,
    summary="Read staged package preview for a remote transfer",
)
def get_remote_package_transfer_package_preview(
    client_id: str,
    transfer_id: str,
    _principal: AccessPrincipal = Depends(require_client_scope),
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    get_package: GetLocalInventoryPackage = Depends(get_get_local_inventory_package_use_case),
) -> LocalInventoryPackageResponse:
    from src.api.routes.v3.local_inventory_packages import _response as package_response

    transfer = repo.get_transfer_by_id(transfer_id.strip())
    if transfer is None or transfer.client_id != client_id.strip():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transfer not found")
    if transfer.status not in {"preview_ready", "confirmed"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="transfer has no preview package available",
        )
    if not transfer.package_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="preview package missing",
        )
    try:
        package = get_package.execute(
            inventory_id=transfer.target_inventory_id,
            package_id=transfer.package_id,
        )
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return package_response(package, duplicate=False)


@router.post(
    "/{client_id}/remote-package-transfers/{transfer_id}/confirm",
    response_model=LocalInventoryPackageResponse,
    summary="Confirm a remote package transfer after preview",
)
def confirm_remote_package_transfer(
    client_id: str,
    transfer_id: str,
    body: ConfirmRemotePackageTransferRequest,
    principal: AccessPrincipal = Depends(require_client_scope),
    use_case: ConfirmRemotePackageTransferUseCase = Depends(
        get_confirm_remote_package_transfer_use_case
    ),
):
    from src.api.routes.v3.local_inventory_packages import _response as package_response

    try:
        _transfer, (package, duplicate) = use_case.execute(
            ConfirmRemotePackageTransferCommand(
                client_id=client_id,
                transfer_id=transfer_id,
                conflict_policy=body.conflict_policy,
                client_supplier_id=body.client_supplier_id,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    _ = principal
    return package_response(package, duplicate=duplicate)
