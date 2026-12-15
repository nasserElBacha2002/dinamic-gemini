"""Redact known secrets from free-form log lines (e.g. uvicorn access logs)."""

from __future__ import annotations

import logging
import re

_MTX_KEY_QUERY = re.compile(r"([?&]mtx_key=)[^&\s\"']+", re.IGNORECASE)


def redact_sensitive_query_text(text: str) -> str:
    return _MTX_KEY_QUERY.sub(r"\1***", text)


class SensitiveQueryLogFilter(logging.Filter):
    """Mask ``mtx_key`` callback secrets in log message/args."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_query_text(record.msg)
        if record.args:
            record.args = tuple(
                redact_sensitive_query_text(arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        return True


def install_sensitive_query_log_redaction() -> None:
    filt = SensitiveQueryLogFilter()
    for name in ("uvicorn.access", "uvicorn.error", "gunicorn.access"):
        logging.getLogger(name).addFilter(filt)
