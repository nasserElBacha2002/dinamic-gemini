"""Real HTTP flows for label portal principal (DIN-563 H12/H10)."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from passlib.context import CryptContext

import src.config as config_module
from src.api.server import app
from src.application.services.observability_access import ROLE_LABEL_OPERATOR
from src.auth.security import create_access_token, verify_password
from src.config import reload_settings

_PWD_CONTEXT = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
_PORTAL_USER = "labelportal"
_PORTAL_PW = "label-portal-secret"
_CLIENT_ID = "client-labels-1"


@pytest.fixture(autouse=True)
def _portal_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config_module, "_load_dotenv_files", lambda for_reload=False: None)
    monkeypatch.setenv("SQLSERVER_ENABLED", "false")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", _PWD_CONTEXT.hash("correct-password"))
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "t" * 40)
    monkeypatch.setenv("AUTH_TOKEN_EXPIRES_MINUTES", "5")
    monkeypatch.setenv("AUTH_LABELS_PORTAL_USERNAME", _PORTAL_USER)
    monkeypatch.setenv("AUTH_LABELS_PORTAL_PASSWORD_HASH", _PWD_CONTEXT.hash(_PORTAL_PW))
    monkeypatch.setenv("AUTH_LABELS_PORTAL_CLIENT_ID", _CLIENT_ID)
    reload_settings()
    yield


def _seed_client() -> None:
    from src.domain.client.entities import Client, ClientStatus
    from src.runtime.app_container import get_app_container

    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    client = Client(
        id=_CLIENT_ID,
        name="Labels Client",
        status=ClientStatus.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    repo = get_app_container().get_client_repo()
    existing = repo.get_by_id(_CLIENT_ID)
    if existing is None:
        repo.save(client)


def test_labels_portal_login_and_me() -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    assert login.status_code == 200
    body = login.json()
    assert body.get("user", {}).get("role") == ROLE_LABEL_OPERATOR
    token = body["access_token"]
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    me_body = me.json()
    assert me_body.get("client_id") == _CLIENT_ID
    assert me_body.get("id") == "labels_portal"


def test_labels_portal_can_mint_own_client() -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    token = login.json()["access_token"]
    mint = client.post(
        f"/api/v3/clients/{_CLIENT_ID}/product-labels",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "mint-http-1"},
        json={"internal_code": "SKU9", "quantity": 3, "count": 1},
    )
    assert mint.status_code == 201
    items = mint.json().get("items") or []
    assert len(items) == 1
    assert items[0]["payload"].startswith("D1|")


def test_labels_portal_cross_client_forbidden() -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    token = login.json()["access_token"]
    other = client.get(
        "/api/v3/clients/other-tenant",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert other.status_code == 403


def test_reader_role_cannot_mint_without_capability() -> None:
    _seed_client()
    client = TestClient(app)
    token = create_access_token(
        "admin",
        username="reader",
        role="reader",
        secret=os.environ["AUTH_TOKEN_SECRET"],
        expires_minutes=30,
    )
    mint = client.post(
        f"/api/v3/clients/{_CLIENT_ID}/product-labels",
        headers={"Authorization": f"Bearer {token}"},
        json={"internal_code": "X", "quantity": 1, "count": 1},
    )
    assert mint.status_code == 403


def test_portal_refresh_revoked_when_env_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    refresh_token = login.json()["refresh_token"]
    monkeypatch.setenv("AUTH_LABELS_PORTAL_CLIENT_ID", "")
    reload_settings()
    refresh = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh.status_code == 401


def test_stale_refresh_token_after_client_change(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    refresh_token = login.json()["refresh_token"]
    monkeypatch.setenv("AUTH_LABELS_PORTAL_CLIENT_ID", "other-client-id")
    reload_settings()
    refresh = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh.status_code == 401


def test_stale_refresh_token_after_username_change(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    refresh_token = login.json()["refresh_token"]
    monkeypatch.setenv("AUTH_LABELS_PORTAL_USERNAME", "renamed-operator")
    reload_settings()
    refresh = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh.status_code == 401


def test_stale_refresh_token_after_password_change(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    refresh_token = login.json()["refresh_token"]
    monkeypatch.setenv("AUTH_LABELS_PORTAL_PASSWORD_HASH", _PWD_CONTEXT.hash("new-password"))
    reload_settings()
    refresh = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh.status_code == 401


def test_stale_access_token_after_password_change(monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_client()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": _PORTAL_USER, "password": _PORTAL_PW})
    old_token = login.json()["access_token"]
    monkeypatch.setenv("AUTH_LABELS_PORTAL_PASSWORD_HASH", _PWD_CONTEXT.hash("new-password"))
    reload_settings()
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {old_token}"})
    assert me.status_code == 401


def test_username_collision_blocks_portal_login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_LABELS_PORTAL_USERNAME", "admin")
    reload_settings()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": "admin", "password": "correct-password"})
    assert login.status_code == 200
    assert login.json().get("role") != ROLE_LABEL_OPERATOR