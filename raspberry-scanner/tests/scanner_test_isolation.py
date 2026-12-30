"""Shared teardown for Raspberry scanner integration tests."""

from __future__ import annotations

import os
from typing import Any

from capture import CaptureError
from inventory_context import clear_frozen_operational_context

_ACTIVE_STACKS: list[tuple[Any, Any]] = []

_TEARDOWN_EXC = (
    OSError,
    RuntimeError,
    ValueError,
    AttributeError,
    CaptureError,
    TimeoutError,
)


def register_scanner_test_stack(capture: Any, session: Any) -> None:
    _ACTIVE_STACKS.append((capture, session))


def cleanup_all_registered_scanner_stacks() -> None:
    while _ACTIVE_STACKS:
        capture, session = _ACTIVE_STACKS.pop()
        cleanup_scanner_test_stack(capture=capture, session=session)
    clear_frozen_operational_context()


def cleanup_scanner_test_stack(
    *,
    capture: Any | None = None,
    session: Any | None = None,
) -> None:
    if session is not None:
        try:
            session.stop()
        except _TEARDOWN_EXC:
            pass
    if capture is not None:
        try:
            capture.wait_for_photo_pipeline_idle(timeout=2.0)
        except _TEARDOWN_EXC:
            pass
        shutdown = getattr(capture, "shutdown", None)
        if callable(shutdown):
            try:
                shutdown(timeout=2.0)
            except _TEARDOWN_EXC:
                pass
    clear_frozen_operational_context()
    for key in (
        "DINAMIC_EXPORT_DIRECTORY",
        "DINAMIC_INVENTORY_ID",
        "DINAMIC_INVENTORY_CONTEXT_PATH",
        "DINAMIC_INVENTORY_CONFIG_PATH",
        "DINAMIC_BACKEND_URL",
        "DINAMIC_DEVICE_TOKEN",
        "DINAMIC_RAW_CAPTURE_DIRECTORY",
        "DINAMIC_PHOTO_QUEUE_MAX_PENDING",
        "DINAMIC_PHOTO_LATE_ASSOCIATION_THRESHOLD_MS",
        "DINAMIC_PHOTO_PIPELINE_FINISH_TIMEOUT_SEC",
    ):
        os.environ.pop(key, None)