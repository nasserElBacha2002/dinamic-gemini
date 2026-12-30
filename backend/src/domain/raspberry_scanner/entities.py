"""Raspberry scanner device registry and remote package transfer requests (DIN-757)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

RemotePackageTransferStatus = Literal[
    "pending",
    "transferring",
    "received",
    "preview_ready",
    "confirmed",
    "failed",
]

REMOTE_PACKAGE_TRANSFER_STATUSES: frozenset[str] = frozenset(
    {
        "pending",
        "transferring",
        "received",
        "preview_ready",
        "confirmed",
        "failed",
    }
)


@dataclass(frozen=True)
class RaspberryScannerDevice:
    device_id: str
    client_id: str
    display_name: str
    token_hash: str
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    software_version: str | None = None
    metadata: dict[str, Any] | None = None

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None


@dataclass(frozen=True)
class RemotePackageTransferRequest:
    id: str
    client_id: str
    device_id: str
    target_inventory_id: str
    source_capture_session_id: str
    source_export_id: str
    idempotency_key: str
    status: RemotePackageTransferStatus
    expires_at: datetime
    created_at: datetime
    updated_at: datetime
    source_inventory_id: str | None = None
    package_id: str | None = None
    server_export_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_by_user_id: str | None = None
    expected_package_checksum_sha256: str | None = None
    expected_csv_checksum_sha256: str | None = None
    claim_owner_id: str | None = None
    claim_fencing_token: int = 0
    claim_expires_at: datetime | None = None
