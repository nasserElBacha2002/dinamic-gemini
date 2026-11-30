"""Deny-by-default API surface for label_operator principals (DIN-563)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import cast

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from src.application.services.observability_access import ROLE_LABEL_OPERATOR, normalize_role
from src.auth.config import get_auth_settings
from src.auth.security import decode_access_token

logger = logging.getLogger(__name__)

_SKIP_PREFIXES = ("/docs", "/openapi.json", "/redoc")
_PUBLIC_EXACT = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("GET", "/metrics"),
}
_AUTH_EXACT = {
    ("POST", "/auth/login"),
    ("POST", "/auth/refresh"),
    ("GET", "/auth/me"),
    ("POST", "/auth/logout"),
}

_RE_CLIENT_DETAIL = re.compile(r"^/api/v3/clients/([^/]+)$")
_RE_CLIENT_SUPPLIERS = re.compile(r"^/api/v3/clients/([^/]+)/suppliers/?$")
_RE_PRODUCT_LABELS = re.compile(r"^/api/v3/clients/([^/]+)/product-labels$")
_LABEL_PORTAL_PREFIX = "/api/v3/label-portal"


@dataclass(frozen=True)
class _TokenPrincipal:
    role: str
    client_id: str | None
    principal_id: str


def _decode_bearer_principal(request: Request) -> _TokenPrincipal | None:
    auth = (request.headers.get("Authorization") or "").strip()
    if not auth.lower().startswith("bearer "):
        return None
    token = auth.split(" ", 1)[1].strip()
    if not token:
        return None
    secret = (get_auth_settings().token_secret or "").strip()
    if not secret:
        return None
    try:
        payload = decode_access_token(token, secret=secret)
    except Exception:
        return None
    role = normalize_role(payload.get("role") if isinstance(payload.get("role"), str) else None)
    raw_client = payload.get("client_id")
    client_id = (
        raw_client.strip() if isinstance(raw_client, str) and raw_client.strip() else None
    )
    raw_pid = payload.get("principal_id", "admin")
    principal_id = raw_pid if isinstance(raw_pid, str) and raw_pid.strip() else "admin"
    return _TokenPrincipal(role=role, client_id=client_id, principal_id=principal_id)


def _client_id_allowed(path_client: str, bound_client: str | None) -> bool:
    bound = (bound_client or "").strip()
    target = (path_client or "").strip()
    if not bound or not target:
        return False
    return bound == target


def is_path_allowed_for_label_operator(
    method: str,
    path: str,
    *,
    bound_client_id: str | None,
) -> bool:
    m = method.upper()
    p = (path or "").split("?")[0].rstrip("/") or "/"

    if (m, p) in _PUBLIC_EXACT or (m, p) in _AUTH_EXACT:
        return True
    if m == "OPTIONS":
        return True

    if p.startswith(_LABEL_PORTAL_PREFIX):
        return (m == "GET" and p == f"{_LABEL_PORTAL_PREFIX}/context") or (
            m == "POST" and p == f"{_LABEL_PORTAL_PREFIX}/product-labels"
        )

    match_detail = _RE_CLIENT_DETAIL.match(p)
    if match_detail:
        return m == "GET" and _client_id_allowed(match_detail.group(1), bound_client_id)
    match_suppliers = _RE_CLIENT_SUPPLIERS.match(p)
    if match_suppliers:
        return m == "GET" and _client_id_allowed(match_suppliers.group(1), bound_client_id)
    match_mint = _RE_PRODUCT_LABELS.match(p)
    if match_mint:
        return m == "POST" and _client_id_allowed(match_mint.group(1), bound_client_id)

    return False


class LabelOperatorGateMiddleware(BaseHTTPMiddleware):
    """Central deny-by-default gate for label_operator JWTs."""

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if path.startswith(_SKIP_PREFIXES):
            return cast(Response, await call_next(request))

        principal = _decode_bearer_principal(request)
        if principal is None or principal.role != ROLE_LABEL_OPERATOR:
            return cast(Response, await call_next(request))

        if not (principal.client_id or "").strip():
            logger.info("event=label_operator_denied reason=missing_client_id path=%s", path)
            return JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "code": "FORBIDDEN",
                        "message": "Label portal access is not configured for this principal.",
                    }
                },
            )

        if not is_path_allowed_for_label_operator(
            request.method,
            path,
            bound_client_id=principal.client_id,
        ):
            logger.info(
                "event=label_operator_denied reason=route_not_allowed method=%s path=%s",
                request.method,
                path,
            )
            return JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "code": "FORBIDDEN",
                        "message": "This operation is not available for label portal accounts.",
                    }
                },
            )

        return cast(Response, await call_next(request))


__all__ = [
    "LabelOperatorGateMiddleware",
    "is_path_allowed_for_label_operator",
]
