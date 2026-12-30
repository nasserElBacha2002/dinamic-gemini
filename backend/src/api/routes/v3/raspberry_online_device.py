"""Device-authenticated Raspberry online endpoints (DIN-757)."""

from __future__ import annotations

from typing import BinaryIO, cast

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from src.api.constants.route_paths import API_V3_PREFIX
from src.api.deps.raspberry_scanner import (
    get_device_preview_remote_transfer_use_case,
    get_list_pending_remote_transfers_use_case,
    get_raspberry_heartbeat_use_case,
)
from src.api.deps.security import (
    RaspberryDeviceAuth,
    require_per_device_registered_raspberry_device,
)
from src.api.errors import reraise_if_mapped
from src.api.routes.v3.client_raspberry_scanner import _transfer_response
from src.api.schemas.local_inventory_package_schemas import LocalInventoryPackageResponse
from src.api.schemas.raspberry_scanner_schemas import (
    RaspberryHeartbeatRequest,
    RemotePackageTransferListResponse,
)
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    DevicePreviewRemoteTransferCommand,
    DevicePreviewRemoteTransferUseCase,
    ListPendingRemoteTransfersUseCase,
    RaspberryHeartbeatCommand,
    RaspberryHeartbeatUseCase,
)

router = APIRouter(
    prefix=f"{API_V3_PREFIX}/raspberry",
    tags=["raspberry-v3-device"],
)


@router.post(
    "/heartbeat",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Raspberry device heartbeat and catalog publish",
)
def raspberry_heartbeat(
    body: RaspberryHeartbeatRequest,
    auth: RaspberryDeviceAuth = Depends(require_per_device_registered_raspberry_device),
    use_case: RaspberryHeartbeatUseCase = Depends(get_raspberry_heartbeat_use_case),
) -> None:
    assert auth.device_id is not None
    try:
        use_case.execute(
            RaspberryHeartbeatCommand(
                device_id=auth.device_id,
                software_version=body.software_version,
                catalog=body.catalog,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except Exception as exc:
        reraise_if_mapped(exc)
        raise


@router.get(
    "/remote-package-transfers",
    response_model=RemotePackageTransferListResponse,
    summary="Poll pending remote package transfer requests",
)
def list_pending_remote_package_transfers(
    auth: RaspberryDeviceAuth = Depends(require_per_device_registered_raspberry_device),
    use_case: ListPendingRemoteTransfersUseCase = Depends(
        get_list_pending_remote_transfers_use_case
    ),
) -> RemotePackageTransferListResponse:
    assert auth.device_id is not None
    items = use_case.execute(auth.device_id)
    return RemotePackageTransferListResponse(items=[_transfer_response(t) for t in items])


@router.post(
    "/remote-package-transfers/{transfer_id}/preview",
    response_model=LocalInventoryPackageResponse,
    summary="Upload ZIP and preview for a remote transfer request",
)
async def preview_remote_package_transfer(
    transfer_id: str,
    file: UploadFile = File(...),
    auth: RaspberryDeviceAuth = Depends(require_per_device_registered_raspberry_device),
    use_case: DevicePreviewRemoteTransferUseCase = Depends(
        get_device_preview_remote_transfer_use_case
    ),
) -> LocalInventoryPackageResponse:
    from src.api.routes.v3.local_inventory_packages import _response as package_response
    from src.application.services.upload_stream_io import spool_upload_to_tempfile
    from src.config import load_settings

    assert auth.device_id is not None
    settings = load_settings()
    max_bytes = int(
        getattr(settings, "server_local_inventory_package_max_bytes", 200 * 1024 * 1024)
    )
    try:
        spooled, size, _digest = spool_upload_to_tempfile(file.file, max_file_bytes=max_bytes)
    except ValueError as exc:
        if "exceeds max size" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=str(exc),
            ) from exc
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if size <= 0:
        spooled.close()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty file")
    try:
        spooled.seek(0)
        try:
            _transfer, package = use_case.execute(
                DevicePreviewRemoteTransferCommand(
                    device_id=auth.device_id,
                    transfer_id=transfer_id,
                    zip_content=cast(BinaryIO, spooled),
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except Exception as exc:
            reraise_if_mapped(exc)
            raise
    finally:
        spooled.close()
    return package_response(package, duplicate=False)
