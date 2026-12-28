import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

_tests_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(_tests_dir))
sys.path.insert(0, str(_tests_dir.parent))

from capture import CaptureService
from test_raw_capture_din734 import FakeRecognition


class SlowCamera:
    def __init__(self) -> None:
        self.opened = threading.Event()
        self.closed = threading.Event()
        self._release_open = threading.Event()

    def open_capture_session(self) -> None:
        self.opened.clear()
        self._release_open.wait(timeout=2.0)
        self.opened.set()

    def close_capture_session(self) -> None:
        self._release_open.set()
        self.closed.set()

    def capture_jpeg_timed(self):
        raise RuntimeError("not used")


class CaptureCameraEpochTests(unittest.TestCase):
    def test_finish_invalidates_late_open(self) -> None:
        root = Path(__file__).resolve().parents[1]
        camera = SlowCamera()
        capture = CaptureService(
            FakeRecognition(),
            root / "_exports_epoch",
            camera=camera,
        )
        capture.start("A1")
        time.sleep(0.05)
        capture.finish()
        camera._release_open.set()
        time.sleep(0.2)
        self.assertTrue(camera.closed.is_set())


if __name__ == "__main__":
    unittest.main()