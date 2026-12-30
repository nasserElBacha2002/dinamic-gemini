"""HTTP contract for Raspberry recognition-config availability probes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from src.api.dependencies import (
    get_raspberry_recognition_config_use_case,
    require_raspberry_device_token,
)
from src.api.deps.security import RaspberryDeviceAuth
from src.api.server import app

client = TestClient(app)


def _legacy_global_device_auth() -> RaspberryDeviceAuth:
    return RaspberryDeviceAuth(
        device_id=None,
        client_id=None,
        uses_per_device_token=False,
    )


def test_recognition_config_head_requires_device_token() -> None:
    with patch(
        "src.config.load_settings",
        return_value=SimpleNamespace(raspberry_device_token="device-secret"),
    ):
        resp = client.head("/api/v3/raspberry/recognition-config")
    assert resp.status_code == 401


def test_recognition_config_head_rejects_invalid_token() -> None:
    with patch(
        "src.config.load_settings",
        return_value=SimpleNamespace(raspberry_device_token="device-secret"),
    ):
        resp = client.head(
            "/api/v3/raspberry/recognition-config",
            headers={"X-Device-Token": "wrong"},
        )
    assert resp.status_code == 401


def test_recognition_config_head_accepts_valid_token_without_bundle() -> None:
    use_case = MagicMock()
    use_case.execute.side_effect = AssertionError("bundle must not load on HEAD")
    app.dependency_overrides[require_raspberry_device_token] = _legacy_global_device_auth
    app.dependency_overrides[get_raspberry_recognition_config_use_case] = lambda: use_case
    try:
        with patch(
            "src.config.load_settings",
            return_value=SimpleNamespace(raspberry_device_token="device-secret"),
        ):
            resp = client.head(
                "/api/v3/raspberry/recognition-config",
                headers={"X-Device-Token": "device-secret"},
            )
    finally:
        app.dependency_overrides.pop(require_raspberry_device_token, None)
        app.dependency_overrides.pop(get_raspberry_recognition_config_use_case, None)
    assert resp.status_code == 204
    use_case.execute.assert_not_called()


def test_recognition_config_get_still_returns_bundle() -> None:
    bundle = MagicMock()
    bundle.bundle_schema_version = 1
    bundle.generated_at = "2020-01-01T00:00:00Z"
    bundle.bundle_revision = "rev-1"
    bundle.clients = []
    use_case = MagicMock()
    use_case.execute.return_value = bundle
    app.dependency_overrides[require_raspberry_device_token] = _legacy_global_device_auth
    app.dependency_overrides[get_raspberry_recognition_config_use_case] = lambda: use_case
    try:
        resp = client.get("/api/v3/raspberry/recognition-config")
    finally:
        app.dependency_overrides.pop(require_raspberry_device_token, None)
        app.dependency_overrides.pop(get_raspberry_recognition_config_use_case, None)
    assert resp.status_code == 200
    use_case.execute.assert_called_once()
