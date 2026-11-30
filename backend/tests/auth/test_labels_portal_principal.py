"""Fail-closed validation for labels_portal principal (DIN-563 H5)."""

from __future__ import annotations

import pytest

from src.application.services.observability_access import ROLE_LABEL_OPERATOR
from src.auth.config import AuthSettings
from src.auth.errors import AuthHttpError
from src.auth.labels_portal_principal import (
    ensure_labels_portal_principal_active,
    labels_portal_configuration_rev,
    labels_portal_env_configured,
    labels_portal_username_conflicts,
)
from src.auth.schemas import AuthUser


def _settings(**kwargs: str) -> AuthSettings:
    base = {
        "admin_username": "admin",
        "admin_password_hash": "x",
        "jairo_password_hash": "",
        "token_secret": "t" * 40,
        "token_expires_minutes": 60,
        "refresh_token_expires_minutes": 1440,
        "labels_portal_username": "portal",
        "labels_portal_password_hash": "y",
        "labels_portal_client_id": "client-1",
    }
    base.update(kwargs)
    return AuthSettings(**base)


def test_env_configured_requires_triple() -> None:
    assert labels_portal_env_configured(_settings()) is True
    assert labels_portal_env_configured(_settings(labels_portal_client_id="")) is False


def test_username_conflict_with_admin() -> None:
    assert labels_portal_username_conflicts(_settings(labels_portal_username="admin")) is True


def test_stale_client_id_rejected() -> None:
    user = AuthUser(
        id="labels_portal",
        username="portal",
        role=ROLE_LABEL_OPERATOR,
        client_id="old-client",
    )
    with pytest.raises(AuthHttpError) as exc:
        ensure_labels_portal_principal_active(
            user, _settings(), token_labels_portal_rev=labels_portal_configuration_rev(_settings())
        )
    assert exc.value.status_code == 401


def test_non_portal_label_operator_principal_id_rejected() -> None:
    user = AuthUser(
        id="other",
        username="portal",
        role=ROLE_LABEL_OPERATOR,
        client_id="client-1",
    )
    with pytest.raises(AuthHttpError):
        ensure_labels_portal_principal_active(
            user, _settings(), token_labels_portal_rev=labels_portal_configuration_rev(_settings())
        )
