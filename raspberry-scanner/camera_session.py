"""Session-scoped camera lifecycle (warmup / release) for DIN-744."""

from __future__ import annotations

import logging
import os
import threading
from typing import Protocol

from camera import Camera, CameraError, CaptureJpegResult

LOGGER = logging.getLogger(__name__)


class _SupportsSessionHooks(Camera, Protocol):
    def open_capture_session(self) -> None: ...

    def close_capture_session(self) -> None: ...


class SessionManagedCamera:
    """Wraps a camera with optional warmup at capture session boundaries."""

    def __init__(self, inner: Camera, *, warmup_on_open: bool = True) -> None:
        self._inner = inner
        self._warmup_on_open = warmup_on_open
        self._lock = threading.RLock()
        self._session_open = False

    @property
    def inner(self) -> Camera:
        return self._inner

    def open_capture_session(self) -> None:
        with self._lock:
            if self._session_open:
                return
            if hasattr(self._inner, "open_capture_session"):
                self._inner.open_capture_session()  # type: ignore[attr-defined]
            elif self._warmup_on_open:
                try:
                    self._inner.capture_jpeg_timed()
                    LOGGER.info("camera session warmup capture completed")
                except CameraError as exc:
                    LOGGER.warning("camera warmup failed (non-fatal): %s", exc)
            self._session_open = True

    def close_capture_session(self) -> None:
        with self._lock:
            if not self._session_open:
                return
            if hasattr(self._inner, "close_capture_session"):
                self._inner.close_capture_session()  # type: ignore[attr-defined]
            self._session_open = False

    def capture_jpeg(self) -> bytes:
        return self.capture_jpeg_timed().jpeg

    def capture_jpeg_timed(self) -> CaptureJpegResult:
        with self._lock:
            return self._inner.capture_jpeg_timed()


def wrap_camera_for_session(camera: Camera | None) -> Camera | None:
    if camera is None:
        return None
    warmup = os.environ.get("DINAMIC_CAMERA_SESSION_WARMUP", "1").strip().lower() not in {
        "0",
        "false",
        "off",
    }
    return SessionManagedCamera(camera, warmup_on_open=warmup)