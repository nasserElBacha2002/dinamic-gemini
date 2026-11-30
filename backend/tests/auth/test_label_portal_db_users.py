"""DB-backed label portal users — auth and mint (memory repos)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from passlib.context import CryptContext

import src.config as config_module
from src.api.server import app
from src.application.services.observability_access import ROLE_LABEL_OPERATOR
from src.application.use_cases.label_portal.manage_users import (
    CreateLabelPortalAccountCommand,
    CreateLabelPortalUserCommand,
    ManageLabelPortalUseCase,
)
from src.config import reload_settings
from src.runtime.app_container import get_app_container, reset_app_container_for_tests

_PWD = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


@pytest.fixture(autouse=True)
def _auth_env(monkeypatch: pytest.MonkeyPatch):
    reset_app_container_for_tests()
    monkeypatch.setattr(config_module, "_load_dotenv_files", lambda for_reload=False: None)
    monkeypatch.setenv("SQLSERVER_ENABLED", "false")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", _PWD.hash("admin-pass"))
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "t" * 40)
    reload_settings()
    yield
    reset_app_container_for_tests()


def _seed_portal_user() -> tuple[str, str, str]:
    container = get_app_container()
    clock = type("_C", (), {"now": lambda self: __import__("datetime").datetime.now(__import__("datetime").timezone.utc)})()
    uc = ManageLabelPortalUseCase(
        account_repo=container.get_label_portal_account_repo(),
        user_repo=container.get_label_portal_user_repo(),
        clock=clock,
    )
    account = uc.create_account(CreateLabelPortalAccountCommand(name="Depósito Norte"))
    user = uc.create_user(
        CreateLabelPortalUserCommand(
            account_id=account.id,
            username="operador.norte",
            password="portal-pass-1",
            full_name="Operador Norte",
            created_by="admin",
        )
    )
    return account.id, user.username, user.id


def test_portal_db_user_login_and_mint() -> None:
    account_id, username, _ = _seed_portal_user()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": username, "password": "portal-pass-1"})
    assert login.status_code == 200
    body = login.json()
    assert body["user"]["role"] == ROLE_LABEL_OPERATOR
    assert body["user"]["client_id"] == account_id
    assert body["user"]["id"].startswith("lpu:")
    token = body["access_token"]
    mint = client.post(
        "/api/v3/label-portal/product-labels",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "portal-mem-1"},
        json={"internal_code": "SKU-PORTAL", "quantity": 2, "count": 1},
    )
    assert mint.status_code == 201
    assert mint.json()["items"][0]["payload"].startswith("D1|")


def test_portal_user_cannot_list_conteo_clients() -> None:
    _, username, _ = _seed_portal_user()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": username, "password": "portal-pass-1"})
    token = login.json()["access_token"]
    denied = client.get("/api/v3/clients", headers={"Authorization": f"Bearer {token}"})
    assert denied.status_code == 403


def test_admin_can_list_portal_directory() -> None:
    _seed_portal_user()
    client = TestClient(app)
    admin = client.post("/auth/login", json={"username": "admin", "password": "admin-pass"})
    token = admin.json()["access_token"]
    directory = client.get(
        "/api/v3/admin/label-portal/directory",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert directory.status_code == 200
    assert len(directory.json().get("users") or []) >= 1


def test_disable_user_revokes_refresh() -> None:
    account_id, username, user_id = _seed_portal_user()
    client = TestClient(app)
    login = client.post("/auth/login", json={"username": username, "password": "portal-pass-1"})
    refresh_token = login.json()["refresh_token"]
    admin = client.post("/auth/login", json={"username": "admin", "password": "admin-pass"})
    admin_token = admin.json()["access_token"]
    patch = client.patch(
        f"/api/v3/admin/label-portal/users/{user_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": False, "full_name": "Operador Norte"},
    )
    assert patch.status_code == 200
    refresh = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh.status_code == 401
    assert account_id
