"""Small camera abstraction for JPEG capture (real hardware or test doubles)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Protocol

LOGGER = logging.getLogger(__name__)

PACKAGE_PHOTO_MAX_EDGE = 1920
PACKAGE_PHOTO_JPEG_QUALITY = 82


class CameraError(RuntimeError):
    """Camera could not produce a JPEG frame."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code or message


class CameraConfigurationError(ValueError):
    """Invalid or unsupported camera configuration at process startup."""


@dataclass(frozen=True)
class CaptureJpegResult:
    jpeg: bytes
    capture_started_monotonic: float
    capture_finished_monotonic: float
    timestamp_source: str
    timestamp_precision: str


class Camera(Protocol):
    def capture_jpeg(self) -> bytes:
        """Return a JPEG image payload."""
        ...

    def capture_jpeg_timed(self) -> CaptureJpegResult:
        ...


class UnconfiguredCamera:
    """Placeholder when no camera backend is configured."""

    def capture_jpeg(self) -> bytes:
        raise CameraError("camera_not_configured")

    def capture_jpeg_timed(self) -> CaptureJpegResult:
        raise CameraError("camera_not_configured")


class FakeCamera:
    """Deterministic JPEG source for unit tests."""

    def __init__(
        self,
        *,
        payload: bytes | None = None,
        fail_after: int | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        self._payload = payload or _minimal_jpeg()
        self._fail_after = fail_after
        self._delay_seconds = delay_seconds
        self._calls = 0
        self._lock = __import__("threading").Lock()

    @property
    def call_count(self) -> int:
        return self._calls

    def capture_jpeg(self) -> bytes:
        import time

        with self._lock:
            self._calls += 1
            call = self._calls
        if self._delay_seconds > 0:
            time.sleep(self._delay_seconds)
        if self._fail_after is not None and call >= self._fail_after:
            raise CameraError("fake_camera_failure")
        return self._payload

    def capture_jpeg_timed(self) -> CaptureJpegResult:
        started = time.monotonic()
        jpeg = self.capture_jpeg()
        finished = time.monotonic()
        return CaptureJpegResult(
            jpeg=jpeg,
            capture_started_monotonic=started,
            capture_finished_monotonic=finished,
            timestamp_source="process_interval",
            timestamp_precision="measured",
        )


class Picamera2PersistentCamera:
    """Keep Picamera2 initialized for the capture session (no per-shot subprocess)."""

    def __init__(self) -> None:
        from picamera2 import Picamera2

        self._lock = __import__("threading").RLock()
        self._picam: Picamera2 | None = None
        self._session_open = False

    def open_capture_session(self) -> None:
        with self._lock:
            if self._session_open:
                return
            from picamera2 import Picamera2

            picam = Picamera2()
            picam.configure(picam.create_still_configuration())
            picam.start()
            self._picam = picam
            self._session_open = True

    def close_capture_session(self) -> None:
        with self._lock:
            if not self._session_open:
                return
            if self._picam is not None:
                try:
                    self._picam.stop()
                finally:
                    self._picam.close()
            self._picam = None
            self._session_open = False

    def capture_jpeg_timed(self) -> CaptureJpegResult:
        import time

        with self._lock:
            if self._picam is None:
                self.open_capture_session()
            assert self._picam is not None
            import io

            started = time.monotonic()
            stream = io.BytesIO()
            self._picam.capture_file(stream, format="jpeg")
            finished = time.monotonic()
            jpeg = stream.getvalue()
            if len(jpeg) < 4 or not jpeg.startswith(b"\xff\xd8"):
                raise CameraError("camera_capture_invalid_jpeg")
            return CaptureJpegResult(
                jpeg=jpeg,
                capture_started_monotonic=started,
                capture_finished_monotonic=finished,
                timestamp_source="picamera2",
                timestamp_precision="measured",
            )

    def capture_jpeg(self) -> bytes:
        return self.capture_jpeg_timed().jpeg


class RpicamStillCamera:
    """Capture JPEG via ``rpicam-still`` (libcamera) on Raspberry Pi OS."""

    def __init__(
        self,
        *,
        command: str = "rpicam-still",
        capture_delay_ms: int = 1,
        process_timeout_seconds: float = 30.0,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        self._command = command
        # ``-t`` is capture delay before shutter (ms); keep minimal for scan sync.
        self._capture_delay_ms = max(0, int(capture_delay_ms))
        self._process_timeout_seconds = max(1.0, float(process_timeout_seconds))
        if width is None and height is None:
            width, height = PACKAGE_PHOTO_MAX_EDGE, 1440
        elif width is None and height is not None:
            width = round(height * 4 / 3)
        elif height is None and width is not None:
            height = round(width * 3 / 4)
        if width is None or height is None or min(width, height) < 1:
            raise CameraConfigurationError("camera dimensions must be positive")
        scale = min(1, PACKAGE_PHOTO_MAX_EDGE / max(width, height))
        self._width = max(1, round(width * scale))
        self._height = max(1, round(height * scale))

    def build_command(self) -> list[str]:
        cmd = [
            self._command,
            "-o",
            "-",
            "--encoding",
            "jpg",
            "--quality",
            str(PACKAGE_PHOTO_JPEG_QUALITY),
            "-t",
            str(self._capture_delay_ms),
            "-n",
            "--immediate",
        ]
        cmd.extend(["--width", str(self._width), "--height", str(self._height)])
        return cmd

    def capture_jpeg(self) -> bytes:
        return self.capture_jpeg_timed().jpeg

    def capture_jpeg_timed(self) -> CaptureJpegResult:
        if shutil.which(self._command) is None:
            raise CameraError(f"{self._command}_not_found", code="camera_not_found")
        cmd = self.build_command()
        started = time.monotonic()
        try:
            completed = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                timeout=self._process_timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise CameraError(
                "camera_capture_timeout", code="camera_capture_timeout"
            ) from exc
        finished = time.monotonic()
        if completed.returncode != 0:
            stderr = (completed.stderr or b"").decode("utf-8", errors="replace").strip()
            raise CameraError(
                f"camera_capture_failed: exit={completed.returncode} {stderr[:200]}"
            )
        data = completed.stdout or b""
        if len(data) < 4 or not data.startswith(b"\xff\xd8"):
            raise CameraError("camera_capture_invalid_jpeg")
        return CaptureJpegResult(
            jpeg=data,
            capture_started_monotonic=started,
            capture_finished_monotonic=finished,
            timestamp_source="process_completion",
            timestamp_precision="estimated",
        )


def build_camera_from_environment() -> Camera | None:
    """Return a camera instance from ``DINAMIC_CAMERA_MODE`` or ``None`` when disabled."""
    mode = (os.environ.get("DINAMIC_CAMERA_MODE") or "unconfigured").strip().lower()
    if mode in {"", "unconfigured", "off", "disabled"}:
        return None
    if mode == "fake":
        return FakeCamera()
    if mode == "picamera2":
        try:
            from picamera2 import Picamera2  # noqa: F401
        except ImportError as exc:
            raise CameraConfigurationError(
                "picamera2 is not installed; install on Raspberry Pi OS or use DINAMIC_CAMERA_MODE=rpicam"
            ) from exc
        return Picamera2PersistentCamera()
    if mode in {"rpicam", "libcamera", "enabled", "on"}:
        width_raw = (os.environ.get("DINAMIC_CAMERA_WIDTH") or "").strip()
        height_raw = (os.environ.get("DINAMIC_CAMERA_HEIGHT") or "").strip()
        try:
            capture_delay_ms = int(
                os.environ.get("DINAMIC_CAMERA_CAPTURE_DELAY_MS", "1")
            )
            process_timeout = float(
                os.environ.get("DINAMIC_CAMERA_PROCESS_TIMEOUT_SEC", "30")
            )
            width = int(width_raw) if width_raw else None
            height = int(height_raw) if height_raw else None
        except (TypeError, ValueError) as exc:
            raise CameraConfigurationError(
                "camera numeric configuration is invalid"
            ) from exc
        command = (os.environ.get("DINAMIC_CAMERA_COMMAND") or "rpicam-still").strip()
        return RpicamStillCamera(
            command=command,
            capture_delay_ms=capture_delay_ms,
            process_timeout_seconds=process_timeout,
            width=width,
            height=height,
        )
    raise CameraConfigurationError(f"unsupported DINAMIC_CAMERA_MODE: {mode!r}")


def _minimal_jpeg() -> bytes:
    return b"\xff\xd8\xff\xd9"
