"""Sensitive query redaction for access logs."""

from __future__ import annotations

from src.observability.sensitive_query_logging import redact_sensitive_query_text


def test_redacts_mtx_key_query_parameter() -> None:
    raw = 'POST /api/internal/mediamtx/auth?mtx_key=super-secret HTTP/1.1'
    assert redact_sensitive_query_text(raw) == (
        'POST /api/internal/mediamtx/auth?mtx_key=*** HTTP/1.1'
    )
