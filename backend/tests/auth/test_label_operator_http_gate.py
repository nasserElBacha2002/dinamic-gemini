"""HTTP gate: label_operator principals are deny-by-default outside allowlist (DIN-563)."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from passlib.context import CryptContext

import src.config as config_module
from src.api.server import app
from src.application.services.observability_access import ROLE_LABEL_OPERATOR
from src.auth.label_operator_gate import is_path_allowed_for_label_operator
from src.auth.security import create_access_token
from src.config import reload_settings

_PWD_CONTEXT = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
_BOUND_CLIENT = "client-bound"


@pytest.fixture(autouse=True)
def _auth_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config_module, "_load_dotenv_files", lambda for_reload=False: None)
    monkeypatch.setenv("SQLSERVER_ENABLED", "false")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", _PWD_CONTEXT.hash("correct-password"))
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "t" * 40)
    monkeypatch.setenv("AUTH_TOKEN_EXPIRES_MINUTES", "5")
    monkeypatch.setenv("AUTH_LABELS_PORTAL_USERNAME", "labels")
    monkeypatch.setenv("AUTH_LABELS_PORTAL_PASSWORD_HASH", _PWD_CONTEXT.hash("portal"))
    monkeypatch.setenv("AUTH_LABELS_PORTAL_CLIENT_ID", _BOUND_CLIENT)
    reload_settings()
    yield


def _label_operator_token(*, client_id: str = _BOUND_CLIENT) -> str:
    from src.auth.config import get_auth_settings
    from src.auth.labels_portal_principal import labels_portal_configuration_rev

    settings = get_auth_settings()
    return create_access_token(
        "admin",
        username="labels",
        role=ROLE_LABEL_OPERATOR,
        principal_id="labels_portal",
        client_id=client_id,
        secret=os.environ["AUTH_TOKEN_SECRET"],
        expires_minutes=30,
        extra_claims={"labels_portal_rev": labels_portal_configuration_rev(settings)},
    )


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v3/clients"),
        ("GET", "/api/v3/inventories"),
        ("POST", "/api/v3/inventories"),
        ("GET", "/api/v3/inventories/inv-1"),
        ("GET", "/api/v3/inventories/inv-1/aisles/aisle-1/positions"),
        ("GET", "/api/v3/clients/other-client"),
        ("GET", "/api/v3/clients/other-client/suppliers"),
        ("POST", "/api/v3/clients/other-client/product-labels"),
        ("GET", "/api/v3/admin/ai-config"),
        ("GET", "/api/v3/clients/client-bound/images"),
    ],
)
def test_label_operator_denied_outside_allowlist(method: str, path: str) -> None:
    client = TestClient(app)
    token = _label_operator_token()
    response = client.request(method, path, headers=_auth_headers(token), json={} if method != "GET" else None)
    assert response.status_code == 403
    body = response.json()
    assert body.get("error", {}).get("code") == "FORBIDDEN"


def test_label_operator_allowed_auth_me() -> None:
    client = TestClient(app)
    token = _label_operator_token()
    response = client.get("/auth/me", headers=_auth_headers(token))
    assert response.status_code == 200


def test_label_operator_clients_list_denied_by_policy_helper() -> None:
    assert is_path_allowed_for_label_operator(
        "GET", "/api/v3/clients", bound_client_id=_BOUND_CLIENT
    ) is False


def test_administrator_not_gated_on_inventories() -> None:
    client = TestClient(app)
    token = create_access_token(
        "admin",
        username="admin",
        role="administrator",
        secret=os.environ["AUTH_TOKEN_SECRET"],
        expires_minutes=30,
    )
    response = client.get("/api/v3/inventories", headers=_auth_headers(token))
    assert response.status_code == 200
