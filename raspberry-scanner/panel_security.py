"""Path validation and redaction helpers for the scanner HTTP surface."""

from __future__ import annotations

import hmac
import os
import re
from pathlib import Path
from typing import Mapping

_SESSION_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_PHOTO_ID_RE = re.compile(r"^[0-9a-fA-F\-]{8,64}$")
_SAFE_STATIC = frozenset({"index.html", "panel.css", "panel.js"})


class PanelSecurityError(ValueError):
    pass


def validate_capture_session_id(value: str) -> str:
    text = (value or "").strip()
    if not _SESSION_ID_RE.fullmatch(text):
        raise PanelSecurityError("invalid_capture_session_id")
    return text


def validate_capture_photo_id(value: str) -> str:
    text = (value or "").strip()
    if not _PHOTO_ID_RE.fullmatch(text):
        raise PanelSecurityError("invalid_capture_photo_id")
    return text


def safe_static_filename(name: str) -> str | None:
    base = Path(name).name
    if base in _SAFE_STATIC:
        return base
    return None


def resolve_under_root(root: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``root``; reject traversal."""
    root_resolved = root.resolve()
    candidate = (root_resolved / relative).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise PanelSecurityError("path_outside_root") from exc
    return candidate


def resolve_photo_file(
    photos_root: Path,
    capture_session_id: str,
    file_name: str,
) -> Path:
    session_id = validate_capture_session_id(capture_session_id)
    base = file_name.strip()
    if not base or base != Path(base).name or not base.lower().endswith(".jpg"):
        raise PanelSecurityError("invalid_photo_filename")
    return resolve_under_root(photos_root, f"{session_id}/{base}")


def panel_token_from_environment() -> str | None:
    token = (os.environ.get("DINAMIC_PANEL_TOKEN") or "").strip()
    return token or None


def authorize_panel_request(headers: Mapping[str, str]) -> bool:
    """Local panel auth (separate from DINAMIC_DEVICE_TOKEN). Empty env disables auth."""
    required = panel_token_from_environment()
    if not required:
        return True
    auth = (headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        provided = auth[7:].strip()
        return hmac.compare_digest(provided, required)
    header_token = (headers.get("X-Dinamic-Panel-Token") or "").strip()
    if header_token:
        return hmac.compare_digest(header_token, required)
    return False


def clamp_pagination(offset: object, limit: object, *, max_limit: int = 100) -> tuple[int, int]:
    try:
        off = int(offset)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        off = 0
    try:
        lim = int(limit)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        lim = 18
    return max(0, off), max(1, min(lim, max_limit))


def redact_secret(value: str | None, *, keep_tail: int = 4) -> str | None:
    if not value:
        return None
    text = value.strip()
    if len(text) <= keep_tail:
        return "••••"
    return f"{'•' * min(12, len(text) - keep_tail)}{text[-keep_tail:]}"