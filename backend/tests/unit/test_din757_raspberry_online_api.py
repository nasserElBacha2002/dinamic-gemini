"""DIN-757 API — device registry, heartbeat, remote transfers (real device auth)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.api.deps.raspberry_scanner import get_raspberry_scanner_repo
from src.api.server import app
from src.application.services.raspberry_device_token_crypto import hash_raspberry_device_token
from src.domain.raspberry_scanner.entities import RaspberryScannerDevice
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)

client = TestClient(app)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed_device(
    repo: MemoryRaspberryScannerRepository,
    *,
    device_id: str = "pi-1",
    client_id: str = "client-a",
    raw_token: str = "device-token-secret-value-32chars-long!!",
    revoked: bool = False,
) -> str:
    now = _now()
    revoked_at = now if revoked else None
    device = RaspberryScannerDevice(
        device_id=device_id,
        client_id=client_id,
        display_name="Pi 1",
        token_hash=hash_raspberry_device_token(raw_token),
        created_at=now,
        updated_at=now,
        revoked_at=revoked_at,
    )
    repo.save_device(device)
    return raw_token


@pytest.fixture
def raspberry_repo(monkeypatch: pytest.MonkeyPatch) -> MemoryRaspberryScannerRepository:
    repo = MemoryRaspberryScannerRepository()
    container = SimpleNamespace(get_raspberry_scanner_repo=lambda: repo)
    monkeypatch.setattr("src.runtime.app_container.get_app_container", lambda: container)
    app.dependency_overrides[get_raspberry_scanner_repo] = lambda: repo
    yield repo
    app.dependency_overrides.pop(get_raspberry_scanner_repo, None)


def test_per_device_heartbeat_updates_last_seen(raspberry_repo: MemoryRaspberryScannerRepository) -> None:
    raw = _seed_device(raspberry_repo)
    resp = client.post(
        "/api/v3/raspberry/heartbeat",
        headers={"X-Device-Token": raw, "X-Device-Id": "pi-1"},
        json={"software_version": "1.0.0", "catalog": {"client_id": "client-a", "packages": []}},
    )
    assert resp.status_code == 204, resp.text
    updated = raspberry_repo.get_device_by_id("pi-1")
    assert updated is not None
    assert updated.last_heartbeat_at is not None


def test_global_token_rejected_on_online_heartbeat(
    raspberry_repo: MemoryRaspberryScannerRepository,
) -> None:
    with patch(
        "src.config.load_settings",
        return_value=SimpleNamespace(raspberry_device_token="legacy-global-token"),
    ):
        resp = client.post(
            "/api/v3/raspberry/heartbeat",
            headers={"X-Device-Token": "legacy-global-token", "X-Device-Id": "pi-legacy"},
            json={"software_version": "1.0.0", "catalog": {"packages": []}},
        )
    assert resp.status_code == 401, resp.text


def test_revoked_per_device_token_rejected(raspberry_repo: MemoryRaspberryScannerRepository) -> None:
    raw = _seed_device(raspberry_repo, revoked=True)
    resp = client.post(
        "/api/v3/raspberry/heartbeat",
        headers={"X-Device-Token": raw, "X-Device-Id": "pi-1"},
        json={"software_version": "1.0.0", "catalog": {"client_id": "client-a", "packages": []}},
    )
    assert resp.status_code == 401, resp.text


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
