"""In-memory RaspberryScannerRepository — unit tests and memory backend."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta

from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.domain.raspberry_scanner.entities import (
    RaspberryScannerDevice,
    RemotePackageTransferRequest,
    RemotePackageTransferStatus,
)


class MemoryRaspberryScannerRepository(RaspberryScannerRepository):
    def __init__(self) -> None:
        self._devices: dict[str, RaspberryScannerDevice] = {}
        self._devices_by_hash: dict[str, RaspberryScannerDevice] = {}
        self._transfers: dict[str, RemotePackageTransferRequest] = {}
        self._idempotency: dict[tuple[str, str], str] = {}
        self._transfer_claim_lock = threading.Lock()

    def get_device_by_id(self, device_id: str) -> RaspberryScannerDevice | None:
        return self._devices.get(device_id)

    def get_device_by_token_hash(self, token_hash: str) -> RaspberryScannerDevice | None:
        return self._devices_by_hash.get(token_hash)

    def list_devices_for_client(self, client_id: str) -> list[RaspberryScannerDevice]:
        return sorted(
            (d for d in self._devices.values() if d.client_id == client_id),
            key=lambda d: d.display_name.lower(),
        )

    def save_device(self, device: RaspberryScannerDevice) -> None:
        previous = self._devices.get(device.device_id)
        if previous is not None and previous.token_hash != device.token_hash:
            self._devices_by_hash.pop(previous.token_hash, None)
        self._devices[device.device_id] = device
        self._devices_by_hash[device.token_hash] = device

    def try_update_device_heartbeat(
        self,
        device_id: str,
        *,
        last_heartbeat_at: datetime,
        software_version: str | None,
        metadata: dict | None,
        updated_at: datetime,
    ) -> RaspberryScannerDevice | None:
        current = self._devices.get(device_id)
        if current is None or current.is_revoked:
            return None
        updated = RaspberryScannerDevice(
            device_id=current.device_id,
            client_id=current.client_id,
            display_name=current.display_name,
            token_hash=current.token_hash,
            created_at=current.created_at,
            updated_at=updated_at,
            revoked_at=current.revoked_at,
            last_heartbeat_at=last_heartbeat_at,
            software_version=software_version,
            metadata=metadata,
        )
        self.save_device(updated)
        return updated

    def recover_stale_transfers_for_device(
        self,
        device_id: str,
        *,
        now: datetime,
        stale_after: timedelta,
    ) -> int:
        updated = 0
        for transfer_id, row in list(self._transfers.items()):
            if row.device_id != device_id:
                continue
            if row.status not in {"transferring", "received"}:
                continue
            if now - row.updated_at <= stale_after:
                continue
            self._transfers[transfer_id] = replace(
                row,
                status="pending",
                updated_at=now,
                error_code="TRANSFER_STALE_RECOVERED",
                error_message="transfer claim expired; eligible for retry",
            )
            updated += 1
        return updated

    def get_transfer_by_id(self, transfer_id: str) -> RemotePackageTransferRequest | None:
        return self._transfers.get(transfer_id)

    def get_transfer_by_idempotency(
        self, *, client_id: str, idempotency_key: str
    ) -> RemotePackageTransferRequest | None:
        transfer_id = self._idempotency.get((client_id, idempotency_key))
        if transfer_id is None:
            return None
        return self._transfers.get(transfer_id)

    def save_transfer(self, transfer: RemotePackageTransferRequest) -> None:
        self._transfers[transfer.id] = transfer
        self._idempotency[(transfer.client_id, transfer.idempotency_key)] = transfer.id

    def list_pending_transfers_for_device(
        self, device_id: str, *, now: datetime
    ) -> list[RemotePackageTransferRequest]:
        out: list[RemotePackageTransferRequest] = []
        for row in self._transfers.values():
            if row.device_id != device_id:
                continue
            if row.status != "pending":
                continue
            if row.expires_at <= now:
                continue
            out.append(row)
        return sorted(out, key=lambda t: t.created_at)

    def expire_stale_transfers(self, *, now: datetime) -> int:
        updated = 0
        for transfer_id, row in list(self._transfers.items()):
            if row.status in {"confirmed", "failed"}:
                continue
            if row.expires_at > now:
                continue
            failed = replace(
                row,
                status="failed",
                error_code="TRANSFER_EXPIRED",
                error_message="transfer request TTL elapsed",
                updated_at=now,
            )
            self._transfers[transfer_id] = failed
            updated += 1
        return updated

    def try_claim_transfer(
        self,
        transfer_id: str,
        *,
        expected_status: RemotePackageTransferStatus,
        new_status: RemotePackageTransferStatus,
        now: datetime,
    ) -> RemotePackageTransferRequest | None:
        with self._transfer_claim_lock:
            row = self._transfers.get(transfer_id)
            if row is None or row.status != expected_status:
                return None
            if row.expires_at <= now:
                return None
            claimed = replace(row, status=new_status, updated_at=now)
            self._transfers[transfer_id] = claimed
            return claimed


def metadata_json_dump(metadata: dict | None) -> str | None:
    if metadata is None:
        return None
    return json.dumps(metadata, separators=(",", ":"), sort_keys=True)


def metadata_json_load(raw: str | None) -> dict | None:
    if not raw:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return None
    return parsed
