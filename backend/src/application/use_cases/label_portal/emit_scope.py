"""Emit scope for label portal accounts (not Conteo clients)."""

from __future__ import annotations

from src.application.dto.access_principal import AccessPrincipal
from src.application.errors import ClientNotFoundError
from src.application.ports.label_portal_repositories import LabelPortalAccountRepository
from src.auth.label_portal_identity import is_label_portal_db_user_id


def require_label_portal_emit_scope(
    *,
    account_id: str,
    principal: AccessPrincipal,
    account_repo: LabelPortalAccountRepository,
) -> str:
    if not is_label_portal_db_user_id(principal.actor_id):
        raise ClientNotFoundError(f"Client not found: {account_id}")
    aid = (account_id or "").strip()
    account = account_repo.get_by_id(aid)
    if account is None or not account.is_active:
        raise ClientNotFoundError(f"Client not found: {aid}")
    bound = (principal.client_id or "").strip()
    if bound != aid:
        raise ClientNotFoundError(f"Client not found: {aid}")
    return aid


def principal_uses_label_portal_emit_scope(principal: AccessPrincipal) -> bool:
    return is_label_portal_db_user_id(principal.actor_id)
