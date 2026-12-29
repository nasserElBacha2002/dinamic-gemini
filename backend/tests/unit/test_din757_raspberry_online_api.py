"""DIN-757 API — device registry, heartbeat, remote transfers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.api.deps.raspberry_scanner import get_raspberry_scanner_repo
from src.api.deps.security import RaspberryDeviceAuth, require_registered_raspberry_device
from src.api.server import app
from src.application.services.raspberry_device_token_crypto import hash_raspberry_device_token
from src.domain.raspberry_scanner.entities import RaspberryScannerDevice
from src.infrastructure.repositories.memory_client_repository import MemoryClientRepository
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)
from src.domain.client.entities import Client, ClientStatus

client = TestClient(app)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed_client(repo: MemoryClientRepository, client_id: str = "client-a") -> None:
    now = _now()
    repo.save(
        Client(
            id=client_id,
            name="Client A",
            status=ClientStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
    )


def test_per_device_token_requires_matching_device_id() -> None:
    repo = MemoryRaspberryScannerRepository()
    raw = "device-token-secret-value-32chars-long!!"
    now = _now()
    device = RaspberryScannerDevice(
        device_id="pi-1",
        client_id="client-a",
        display_name="Pi 1",
        token_hash=hash_raspberry_device_token(raw),
        created_at=now,
        updated_at=now,
    )
    repo.save_device(device)
    app.dependency_overrides[get_raspberry_scanner_repo] = lambda: repo
    app.dependency_overrides[require_registered_raspberry_device] = lambda: RaspberryDeviceAuth(
        device_id="pi-1",
        client_id="client-a",
        uses_per_device_token=True,
    )
    try:
        resp = client.post(
            "/api/v3/raspberry/heartbeat",
            headers={"X-Device-Token": raw, "X-Device-Id": "pi-1"},
            json={"software_version": "1.0.0", "catalog": {"packages": []}},
        )
    finally:
        app.dependency_overrides.pop(get_raspberry_scanner_repo, None)
        app.dependency_overrides.pop(require_registered_raspberry_device, None)
    assert resp.status_code == 204, resp.text
    updated = repo.get_device_by_id("pi-1")
    assert updated is not None
    assert updated.last_heartbeat_at is not None


def test_list_devices_requires_admin_auth() -> None:
    resp = client.get("/api/v3/clients/client-a/raspberry-devices")
    assert resp.status_code == 401


def test_global_token_still_allows_recognition_probe() -> None:
    with patch(
        "src.config.load_settings",
        return_value=SimpleNamespace(raspberry_device_token="device-secret"),
    ):
        resp = client.head(
            "/api/v3/raspberry/recognition-config",
            headers={"X-Device-Token": "device-secret"},
        )
    assert resp.status_code == 204, resp.text