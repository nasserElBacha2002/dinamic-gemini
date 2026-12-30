"""FastAPI providers for DIN-757 Raspberry online / remote import."""

from __future__ import annotations

from typing import cast

from fastapi import Depends

from src.api.deps.imports import (
    get_confirm_local_inventory_package_use_case,
    get_get_local_inventory_package_use_case,
    get_preview_local_inventory_package_use_case,
)
from src.application.ports.clock import Clock
from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.application.ports.repositories import ClientRepository, InventoryRepository
from src.application.use_cases.inventories.manage_local_inventory_package import (
    ConfirmLocalInventoryPackage,
    GetLocalInventoryPackage,
    PreviewLocalInventoryPackage,
)
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    ConfirmRemotePackageTransferUseCase,
    CreateRemotePackageTransferUseCase,
    DevicePreviewRemoteTransferUseCase,
    GetClientRemotePackageTransferPackagePreviewUseCase,
    GetClientRemotePackageTransferUseCase,
    ListClientRaspberryDevicesUseCase,
    ListPendingRemoteTransfersUseCase,
    RaspberryHeartbeatUseCase,
    RegisterRaspberryDeviceUseCase,
    RevokeRaspberryDeviceUseCase,
)
from src.runtime.app_container import get_app_container
from src.runtime.v3_deps import get_client_repo, get_clock, get_inventory_repo


def get_raspberry_scanner_repo() -> RaspberryScannerRepository:
    return cast(RaspberryScannerRepository, get_app_container().get_raspberry_scanner_repo())


def get_register_raspberry_device_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    client_repo: ClientRepository = Depends(get_client_repo),
    clock: Clock = Depends(get_clock),
) -> RegisterRaspberryDeviceUseCase:
    return RegisterRaspberryDeviceUseCase(repo=repo, client_repo=client_repo, clock=clock)


def get_revoke_raspberry_device_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    clock: Clock = Depends(get_clock),
) -> RevokeRaspberryDeviceUseCase:
    return RevokeRaspberryDeviceUseCase(repo=repo, clock=clock)


def get_raspberry_heartbeat_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    clock: Clock = Depends(get_clock),
) -> RaspberryHeartbeatUseCase:
    return RaspberryHeartbeatUseCase(repo=repo, clock=clock)


def get_list_client_raspberry_devices_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    client_repo: ClientRepository = Depends(get_client_repo),
) -> ListClientRaspberryDevicesUseCase:
    return ListClientRaspberryDevicesUseCase(repo=repo, client_repo=client_repo)


def get_create_remote_package_transfer_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    inventory_repo: InventoryRepository = Depends(get_inventory_repo),
    client_repo: ClientRepository = Depends(get_client_repo),
    clock: Clock = Depends(get_clock),
) -> CreateRemotePackageTransferUseCase:
    return CreateRemotePackageTransferUseCase(
        repo=repo,
        inventory_repo=inventory_repo,
        client_repo=client_repo,
        clock=clock,
    )


def get_list_pending_remote_transfers_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    clock: Clock = Depends(get_clock),
) -> ListPendingRemoteTransfersUseCase:
    return ListPendingRemoteTransfersUseCase(repo=repo, clock=clock)


def get_device_preview_remote_transfer_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    preview_use_case: PreviewLocalInventoryPackage = Depends(
        get_preview_local_inventory_package_use_case
    ),
    clock: Clock = Depends(get_clock),
) -> DevicePreviewRemoteTransferUseCase:
    return DevicePreviewRemoteTransferUseCase(
        repo=repo,
        preview_use_case=preview_use_case,
        clock=clock,
    )


def get_client_remote_package_transfer_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
) -> GetClientRemotePackageTransferUseCase:
    return GetClientRemotePackageTransferUseCase(repo=repo)


def get_client_remote_package_transfer_package_preview_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    get_package: GetLocalInventoryPackage = Depends(get_get_local_inventory_package_use_case),
) -> GetClientRemotePackageTransferPackagePreviewUseCase:
    return GetClientRemotePackageTransferPackagePreviewUseCase(
        repo=repo,
        get_package=get_package,
    )


def get_confirm_remote_package_transfer_use_case(
    repo: RaspberryScannerRepository = Depends(get_raspberry_scanner_repo),
    confirm_use_case: ConfirmLocalInventoryPackage = Depends(
        get_confirm_local_inventory_package_use_case
    ),
    clock: Clock = Depends(get_clock),
) -> ConfirmRemotePackageTransferUseCase:
    return ConfirmRemotePackageTransferUseCase(
        repo=repo,
        confirm_use_case=confirm_use_case,
        clock=clock,
    )
