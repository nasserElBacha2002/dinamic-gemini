"""SQL Server RaspberryScannerRepository — DIN-757."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from src.application.errors import RepositoryRowMappingError
from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.database.sqlserver import SqlServerClient
from src.domain.raspberry_scanner.entities import (
    RaspberryScannerDevice,
    RemotePackageTransferRequest,
    RemotePackageTransferStatus,
)
from src.infrastructure.database.sql_transaction import sql_repository_cursor


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=timezone.utc)


def _metadata_from_raw(raw: object) -> dict | None:
    if raw is None or not str(raw).strip():
        return None
    parsed = json.loads(str(raw))
    if not isinstance(parsed, dict):
        raise RepositoryRowMappingError("raspberry_scanner_devices.metadata_json invalid")
    return parsed


def _device_from_row(row: object) -> RaspberryScannerDevice:
    created = _ensure_utc(getattr(row, "created_at", None))
    updated = _ensure_utc(getattr(row, "updated_at", None))
    if created is None or updated is None:
        raise RepositoryRowMappingError("raspberry_scanner_devices missing timestamps")
    sw = getattr(row, "software_version", None)
    return RaspberryScannerDevice(
        device_id=str(getattr(row, "device_id")),
        client_id=str(getattr(row, "client_id")),
        display_name=str(getattr(row, "display_name")),
        token_hash=str(getattr(row, "token_hash")),
        created_at=created,
        updated_at=updated,
        revoked_at=_ensure_utc(getattr(row, "revoked_at", None)),
        last_heartbeat_at=_ensure_utc(getattr(row, "last_heartbeat_at", None)),
        software_version=str(sw).strip() if sw is not None and str(sw).strip() else None,
        metadata=_metadata_from_raw(getattr(row, "metadata_json", None)),
    )


def _transfer_from_row(row: object) -> RemotePackageTransferRequest:
    created = _ensure_utc(getattr(row, "created_at", None))
    updated = _ensure_utc(getattr(row, "updated_at", None))
    expires = _ensure_utc(getattr(row, "expires_at", None))
    if created is None or updated is None or expires is None:
        raise RepositoryRowMappingError("remote_package_transfer_requests missing timestamps")
    src_inv = getattr(row, "source_inventory_id", None)
    pkg = getattr(row, "package_id", None)
    server_export = getattr(row, "server_export_id", None)
    return RemotePackageTransferRequest(
        id=str(getattr(row, "id")),
        client_id=str(getattr(row, "client_id")),
        device_id=str(getattr(row, "device_id")),
        target_inventory_id=str(getattr(row, "target_inventory_id")),
        source_capture_session_id=str(getattr(row, "source_capture_session_id")),
        source_export_id=str(getattr(row, "source_export_id")),
        idempotency_key=str(getattr(row, "idempotency_key")),
        status=str(getattr(row, "status")),  # type: ignore[arg-type]
        expires_at=expires,
        created_at=created,
        updated_at=updated,
        source_inventory_id=str(src_inv).strip() if src_inv else None,
        package_id=str(pkg).strip() if pkg else None,
        server_export_id=str(server_export).strip() if server_export else None,
        error_code=getattr(row, "error_code", None),
        error_message=getattr(row, "error_message", None),
        created_by_user_id=getattr(row, "created_by_user_id", None),
    )


_DEVICE_SELECT = """
SELECT device_id, client_id, display_name, token_hash, revoked_at,
       last_heartbeat_at, software_version, metadata_json, created_at, updated_at
FROM raspberry_scanner_devices
"""

_TRANSFER_SELECT = """
SELECT id, client_id, device_id, target_inventory_id, source_inventory_id,
       source_capture_session_id, source_export_id, idempotency_key, status,
       package_id, server_export_id, error_code, error_message,
       created_by_user_id, expires_at, created_at, updated_at
FROM remote_package_transfer_requests
"""


class SqlRaspberryScannerRepository(RaspberryScannerRepository):
    def __init__(self, client: SqlServerClient) -> None:
        self._client = client

    def get_device_by_id(self, device_id: str) -> RaspberryScannerDevice | None:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(f"{_DEVICE_SELECT} WHERE device_id = ?", (device_id,))
            row = cursor.fetchone()
            return _device_from_row(row) if row is not None else None

    def get_device_by_token_hash(self, token_hash: str) -> RaspberryScannerDevice | None:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(f"{_DEVICE_SELECT} WHERE token_hash = ?", (token_hash,))
            row = cursor.fetchone()
            return _device_from_row(row) if row is not None else None

    def list_devices_for_client(self, client_id: str) -> list[RaspberryScannerDevice]:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                f"{_DEVICE_SELECT} WHERE client_id = ? ORDER BY display_name",
                (client_id,),
            )
            return [_device_from_row(row) for row in cursor.fetchall()]

    def save_device(self, device: RaspberryScannerDevice) -> None:
        metadata_json = (
            json.dumps(device.metadata, separators=(",", ":"), sort_keys=True)
            if device.metadata is not None
            else None
        )
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                """
                MERGE raspberry_scanner_devices AS target
                USING (SELECT ? AS device_id) AS source
                ON target.device_id = source.device_id
                WHEN MATCHED THEN
                    UPDATE SET
                        client_id = ?,
                        display_name = ?,
                        token_hash = ?,
                        revoked_at = ?,
                        last_heartbeat_at = ?,
                        software_version = ?,
                        metadata_json = ?,
                        updated_at = ?
                WHEN NOT MATCHED THEN
                    INSERT (
                        device_id, client_id, display_name, token_hash,
                        revoked_at, last_heartbeat_at, software_version,
                        metadata_json, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    device.device_id,
                    device.client_id,
                    device.display_name,
                    device.token_hash,
                    device.revoked_at,
                    device.last_heartbeat_at,
                    device.software_version,
                    metadata_json,
                    device.updated_at,
                    device.device_id,
                    device.client_id,
                    device.display_name,
                    device.token_hash,
                    device.revoked_at,
                    device.last_heartbeat_at,
                    device.software_version,
                    metadata_json,
                    device.created_at,
                    device.updated_at,
                ),
            )

    def try_update_device_heartbeat(
        self,
        device_id: str,
        *,
        last_heartbeat_at: datetime,
        software_version: str | None,
        metadata: dict | None,
        updated_at: datetime,
    ) -> RaspberryScannerDevice | None:
        metadata_json = (
            json.dumps(metadata, separators=(",", ":"), sort_keys=True)
            if metadata is not None
            else None
        )
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                """
                UPDATE raspberry_scanner_devices
                SET last_heartbeat_at = ?,
                    software_version = ?,
                    metadata_json = ?,
                    updated_at = ?
                WHERE device_id = ? AND revoked_at IS NULL
                """,
                (
                    last_heartbeat_at,
                    software_version,
                    metadata_json,
                    updated_at,
                    device_id,
                ),
            )
            if int(cursor.rowcount or 0) != 1:
                return None
        return self.get_device_by_id(device_id)

    def recover_stale_transfers_for_device(
        self,
        device_id: str,
        *,
        now: datetime,
        stale_after,
    ) -> int:
        cutoff = now - stale_after
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                """
                UPDATE remote_package_transfer_requests
                SET status = N'pending',
                    error_code = N'TRANSFER_STALE_RECOVERED',
                    error_message = N'transfer claim expired; eligible for retry',
                    updated_at = ?
                WHERE device_id = ?
                  AND status IN (N'transferring', N'received')
                  AND updated_at <= ?
                """,
                (now, device_id, cutoff),
            )
            return int(cursor.rowcount or 0)

    def get_transfer_by_id(self, transfer_id: str) -> RemotePackageTransferRequest | None:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(f"{_TRANSFER_SELECT} WHERE id = ?", (transfer_id,))
            row = cursor.fetchone()
            return _transfer_from_row(row) if row is not None else None

    def get_transfer_by_idempotency(
        self, *, client_id: str, idempotency_key: str
    ) -> RemotePackageTransferRequest | None:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                f"{_TRANSFER_SELECT} WHERE client_id = ? AND idempotency_key = ?",
                (client_id, idempotency_key),
            )
            row = cursor.fetchone()
            return _transfer_from_row(row) if row is not None else None

    def save_transfer(self, transfer: RemotePackageTransferRequest) -> None:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                """
                MERGE remote_package_transfer_requests AS target
                USING (SELECT ? AS id) AS source
                ON target.id = source.id
                WHEN MATCHED THEN
                    UPDATE SET
                        status = ?,
                        package_id = ?,
                        server_export_id = ?,
                        error_code = ?,
                        error_message = ?,
                        updated_at = ?
                WHEN NOT MATCHED THEN
                    INSERT (
                        id, client_id, device_id, target_inventory_id,
                        source_inventory_id, source_capture_session_id,
                        source_export_id, idempotency_key, status, package_id,
                        server_export_id, error_code, error_message,
                        created_by_user_id, expires_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    transfer.id,
                    transfer.status,
                    transfer.package_id,
                    transfer.server_export_id,
                    transfer.error_code,
                    transfer.error_message,
                    transfer.updated_at,
                    transfer.id,
                    transfer.client_id,
                    transfer.device_id,
                    transfer.target_inventory_id,
                    transfer.source_inventory_id,
                    transfer.source_capture_session_id,
                    transfer.source_export_id,
                    transfer.idempotency_key,
                    transfer.status,
                    transfer.package_id,
                    transfer.server_export_id,
                    transfer.error_code,
                    transfer.error_message,
                    transfer.created_by_user_id,
                    transfer.expires_at,
                    transfer.created_at,
                    transfer.updated_at,
                ),
            )

    def list_pending_transfers_for_device(
        self, device_id: str, *, now: datetime
    ) -> list[RemotePackageTransferRequest]:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                f"""
                {_TRANSFER_SELECT}
                WHERE device_id = ? AND status = N'pending' AND expires_at > ?
                ORDER BY created_at
                """,
                (device_id, now),
            )
            return [_transfer_from_row(row) for row in cursor.fetchall()]

    def expire_stale_transfers(self, *, now: datetime) -> int:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                """
                UPDATE remote_package_transfer_requests
                SET status = N'failed',
                    error_code = N'TRANSFER_EXPIRED',
                    error_message = N'transfer request TTL elapsed',
                    updated_at = ?
                WHERE expires_at <= ?
                  AND status NOT IN (N'confirmed', N'failed')
                """,
                (now, now),
            )
            return int(cursor.rowcount or 0)

    def try_claim_transfer(
        self,
        transfer_id: str,
        *,
        expected_status: RemotePackageTransferStatus,
        new_status: RemotePackageTransferStatus,
        now: datetime,
    ) -> RemotePackageTransferRequest | None:
        with sql_repository_cursor(self._client) as cursor:
            cursor.execute(
                f"""
                {_TRANSFER_SELECT}
                WHERE id = ? AND status = ? AND expires_at > ?
                """,
                (transfer_id, expected_status, now),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            cursor.execute(
                """
                UPDATE remote_package_transfer_requests
                SET status = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (new_status, now, transfer_id, expected_status),
            )
            if int(cursor.rowcount or 0) != 1:
                return None
        return self.get_transfer_by_id(transfer_id)
