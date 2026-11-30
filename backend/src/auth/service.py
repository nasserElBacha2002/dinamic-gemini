"""
Auth service layer for v3.2.1 minimal administrative authentication.

Provisioning policy (temporary second user):
- The primary administrator (``ADMIN_USERNAME`` + ``ADMIN_PASSWORD_HASH``) must always be
  configured for any login to succeed, including the optional env user **Jairo**.
- ``AUTH_JAIRO_PASSWORD_HASH`` is optional; when absent/empty, Jairo is disabled.
- This is not multi-user product support: no registration, no DB users, no RBAC.

implements:
- admin credential validation (primary env admin + optional temporary \"Jairo\" operator)
- login response building (token + principal)
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Optional
from uuid import uuid4

from fastapi import status

from src.application.services.observability_access import ROLE_LABEL_OPERATOR
from src.auth.config import AuthSettings, get_auth_settings
from src.auth.errors import AuthHttpError
from src.auth.label_portal_identity import (
    is_label_portal_db_user_id,
    label_portal_user_row_id,
    principal_id_for_label_portal_user,
)
from src.auth.labels_portal_principal import (
    labels_portal_configuration_rev,
    labels_portal_env_configured,
    labels_portal_username_conflicts,
)
from src.auth.schemas import AuthError, AuthUser, LoginRequest, LoginResponse
from src.auth.security import create_access_token, verify_password

# Temporary second operator (env-provisioned hash only; no registration flow).
_JAIRO_LOGIN_USERNAME = "Jairo"
_JAIRO_PRINCIPAL_ID = "jairo"
_LABELS_PORTAL_PRINCIPAL_ID = "labels_portal"


def _primary_admin_credentials_configured(s: AuthSettings) -> bool:
    """True when primary admin username and password hash are both non-empty (trimmed)."""
    return bool(s.admin_username and s.admin_password_hash)


@dataclass(frozen=True)
class AuthContext:
    """Lightweight container for auth settings and clocks/services."""

    settings: AuthSettings


def get_auth_context() -> AuthContext:
    """Factory used by dependencies to build an AuthContext."""

    return AuthContext(settings=get_auth_settings())


@dataclass
class RefreshTokenRecord:
    """In-memory refresh token record per authenticated principal (v3.2.3.E6).

    This is intentionally simple and process-local; it can be replaced by a
    repository-backed implementation in a later phase without changing the
    public auth contracts.
    """

    id: str
    user_id: str
    token_hash: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    replaced_by_token_id: str | None = None
    labels_portal_rev: str | None = None
    portal_auth_version: int | None = None


_REFRESH_TOKENS: dict[str, RefreshTokenRecord] = {}
_REFRESH_TOKENS_BY_HASH: dict[str, str] = {}


def _now_utc() -> datetime:
    dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _hash_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def _issue_refresh_token(
    user_id: str,
    context: AuthContext,
    *,
    labels_portal_rev: str | None = None,
    portal_auth_version: int | None = None,
) -> tuple[str, RefreshTokenRecord]:
    """Create and persist a new refresh token for this principal (user_id = AuthUser.id)."""
    raw = uuid4().hex + uuid4().hex
    token_hash = _hash_token(raw)
    now = _now_utc()
    expires_at = now + timedelta(minutes=context.settings.refresh_token_expires_minutes)
    rec = RefreshTokenRecord(
        id=str(uuid4()),
        user_id=user_id,
        token_hash=token_hash,
        created_at=now,
        expires_at=expires_at,
        labels_portal_rev=(labels_portal_rev or "").strip() or None,
        portal_auth_version=portal_auth_version,
    )
    _REFRESH_TOKENS[rec.id] = rec
    _REFRESH_TOKENS_BY_HASH[token_hash] = rec.id
    return raw, rec


def _find_refresh_record(refresh_token: str) -> RefreshTokenRecord | None:
    if not refresh_token:
        return None
    token_hash = _hash_token(refresh_token)
    rec_id = _REFRESH_TOKENS_BY_HASH.get(token_hash)
    if not rec_id:
        return None
    return _REFRESH_TOKENS.get(rec_id)


def _revoke_token_record(
    rec: RefreshTokenRecord, *, replaced_by: RefreshTokenRecord | None = None
) -> None:
    now = _now_utc()
    rec.revoked_at = now
    if replaced_by is not None:
        rec.replaced_by_token_id = replaced_by.id


def _revoke_all_for_user(user_id: str) -> None:
    for rec in _REFRESH_TOKENS.values():
        if rec.user_id == user_id and rec.revoked_at is None:
            rec.revoked_at = _now_utc()


def _role_for_env_principal(*, client_id: str | None) -> str:
    """Env-backed principals: scoped client → company_admin; unbound → platform_admin."""
    if (client_id or "").strip():
        return "company_admin"
    return "platform_admin"


def authenticate_admin(command: LoginRequest, context: AuthContext) -> Optional[AuthUser]:
    """
    Validate administrator credentials and build the AuthUser principal.

    Returns AuthUser on success; None on invalid credentials.
    Does not log credentials and does not distinguish which field failed.
    """
    s = context.settings
    submitted_user = (command.username or "").strip()
    submitted_pw = command.password or ""

    if _primary_admin_credentials_configured(s):
        if submitted_user == s.admin_username and verify_password(
            submitted_pw, s.admin_password_hash
        ):
            client_id = (s.admin_client_id or "").strip() or None
            return AuthUser(
                id="admin",
                username=s.admin_username,
                role=_role_for_env_principal(client_id=client_id),
                client_id=client_id,
            )

    # Jairo is an add-on only: requires a fully configured primary admin (Policy A).
    if (
        _primary_admin_credentials_configured(s)
        and (s.jairo_password_hash or "").strip()
        and submitted_user == _JAIRO_LOGIN_USERNAME
        and verify_password(submitted_pw, s.jairo_password_hash)
    ):
        client_id = (s.jairo_client_id or "").strip() or None
        return AuthUser(
            id=_JAIRO_PRINCIPAL_ID,
            username=_JAIRO_LOGIN_USERNAME,
            role=_role_for_env_principal(client_id=client_id),
            client_id=client_id,
        )

    try:
        from src.runtime.app_container import get_app_container

        portal_user_repo = get_app_container().get_label_portal_user_repo()
        portal_account_repo = get_app_container().get_label_portal_account_repo()
        db_user = portal_user_repo.get_by_username(submitted_user)
        if (
            db_user is not None
            and db_user.is_active
            and verify_password(submitted_pw, db_user.password_hash)
        ):
            account = portal_account_repo.get_by_id(db_user.account_id)
            if account is not None and account.is_active:
                now = _now_utc()
                db_user.last_login_at = now
                db_user.updated_at = now
                portal_user_repo.save(db_user)
                return AuthUser(
                    id=principal_id_for_label_portal_user(db_user.id),
                    username=db_user.username,
                    role=ROLE_LABEL_OPERATOR,
                    client_id=db_user.account_id,
                    account_name=account.name,
                )
    except Exception:
        pass

    portal_user = (s.labels_portal_username or "").strip()
    portal_hash = (s.labels_portal_password_hash or "").strip()
    portal_client = (s.labels_portal_client_id or "").strip()
    if (
        _primary_admin_credentials_configured(s)
        and labels_portal_env_configured(s)
        and not labels_portal_username_conflicts(s)
        and submitted_user == portal_user
        and verify_password(submitted_pw, portal_hash)
    ):
        return AuthUser(
            id=_LABELS_PORTAL_PRINCIPAL_ID,
            username=portal_user,
            role=ROLE_LABEL_OPERATOR,
            client_id=portal_client,
        )

    return None


def _load_label_portal_db_user(principal_id: str) -> AuthUser | None:
    if not is_label_portal_db_user_id(principal_id):
        return None
    from src.runtime.app_container import get_app_container

    user_repo = get_app_container().get_label_portal_user_repo()
    account_repo = get_app_container().get_label_portal_account_repo()
    row = user_repo.get_by_id(label_portal_user_row_id(principal_id))
    if row is None or not row.is_active:
        return None
    account = account_repo.get_by_id(row.account_id)
    if account is None or not account.is_active:
        return None
    return AuthUser(
        id=principal_id,
        username=row.username,
        role=ROLE_LABEL_OPERATOR,
        client_id=row.account_id,
        account_name=account.name,
    )


def _portal_auth_version_for_principal(principal_id: str) -> int | None:
    if not is_label_portal_db_user_id(principal_id):
        return None
    from src.runtime.app_container import get_app_container

    row = get_app_container().get_label_portal_user_repo().get_by_id(
        label_portal_user_row_id(principal_id)
    )
    if row is None:
        return None
    return int(row.auth_version)


def _auth_user_from_principal_id(principal_id: str, context: AuthContext) -> AuthUser:
    """Rebuild AuthUser for refresh/logout flows from stored principal id."""
    s = context.settings
    if principal_id == _JAIRO_PRINCIPAL_ID:
        client_id = (s.jairo_client_id or "").strip() or None
        return AuthUser(
            id=_JAIRO_PRINCIPAL_ID,
            username=_JAIRO_LOGIN_USERNAME,
            role=_role_for_env_principal(client_id=client_id),
            client_id=client_id,
        )
    if is_label_portal_db_user_id(principal_id):
        db_user = _load_label_portal_db_user(principal_id)
        if db_user is None:
            raise AuthHttpError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
            )
        return db_user
    if principal_id == _LABELS_PORTAL_PRINCIPAL_ID:
        if not labels_portal_env_configured(s):
            raise AuthHttpError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
            )
        portal_user = (s.labels_portal_username or "").strip()
        portal_client = (s.labels_portal_client_id or "").strip()
        return AuthUser(
            id=_LABELS_PORTAL_PRINCIPAL_ID,
            username=portal_user,
            role=ROLE_LABEL_OPERATOR,
            client_id=portal_client,
        )
    client_id = (s.admin_client_id or "").strip() or None
    return AuthUser(
        id="admin",
        username=s.admin_username,
        role=_role_for_env_principal(client_id=client_id),
        client_id=client_id,
    )


def _issue_access_token_for_user(user: AuthUser, context: AuthContext) -> str:
    s = context.settings
    extra_claims: dict[str, str] | None = None
    if user.role == ROLE_LABEL_OPERATOR:
        if is_label_portal_db_user_id(user.id):
            ver = _portal_auth_version_for_principal(user.id)
            if ver is None:
                raise AuthHttpError(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
                )
            extra_claims = {"portal_auth_version": str(ver)}
        elif user.id == _LABELS_PORTAL_PRINCIPAL_ID:
            extra_claims = {"labels_portal_rev": labels_portal_configuration_rev(s)}
    return create_access_token(
        "admin",
        username=user.username,
        role=user.role,
        principal_id=user.id,
        client_id=user.client_id,
        secret=s.token_secret,
        expires_minutes=s.token_expires_minutes,
        extra_claims=extra_claims,
    )


def build_login_response(user: AuthUser, context: AuthContext) -> LoginResponse:
    """
    Build a LoginResponse for a successfully authenticated admin.

    Creates a signed bearer token and returns the stable LoginResponse DTO.
    """
    s = context.settings
    if not (s.token_secret or "").strip():
        raise AuthHttpError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error=AuthError(code="SERVER_ERROR", message="Auth is misconfigured."),
        )
    access_token = _issue_access_token_for_user(user, context)
    if is_label_portal_db_user_id(user.id):
        portal_ver = _portal_auth_version_for_principal(user.id)
        refresh_token, _ = _issue_refresh_token(
            user.id, context, portal_auth_version=portal_ver
        )
    else:
        portal_rev = (
            labels_portal_configuration_rev(s) if user.id == _LABELS_PORTAL_PRINCIPAL_ID else None
        )
        refresh_token, _ = _issue_refresh_token(user.id, context, labels_portal_rev=portal_rev)
    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=s.token_expires_minutes * 60,
        refresh_token=refresh_token,
        refresh_expires_in=s.refresh_token_expires_minutes * 60,
        user=user,
    )


def refresh_session(refresh_token: str, context: AuthContext) -> LoginResponse:
    """
    Validate and rotate a refresh token, returning a new LoginResponse payload.

    Old token becomes invalid; new refresh token is the only valid one for the session.
    Basic reuse protection: if a revoked/replaced token is seen again, revoke all tokens
    for the admin and fail the refresh.
    """
    s = context.settings
    if not (s.token_secret or "").strip():
        raise AuthHttpError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error=AuthError(code="SERVER_ERROR", message="Auth is misconfigured."),
        )
    rec = _find_refresh_record(refresh_token)
    now = _now_utc()
    if rec is None or rec.expires_at <= now:
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    if rec.revoked_at is not None or rec.replaced_by_token_id is not None:
        # Token reuse or already rotated; revoke entire chain for safety.
        _revoke_all_for_user(rec.user_id)
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )

    if is_label_portal_db_user_id(rec.user_id):
        current_ver = _portal_auth_version_for_principal(rec.user_id)
        if current_ver is None or current_ver != rec.portal_auth_version:
            _revoke_all_for_user(rec.user_id)
            raise AuthHttpError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
            )
        if _load_label_portal_db_user(rec.user_id) is None:
            _revoke_all_for_user(rec.user_id)
            raise AuthHttpError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
            )
    elif rec.user_id == _LABELS_PORTAL_PRINCIPAL_ID:
        if not labels_portal_env_configured(s):
            _revoke_all_for_user(rec.user_id)
            raise AuthHttpError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
            )
        current_rev = labels_portal_configuration_rev(s)
        stored_rev = (rec.labels_portal_rev or "").strip()
        if not stored_rev or stored_rev != current_rev:
            _revoke_all_for_user(rec.user_id)
            raise AuthHttpError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
            )

    # Rotate: revoke old record, issue new one.
    if is_label_portal_db_user_id(rec.user_id):
        portal_ver = _portal_auth_version_for_principal(rec.user_id)
        new_refresh_token, new_rec = _issue_refresh_token(
            rec.user_id, context, portal_auth_version=portal_ver
        )
    else:
        portal_rev = (
            labels_portal_configuration_rev(s) if rec.user_id == _LABELS_PORTAL_PRINCIPAL_ID else None
        )
        new_refresh_token, new_rec = _issue_refresh_token(
            rec.user_id, context, labels_portal_rev=portal_rev
        )
    _revoke_token_record(rec, replaced_by=new_rec)

    user = _auth_user_from_principal_id(rec.user_id, context)
    access_token = _issue_access_token_for_user(user, context)
    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=s.token_expires_minutes * 60,
        refresh_token=new_refresh_token,
        refresh_expires_in=s.refresh_token_expires_minutes * 60,
        user=user,
    )


def logout_session(refresh_token: str | None, context: AuthContext) -> None:
    """
    Revoke the supplied refresh token if present; no-op when token is missing/unknown.
    """
    if not refresh_token:
        return
    rec = _find_refresh_record(refresh_token)
    if rec is None:
        return
    _revoke_token_record(rec)
