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
    self.opened = threading.Event()
    self.release_open = threading.Event()
    self.close_calls = 0
    self.open_calls = 0
    self._session_open = False

  def open_capture_session(self) -> None:
    self.open_calls += 1
    self.opened.clear()
    self.release_open.wait(timeout=2.0)
    self._session_open = True
    self.opened.set()

  def close_capture_session(self) -> None:
    self.close_calls += 1
    self.release_open.set()
    self._session_open = False

  def capture_jpeg_timed(self):
    raise RuntimeError("not used")


class CaptureCameraEpochTests(unittest.TestCase):
  def test_stale_open_is_closed_after_finish(self) -> None:
    camera = GatedCamera()
    capture = CaptureService(
      FakeRecognition(),
      Path(__file__).resolve().parents[1] / "_exports_epoch",
      camera=camera,
    )
    capture.start("A1")
    capture.finish()
    camera.release_open.set()
    self.assertTrue(camera.opened.wait(timeout=2.0))
    self.assertGreaterEqual(camera.close_calls, 1)
    self.assertFalse(camera._session_open)


if __name__ == "__main__":
  unittest.main()