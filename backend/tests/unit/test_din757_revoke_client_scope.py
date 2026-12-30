"""DIN-757 revoke device must be scoped by client_id."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.application.ports.clock import Clock
from src.application.services.raspberry_device_token_crypto import hash_raspberry_device_token
from src.application.use_cases.raspberry.manage_raspberry_scanner import (
    RevokeRaspberryDeviceCommand,
    RevokeRaspberryDeviceUseCase,
)
from src.domain.raspberry_scanner.entities import RaspberryScannerDevice
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)


class _FixedClock(Clock):
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _device(*, client_id: str, device_id: str = "pi-1") -> RaspberryScannerDevice:
    now = _now()
    return RaspberryScannerDevice(
        device_id=device_id,
        client_id=client_id,
        display_name=device_id,
        token_hash=hash_raspberry_device_token("token-" + device_id),
        created_at=now,
        updated_at=now,
    )


def test_cannot_revoke_device_for_other_client() -> None:
    repo = MemoryRaspberryScannerRepository()
    repo.save_device(_device(client_id="client-a"))
    use_case = RevokeRaspberryDeviceUseCase(repo=repo, clock=_FixedClock(_now()))
    with pytest.raises(ValueError, match="device not found"):
        use_case.execute(RevokeRaspberryDeviceCommand(client_id="client-b", device_id="pi-1"))


def test_revoke_success_same_client() -> None:
    repo = MemoryRaspberryScannerRepository()
    repo.save_device(_device(client_id="client-a"))
    use_case = RevokeRaspberryDeviceUseCase(repo=repo, clock=_FixedClock(_now()))
    revoked = use_case.execute(RevokeRaspberryDeviceCommand(client_id="client-a", device_id="pi-1"))
    assert revoked.is_revoked
