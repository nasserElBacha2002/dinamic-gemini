"""DIN-757 security — revoke isolation, per-device auth, heartbeat vs revoke."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.api.server import app
from src.application.services.raspberry_device_token_crypto import hash_raspberry_device_token
from src.auth.dependencies import get_current_admin
from src.auth.schemas import AuthUser
from src.domain.raspberry_scanner.entities import RaspberryScannerDevice
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)
from src.runtime.app_container import get_app_container

client = TestClient(app)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _admin() -> AuthUser:
    return AuthUser(id="admin-1", username="admin", roles=["admin"])


def _seed_device(
    repo: MemoryRaspberryScannerRepository,
    *,
    device_id: str,
    client_id: str,
    raw_token: str,
) -> None:
    now = _now()
    repo.save_device(
        RaspberryScannerDevice(
            device_id=device_id,
            client_id=client_id,
            display_name=device_id,
            token_hash=hash_raspberry_device_token(raw_token),
            created_at=now,
            updated_at=now,
        )
    )


def test_revoke_other_client_does_not_mutate_device() -> None:
    repo = MemoryRaspberryScannerRepository()
    token_b = "client-b-device-token-32-characters!!"
    _seed_device(repo, device_id="pi-b", client_id="client-b", raw_token=token_b)
    before = repo.get_device_by_id("pi-b")
    assert before is not None and before.revoked_at is None

    container = get_app_container()
    app.dependency_overrides[get_current_admin] = _admin
    with patch.object(container, "get_raspberry_scanner_repo", lambda: repo):
        try:
            resp = client.post(
                "/api/v3/clients/client-a/raspberry-devices/pi-b/revoke",
            )
        finally:
            app.dependency_overrides.pop(get_current_admin, None)

    assert resp.status_code == 404, resp.text
    after = repo.get_device_by_id("pi-b")
    assert after is not None
    assert after.revoked_at is None
    assert after.token_hash == before.token_hash


def test_global_token_rejected_for_heartbeat() -> None:
    repo = MemoryRaspberryScannerRepository()
    global_token = "legacy-global-device-shared-secret"
    _seed_device(repo, device_id="pi-1", client_id="client-a", raw_token="unused-per-device-token-32chars!!")
    container = get_app_container()
    with patch.object(container, "get_raspberry_scanner_repo", lambda: repo), patch(
        "src.config.load_settings",
        return_value=SimpleNamespace(raspberry_device_token=global_token),
    ):
        resp = client.post(
            "/api/v3/raspberry/heartbeat",
            headers={"X-Device-Token": global_token, "X-Device-Id": "pi-1"},
            json={"software_version": "1.0.0", "catalog": {"packages": []}},
        )
    assert resp.status_code == 401, resp.text


def test_per_device_token_heartbeat_updates_device() -> None:
    repo = MemoryRaspberryScannerRepository()
    raw = "per-device-token-secret-value-32!!!"
    _seed_device(repo, device_id="pi-1", client_id="client-a", raw_token=raw)
    container = get_app_container()
    with patch.object(container, "get_raspberry_scanner_repo", lambda: repo):
        resp = client.post(
            "/api/v3/raspberry/heartbeat",
            headers={"X-Device-Token": raw, "X-Device-Id": "pi-1"},
            json={"software_version": "2.0.0", "catalog": {"packages": []}},
        )
    assert resp.status_code == 204, resp.text
    updated = repo.get_device_by_id("pi-1")
    assert updated is not None
    assert updated.last_heartbeat_at is not None
    assert updated.software_version == "2.0.0"


def test_revoked_per_device_token_rejected() -> None:
    repo = MemoryRaspberryScannerRepository()
    raw = "revoked-device-token-value-32-chars!!!!"
    now = _now()
    repo.save_device(
        RaspberryScannerDevice(
            device_id="pi-1",
            client_id="client-a",
            display_name="Pi",
            token_hash=hash_raspberry_device_token(raw),
            created_at=now,
            updated_at=now,
            revoked_at=now,
        )
    )
    container = get_app_container()
    with patch.object(container, "get_raspberry_scanner_repo", lambda: repo):
        resp = client.post(
            "/api/v3/raspberry/heartbeat",
            headers={"X-Device-Token": raw, "X-Device-Id": "pi-1"},
            json={"software_version": "1.0.0", "catalog": {}},
        )
    assert resp.status_code == 401, resp.text
