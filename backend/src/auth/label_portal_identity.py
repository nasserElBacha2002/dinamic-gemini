"""Principal id conventions and JWT validation for DB-backed label portal users."""

from __future__ import annotations

from fastapi import status

from src.application.ports.label_portal_repositories import (
    LabelPortalAccountRepository,
    LabelPortalUserRepository,
)
from src.auth.errors import AuthHttpError
from src.auth.schemas import AuthError, AuthUser

LABEL_PORTAL_USER_ID_PREFIX = "lpu:"


def is_label_portal_db_user_id(principal_id: str | None) -> bool:
    return (principal_id or "").startswith(LABEL_PORTAL_USER_ID_PREFIX)


def label_portal_user_row_id(principal_id: str) -> str:
    return principal_id[len(LABEL_PORTAL_USER_ID_PREFIX) :].strip()


def principal_id_for_label_portal_user(user_id: str) -> str:
    uid = (user_id or "").strip()
    if not uid:
        raise ValueError("user_id required")
    return f"{LABEL_PORTAL_USER_ID_PREFIX}{uid}"


def ensure_label_portal_db_user_active(
    user: AuthUser,
    *,
    token_auth_version: int | None,
    user_repo: LabelPortalUserRepository,
    account_repo: LabelPortalAccountRepository,
) -> None:
    if not is_label_portal_db_user_id(user.id):
        return
    if token_auth_version is None:
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    row_id = label_portal_user_row_id(user.id)
    record = user_repo.get_by_id(row_id)
    if record is None or not record.is_active:
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    if record.auth_version != token_auth_version:
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    bound_account = (user.client_id or "").strip()
    if not bound_account or bound_account != record.account_id:
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
    account = account_repo.get_by_id(record.account_id)
    if account is None or not account.is_active:
        raise AuthHttpError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error=AuthError(code="UNAUTHORIZED", message="Authentication required."),
        )
