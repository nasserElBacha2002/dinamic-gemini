"""Path validation and redaction helpers for the scanner HTTP surface."""

from __future__ import annotations

import re
from pathlib import Path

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


def redact_secret(value: str | None, *, keep_tail: int = 4) -> str | None:
    if not value:
        return None
    text = value.strip()
    if len(text) <= keep_tail:
        return "••••"
    return f"{'•' * min(12, len(text) - keep_tail)}{text[-keep_tail:]}"