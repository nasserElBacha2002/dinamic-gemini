import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from camera import FakeCamera
from camera_session import SessionManagedCamera


class CameraSessionTests(unittest.TestCase):
    def test_warmup_on_open(self) -> None:
        inner = FakeCamera()
        wrapped = SessionManagedCamera(inner, warmup_on_open=True)
        self.assertEqual(inner.call_count, 0)
        wrapped.open_capture_session()
        self.assertEqual(inner.call_count, 1)
        wrapped.capture_jpeg()
        self.assertEqual(inner.call_count, 2)
        wrapped.close_capture_session()
        wrapped.open_capture_session()
        self.assertEqual(inner.call_count, 3)