"""DIN-757 — Raspberry device registry and remote package transfer DTOs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

RemotePackageTransferStatusLiteral = Literal[
    "pending",
    "transferring",
    "received",
    "preview_ready",
    "confirmed",
    "failed",
]


class RegisterRaspberryDeviceRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=256)


class RegisterRaspberryDeviceResponse(BaseModel):
    device_id: str
    client_id: str
    display_name: str
    device_token: str
    created_at: datetime


class RaspberryScannerDeviceResponse(BaseModel):
    device_id: str
    client_id: str
    display_name: str
    revoked_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    software_version: str | None = None
    online: bool = False
    catalog: dict[str, Any] | None = None


class RaspberryScannerDeviceListResponse(BaseModel):
    items: list[RaspberryScannerDeviceResponse]


class RaspberryHeartbeatRequest(BaseModel):
    software_version: str | None = None
    catalog: dict[str, Any] | None = None


class CreateRemotePackageTransferRequest(BaseModel):
    target_inventory_id: str = Field(min_length=1)
    source_capture_session_id: str = Field(min_length=1)
    source_export_id: str = Field(min_length=1)
    source_inventory_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=128)


class RemotePackageTransferResponse(BaseModel):
    transfer_id: str
    client_id: str
    device_id: str
    target_inventory_id: str
    source_capture_session_id: str
    source_export_id: str
    source_inventory_id: str | None = None
    status: RemotePackageTransferStatusLiteral
    package_id: str | None = None
    server_export_id: str | None = None
    expected_package_checksum_sha256: str | None = None
    expected_csv_checksum_sha256: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime
    duplicate: bool = False


class RemotePackageTransferListResponse(BaseModel):
    items: list[RemotePackageTransferResponse]


class ConfirmRemotePackageTransferRequest(BaseModel):
    conflict_policy: str = "SKIP"
    client_supplier_id: str | None = None
