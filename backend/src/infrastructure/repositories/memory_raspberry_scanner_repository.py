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
            if row.claim_expires_at is not None:
                if row.claim_expires_at > now:
                    continue
            elif now - row.updated_at <= stale_after:
                continue
            self._transfers[transfer_id] = replace(
                row,
                status="pending",
                updated_at=now,
                claim_owner_id=None,
                claim_expires_at=None,
                claim_fencing_token=row.claim_fencing_token + 1,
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
        claim_owner_id: str,
        expected_status: RemotePackageTransferStatus,
        new_status: RemotePackageTransferStatus,
        now: datetime,
        lease_duration: timedelta,
        renew_if_owner_matches: bool = False,
    ) -> RemotePackageTransferRequest | None:
        owner = claim_owner_id.strip()
        if not owner:
            return None
        with self._transfer_claim_lock:
            row = self._transfers.get(transfer_id)
            if row is None or row.expires_at <= now:
                return None
            if row.status == expected_status:
                claimed = replace(
                    row,
                    status=new_status,
                    updated_at=now,
                    claim_owner_id=owner,
                    claim_fencing_token=row.claim_fencing_token + 1,
                    claim_expires_at=now + lease_duration,
                )
                self._transfers[transfer_id] = claimed
                return claimed
            if (
                renew_if_owner_matches
                and row.status == new_status
                and (row.claim_owner_id or "").strip() == owner
                and row.claim_expires_at is not None
                and row.claim_expires_at > now
            ):
                renewed = replace(
                    row,
                    updated_at=now,
                    claim_expires_at=now + lease_duration,
                )
                self._transfers[transfer_id] = renewed
                return renewed
            return None

    def try_persist_transfer_with_claim(
        self,
        transfer: RemotePackageTransferRequest,
        *,
        claim_owner_id: str,
        fencing_token: int,
    ) -> RemotePackageTransferRequest | None:
        owner = claim_owner_id.strip()
        with self._transfer_claim_lock:
            row = self._transfers.get(transfer.id)
            if row is None:
                return None
            if (row.claim_owner_id or "").strip() != owner:
                return None
            if int(row.claim_fencing_token) != int(fencing_token):
                return None
            self._transfers[transfer.id] = transfer
            return transfer

    def try_release_transfer_claim(
        self,
        transfer_id: str,
        *,
        claim_owner_id: str,
        fencing_token: int,
        now: datetime,
    ) -> RemotePackageTransferRequest | None:
        owner = claim_owner_id.strip()
        with self._transfer_claim_lock:
            row = self._transfers.get(transfer_id)
            if row is None:
                return None
            if (row.claim_owner_id or "").strip() != owner:
                return None
            if int(row.claim_fencing_token) != int(fencing_token):
                return None
            released = replace(
                row,
                status="pending",
                updated_at=now,
                claim_owner_id=None,
                claim_expires_at=None,
                claim_fencing_token=row.claim_fencing_token + 1,
            )
            self._transfers[transfer_id] = released
            return released

    def renew_transfer_claim(
        self,
        transfer_id: str,
        *,
        claim_owner_id: str,
        fencing_token: int,
        now: datetime,
        lease_duration: timedelta,
    ) -> RemotePackageTransferRequest | None:
        owner = claim_owner_id.strip()
        with self._transfer_claim_lock:
            row = self._transfers.get(transfer_id)
            if row is None or row.expires_at <= now:
                return None
            if (row.claim_owner_id or "").strip() != owner:
                return None
            if int(row.claim_fencing_token) != int(fencing_token):
                return None
            if row.claim_expires_at is None:
                return None
            renewed = replace(
                row,
                updated_at=now,
                claim_expires_at=now + lease_duration,
            )
            self._transfers[transfer_id] = renewed
            return renewed

    def try_finalize_transfer_confirm(
        self,
        transfer_id: str,
        *,
        client_id: str,
        now: datetime,
    ) -> tuple[RemotePackageTransferRequest | None, bool]:
        with self._transfer_claim_lock:
            row = self._transfers.get(transfer_id)
            if row is None or row.client_id != client_id.strip():
                return None, False
            if row.status == "confirmed":
                return row, True
            if row.status != "preview_ready" or row.expires_at <= now:
                return None, False
            confirmed = replace(
                row,
                status="confirmed",
                updated_at=now,
                claim_owner_id=None,
                claim_expires_at=None,
            )
            self._transfers[transfer_id] = confirmed
            return confirmed, False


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
