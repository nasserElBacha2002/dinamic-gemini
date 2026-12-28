"""P1-01 regression: camera lock acquisition order must not deadlock."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from capture import CaptureService
from test_raw_capture_din734 import FakeRecognition


class GatedCamera:
    def __init__(self) -> None:
        self.open_started = threading.Event()
        self.release_open = threading.Event()
        self.close_calls = 0
        self.open_calls = 0
        self._open = False

    def open_capture_session(self) -> None:
        self.open_calls += 1
        self.open_started.set()
        self.release_open.wait(timeout=3.0)
        self._open = True

    def close_capture_session(self) -> None:
        self.close_calls += 1
        self.release_open.set()
        self._open = False

    def capture_jpeg_timed(self):
        raise RuntimeError("not used")


class CaptureLockOrderingTests(unittest.TestCase):
    def test_finish_during_async_open_completes_without_deadlock(self) -> None:
        camera = GatedCamera()
        export_dir = Path(__file__).resolve().parents[1] / "_exports_lock_order"
        capture = CaptureService(FakeRecognition(), export_dir, camera=camera)
        capture.start("A1")
        self.assertTrue(camera.open_started.wait(timeout=3.0))
        errors: list[BaseException] = []

        def _finish() -> None:
            try:
                capture.finish()
            except BaseException as exc:  # pragma: no cover - surfaced in test
                errors.append(exc)

        finisher = threading.Thread(target=_finish, name="finisher")
        finisher.start()
        finisher.join(timeout=5.0)
        camera.release_open.set()
        self.assertFalse(finisher.is_alive(), "finish deadlocked")
        self.assertEqual(errors, [])
        self.assertGreaterEqual(camera.close_calls, 1)
        snapshot = capture.snapshot()
        self.assertEqual(snapshot["state"], "FINISHED")

    def test_finish_without_records_during_open(self) -> None:
        camera = GatedCamera()
        export_dir = Path(__file__).resolve().parents[1] / "_exports_lock_order2"
        capture = CaptureService(FakeRecognition(), export_dir, camera=camera)
        capture.start("A1")
        finisher = threading.Thread(target=capture.finish, daemon=True)
        finisher.start()
        finisher.join(timeout=5.0)
        self.assertFalse(finisher.is_alive())


class OwnershipCamera:
    def __init__(self) -> None:
        self.open_started = threading.Event()
        self.release_first_open = threading.Event()
        self.close_calls = 0
        self.open_calls = 0
        self._open = False

    def open_capture_session(self) -> None:
        self.open_calls += 1
        self.open_started.set()
        if self.open_calls == 1:
            self.release_first_open.wait(timeout=3.0)
        self._open = True

    def close_capture_session(self) -> None:
        self.close_calls += 1
        self._open = False

    def capture_jpeg_timed(self):
        raise RuntimeError("not used")


class CaptureStaleOpenTests(unittest.TestCase):
    def test_stale_open_does_not_close_new_session_camera(self) -> None:
        camera = OwnershipCamera()
        export_dir = Path(__file__).resolve().parents[1] / "_exports_stale_open"
        capture = CaptureService(FakeRecognition(), export_dir, camera=camera)
        capture.start("A1")
        self.assertTrue(camera.open_started.wait(timeout=3.0))
        capture.finish()
        closes_after_a = camera.close_calls
        capture.start("B2")
        camera.release_first_open.set()
        threading.Event().wait(0.5)
        self.assertEqual(camera.close_calls, closes_after_a)
        self.assertTrue(camera._open)
        capture.finish()


if __name__ == "__main__":
    unittest.main()