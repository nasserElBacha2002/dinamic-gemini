"""Persistence port for Raspberry devices and remote package transfers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta

from src.domain.raspberry_scanner.entities import (
    RaspberryScannerDevice,
    RemotePackageTransferRequest,
    RemotePackageTransferStatus,
)


class RaspberryScannerRepository(ABC):
    @abstractmethod
    def get_device_by_id(self, device_id: str) -> RaspberryScannerDevice | None: ...

    @abstractmethod
    def get_device_by_token_hash(self, token_hash: str) -> RaspberryScannerDevice | None: ...

    @abstractmethod
    def list_devices_for_client(self, client_id: str) -> list[RaspberryScannerDevice]: ...

    @abstractmethod
    def save_device(self, device: RaspberryScannerDevice) -> None: ...

    @abstractmethod
    def try_update_device_heartbeat(
        self,
        device_id: str,
        *,
        last_heartbeat_at: datetime,
        software_version: str | None,
        metadata: dict | None,
        updated_at: datetime,
    ) -> RaspberryScannerDevice | None: ...

    @abstractmethod
    def recover_stale_transfers_for_device(
        self,
        device_id: str,
        *,
        now: datetime,
        stale_after: timedelta,
    ) -> int: ...

    @abstractmethod
    def get_transfer_by_id(self, transfer_id: str) -> RemotePackageTransferRequest | None: ...

    @abstractmethod
    def get_transfer_by_idempotency(
        self, *, client_id: str, idempotency_key: str
    ) -> RemotePackageTransferRequest | None: ...

    @abstractmethod
    def save_transfer(self, transfer: RemotePackageTransferRequest) -> None: ...

    @abstractmethod
    def list_pending_transfers_for_device(
        self, device_id: str, *, now: datetime
    ) -> list[RemotePackageTransferRequest]: ...

    @abstractmethod
    def expire_stale_transfers(self, *, now: datetime) -> int: ...

    @abstractmethod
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
    ) -> RemotePackageTransferRequest | None: ...

    @abstractmethod
    def try_persist_transfer_with_claim(
        self,
        transfer: RemotePackageTransferRequest,
        *,
        claim_owner_id: str,
        fencing_token: int,
    ) -> RemotePackageTransferRequest | None: ...

    @abstractmethod
    def try_release_transfer_claim(
        self,
        transfer_id: str,
        *,
        claim_owner_id: str,
        fencing_token: int,
        now: datetime,
    ) -> RemotePackageTransferRequest | None: ...

    @abstractmethod
    def renew_transfer_claim(
        self,
        transfer_id: str,
        *,
        claim_owner_id: str,
        fencing_token: int,
        now: datetime,
        lease_duration: timedelta,
    ) -> RemotePackageTransferRequest | None: ...

    @abstractmethod
    def try_finalize_transfer_confirm(
        self,
        transfer_id: str,
        *,
        client_id: str,
        now: datetime,
    ) -> tuple[RemotePackageTransferRequest | None, bool]:
        """Mark preview_ready transfer confirmed. Returns (row, already_confirmed)."""
