"""Authentication-adjacent FastAPI request guards and access providers."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Query, status

from src.application.dto.access_principal import AccessPrincipal
from src.application.ports.repositories import (
    AisleRepository,
    ClientRepository,
    InventoryRepository,
)
from src.application.services.access_principal_factory import access_principal_from_auth_user
from src.application.services.inventory_access_policy import InventoryAccessPolicy
from src.auth.dependencies import get_current_admin
from src.auth.schemas import AuthUser
from src.runtime.v3_deps import (
    get_aisle_repo,
    get_capture_session_repo,
    get_client_repo,
    get_inventory_repo,
)


def require_inventory_client_scope(
    inventory_id: str,
    inventory_repo: InventoryRepository = Depends(get_inventory_repo),
    user: AuthUser = Depends(get_current_admin),
) -> AccessPrincipal:
    """FastAPI dependency: enforce actor→client→inventory; return AccessPrincipal.

    Raised as a **dependency** (before the route body runs), so failures here are not
    caught by a route's own ``try/except reraise_if_mapped``. Map them explicitly —
    otherwise an unmapped ``InventoryNotFoundError`` raised during dependency resolution
    escapes FastAPI's registered exception handlers and surfaces as a 500, not the
    intended 404 (verified: ``ServerErrorMiddleware`` sits outside ``ExceptionMiddleware``,
    so only ``StructuredApiHttpError``/``HTTPException`` raised here become the documented
    client-facing status).
    """
    from src.api.errors import reraise_if_mapped

    principal = access_principal_from_auth_user(user)
    try:
        InventoryAccessPolicy(inventory_repo).require_inventory(inventory_id, principal)
    except Exception as e:
        reraise_if_mapped(e)
        raise
    return principal


def require_inventory_client_scope_for_local_package(
    inventory_id: str,
    provisional_client_id: str | None = Query(
        default=None,
        min_length=1,
        description=(
            "Manifest client_id when importing a provisional inventory that is not in Gemini yet."
        ),
    ),
    inventory_repo: InventoryRepository = Depends(get_inventory_repo),
    client_repo: ClientRepository = Depends(get_client_repo),
    user: AuthUser = Depends(get_current_admin),
) -> AccessPrincipal:
    """Allow package staging when the path inventory_id is provisional (not persisted yet)."""
    from src.api.errors import reraise_if_mapped
    from src.application.services.client_access_policy import ClientAccessPolicy

    principal = access_principal_from_auth_user(user)
    if inventory_repo.get_by_id(inventory_id) is not None:
        try:
            InventoryAccessPolicy(inventory_repo).require_inventory(inventory_id, principal)
        except Exception as e:
            reraise_if_mapped(e)
            raise
        return principal
    scoped_client = (provisional_client_id or "").strip()
    if not scoped_client:
        try:
            InventoryAccessPolicy(inventory_repo).require_inventory(inventory_id, principal)
        except Exception as e:
            reraise_if_mapped(e)
            raise
        return principal
    try:
        ClientAccessPolicy(client_repo).require_client(scoped_client, principal)
    except Exception as e:
        reraise_if_mapped(e)
        raise
    return principal


def require_client_scope(
    client_id: str,
    client_repo: ClientRepository = Depends(get_client_repo),
    user: AuthUser = Depends(get_current_admin),
) -> AccessPrincipal:
    """FastAPI dependency: enforce actor→client; return AccessPrincipal (404 cross-tenant)."""
    from src.api.errors import reraise_if_mapped
    from src.application.services.client_access_policy import ClientAccessPolicy

    principal = access_principal_from_auth_user(user)
    try:
        ClientAccessPolicy(client_repo).require_client(client_id, principal)
    except Exception as e:
        reraise_if_mapped(e)
        raise
    return principal


def require_raspberry_offline_export_scope(
    client_id: str | None = Query(
        default=None,
        min_length=1,
        description="Optional client scope; omit to include all active clients.",
    ),
    user: AuthUser = Depends(get_current_admin),
    client_repo: ClientRepository = Depends(get_client_repo),
) -> str | None:
    """Enforce platform or client scope for Raspberry offline package export."""
    from src.api.errors import reraise_if_mapped
    from src.application.services.client_access_policy import ClientAccessPolicy

    principal = access_principal_from_auth_user(user)
    policy = ClientAccessPolicy(client_repo)
    scoped_client = client_id.strip() if client_id else None
    try:
        if scoped_client:
            policy.require_client(scoped_client, principal)
        else:
            policy.require_platform(
                principal,
                operation="export_raspberry_offline_package",
            )
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return scoped_client


@dataclass(frozen=True)
class RaspberryDeviceAuth:
    """Resolved device identity after X-Device-Token validation (DIN-757)."""

    device_id: str | None
    client_id: str | None
    uses_per_device_token: bool


def _unauthorized_device() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Raspberry device authentication is not configured or missing",
        headers={"WWW-Authenticate": "Device-Token"},
    )


def _invalid_device_token() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid Raspberry device token",
        headers={"WWW-Authenticate": "Device-Token"},
    )


def _optional_header_value(value: str | None) -> str | None:
    """Normalize FastAPI Header defaults when a dependency is invoked directly in tests."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def resolve_raspberry_device_auth(
    *,
    x_device_token: str | None,
    x_device_id: str | None = None,
) -> RaspberryDeviceAuth:
    from src.application.services.raspberry_device_token_crypto import (
        hash_raspberry_device_token,
    )
    from src.config import load_settings
    from src.runtime.app_container import get_app_container

    token = _optional_header_value(x_device_token)
    if not token:
        raise _unauthorized_device()
    device_id_hdr = _optional_header_value(x_device_id)
    repo = get_app_container().get_raspberry_scanner_repo()
    hashed = hash_raspberry_device_token(token)
    by_hash = repo.get_device_by_token_hash(hashed)
    if by_hash is not None:
        if by_hash.is_revoked:
            raise _invalid_device_token()
        if device_id_hdr and device_id_hdr != by_hash.device_id:
            raise _invalid_device_token()
        resolved_id = device_id_hdr or by_hash.device_id
        return RaspberryDeviceAuth(
            device_id=resolved_id,
            client_id=by_hash.client_id,
            uses_per_device_token=True,
        )
    expected_token = (load_settings().raspberry_device_token or "").strip()
    if not expected_token:
        raise _unauthorized_device()
    if not secrets.compare_digest(token.encode("utf-8"), expected_token.encode("utf-8")):
        raise _invalid_device_token()
    return RaspberryDeviceAuth(
        device_id=device_id_hdr,
        client_id=None,
        uses_per_device_token=False,
    )


def require_raspberry_device_token(
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
) -> RaspberryDeviceAuth:
    """Legacy Raspberry device routes (recognition-config, inventories, …)."""
    auth = resolve_raspberry_device_auth(
        x_device_token=x_device_token,
        x_device_id=x_device_id,
    )
    if not auth.uses_per_device_token:
        return auth
    if not auth.device_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-Device-Id is required for per-device Raspberry legacy operations",
            headers={"WWW-Authenticate": "Device-Token"},
        )
    from src.runtime.app_container import get_app_container

    device = get_app_container().get_raspberry_scanner_repo().get_device_by_id(
        auth.device_id
    )
    if device is None or device.is_revoked:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Raspberry device is not registered or was revoked",
            headers={"WWW-Authenticate": "Device-Token"},
        )
    return RaspberryDeviceAuth(
        device_id=device.device_id,
        client_id=device.client_id,
        uses_per_device_token=True,
    )


def enforce_raspberry_legacy_client_scope(
    auth: RaspberryDeviceAuth,
    requested_client_id: str,
) -> None:
    """Per-device tokens may only access their owning client (404 to avoid enumeration)."""
    if not auth.uses_per_device_token:
        return
    wanted = requested_client_id.strip()
    device_client = (auth.client_id or "").strip()
    if not device_client or device_client != wanted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="not found",
        )


def require_registered_raspberry_device(
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
) -> RaspberryDeviceAuth:
    auth = resolve_raspberry_device_auth(
        x_device_token=x_device_token,
        x_device_id=x_device_id,
    )
    if not auth.uses_per_device_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A per-device token is required for this operation",
            headers={"WWW-Authenticate": "Device-Token"},
        )
    if not auth.device_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-Device-Id is required for registered Raspberry device operations",
            headers={"WWW-Authenticate": "Device-Token"},
        )
    from src.runtime.app_container import get_app_container

    device = get_app_container().get_raspberry_scanner_repo().get_device_by_id(
        auth.device_id
    )
    if device is None or device.is_revoked:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Raspberry device is not registered or was revoked",
            headers={"WWW-Authenticate": "Device-Token"},
        )
    return RaspberryDeviceAuth(
        device_id=device.device_id,
        client_id=device.client_id,
        uses_per_device_token=auth.uses_per_device_token,
    )


require_per_device_registered_raspberry_device = require_registered_raspberry_device


def get_access_principal(
    user: AuthUser = Depends(get_current_admin),
) -> AccessPrincipal:
    """FastAPI dependency: AuthUser → AccessPrincipal (no inventory scope check)."""
    return access_principal_from_auth_user(user)


def get_inventory_access_policy(
    inventory_repo: InventoryRepository = Depends(get_inventory_repo),
    aisle_repo: AisleRepository = Depends(get_aisle_repo),
) -> InventoryAccessPolicy:
    return InventoryAccessPolicy(inventory_repo, aisle_repo=aisle_repo)


def get_capture_session_access_policy(
    inventory_repo: InventoryRepository = Depends(get_inventory_repo),
    aisle_repo: AisleRepository = Depends(get_aisle_repo),
    capture_session_repo=Depends(get_capture_session_repo),
) -> InventoryAccessPolicy:
    return InventoryAccessPolicy(
        inventory_repo,
        aisle_repo=aisle_repo,
        capture_session_repo=capture_session_repo,
    )


def require_capture_session_upload_scope(
    inventory_id: str,
    session_id: str,
    aisle_id: str | None = None,
    access_policy: InventoryAccessPolicy = Depends(get_capture_session_access_policy),
    user: AuthUser = Depends(get_current_admin),
) -> AccessPrincipal:
    """Validate inventory→session→aisle hierarchy before multipart staging spool.

    Runs as a **dependency**, ahead of ``files: File(...)`` in the route signature, so a
    denial here means Starlette/FastAPI never invokes the route body's own upload-spool
    call. Domain errors (``InventoryNotFoundError`` / ``CaptureSessionNotFoundError`` /
    ``AisleNotFoundError`` / ``CaptureSessionNotAcceptingUploadsError``) must be mapped to
    HTTP here explicitly: raised unmapped from a dependency, they bypass every route's
    ``try/except reraise_if_mapped`` and reach only the global ``Exception`` handler,
    which is wired to Starlette's outer ``ServerErrorMiddleware`` — producing a 500
    instead of the documented 404/409, even though the security check itself ran correctly.
    """
    from src.api.errors import reraise_if_mapped

    principal = access_principal_from_auth_user(user)
    try:
        access_policy.require_capture_session_for_staging_upload(
            inventory_id=inventory_id,
            session_id=session_id,
            principal=principal,
            aisle_id=aisle_id,
        )
    except Exception as e:
        reraise_if_mapped(e)
        raise
    return principal
