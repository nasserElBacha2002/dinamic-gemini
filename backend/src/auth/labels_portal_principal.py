"""Env-backed label portal principal — fail-closed validation (DIN-563)."""

from __future__ import annotations

from hashlib import sha256

from src.application.services.observability_access import ROLE_LABEL_OPERATOR, normalize_role
from src.auth.config import AuthSettings
from src.auth.errors import AuthHttpError
from src.auth.schemas import AuthError, AuthUser

_LABELS_PORTAL_PRINCIPAL_ID = "labels_portal"


def labels_portal_configuration_rev(settings: AuthSettings) -> str:
    """Stable revision for portal env tuple — invalidated on password/client/username change."""
    raw = "|".join(
        [
            (settings.labels_portal_username or "").strip(),
            (settings.labels_portal_password_hash or "").strip(),
            (settings.labels_portal_client_id or "").strip(),
        ]
    )
    return sha256(raw.encode("utf-8")).hexdigest()[:32]


def labels_portal_env_configured(settings: AuthSettings) -> bool:
    username = (settings.labels_portal_username or "").strip()
    password_hash = (settings.labels_portal_password_hash or "").strip()
    client_id = (settings.labels_portal_client_id or "").strip()
    return bool(username and password_hash and client_id)


def labels_portal_username_conflicts(settings: AuthSettings) -> bool:
    """True when portal login name collides with built-in principals."""
    portal = (settings.labels_portal_username or "").strip()
    if not portal:
        return False
    admin = (settings.admin_username or "").strip()
    if portal.lower() == admin.lower():
        return True
    if portal == "Jairo":
        return True
    return False


def ensure_labels_portal_principal_active(
    user: AuthUser,
    settings: AuthSettings,
    *,
    token_labels_portal_rev: str | None = None,
) -> None:
    """Reject stale JWTs when portal principal was disabled or misconfigured."""
    if normalize_role(user.role) != ROLE_LABEL_OPERATOR:
        return
    if user.id != _LABELS_PORTAL_PRINCIPAL_ID:
        raise AuthHttpError(
            status_code=401,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    if not labels_portal_env_configured(settings):
        raise AuthHttpError(
            status_code=401,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    portal_user = (settings.labels_portal_username or "").strip()
    portal_client = (settings.labels_portal_client_id or "").strip()
    if user.username != portal_user or (user.client_id or "").strip() != portal_client:
        raise AuthHttpError(
            status_code=401,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    expected_rev = labels_portal_configuration_rev(settings)
    if (token_labels_portal_rev or "").strip() != expected_rev:
        raise AuthHttpError(
            status_code=401,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )


__all__ = [
    "ensure_labels_portal_principal_active",
    "labels_portal_configuration_rev",
    "labels_portal_env_configured",
    "labels_portal_username_conflicts",
]
