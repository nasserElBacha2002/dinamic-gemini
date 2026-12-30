import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import make_handler
from capture import CaptureService
from capture_session_store import CaptureSessionStore
from camera import FakeCamera
from raw_capture_store import RawCaptureEventStore
from scanner_service import ScannerSession
class FakeConfigService:
    def status(self):
        return {}


class FakeRecognition:
    def selection(self):
        return {"selection_mode": "ALL", "client_id": "client-a", "supplier_id": None}

    def capture_binding_status(self):
        return {"capture_active": False}


class PanelApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.export_dir = self.root / "exports"
        self.store = CaptureSessionStore(self.root / "sessions")
        self.raw = RawCaptureEventStore(self.root / "raw", "device-test")
        self.photos_root = self.root / "photos"
        self.capture = CaptureService(
            FakeRecognition(),
            self.export_dir,
            camera=FakeCamera(),
            session_store=self.store,
            raw_event_store=self.raw,
            photos_root=self.photos_root,
        )
        self.handler_class = make_handler(
            ScannerSession(None),
            FakeConfigService(),
            FakeRecognition(),
            self.capture,
            self.export_dir,
            package_session_store=self.store,
            package_photos_root=self.photos_root,
            package_export_directory=self.root / "packages",
            package_upload_store=None,
            raw_event_store=self.raw,
            panel_storage_root=self.root,
        )

    def _get(self, path: str) -> tuple[int, dict]:
        handler = object.__new__(self.handler_class)
        status: list[int] = []
        body = io.BytesIO()
        handler.path = path
        handler.headers = {}
        handler.wfile = body
        handler.send_response = lambda value: status.append(int(value))
        handler.send_header = lambda key, value: None
        handler.end_headers = lambda: None
        handler.do_GET()
        return status[0], json.loads(body.getvalue())

    def test_panel_home_and_diagnostics(self) -> None:
        code, home = self._get("/api/panel/home")
        self.assertEqual(code, 200)
        self.assertIn("counters", home)
        code, diag = self._get("/api/panel/diagnostics")
        self.assertEqual(code, 200)
        self.assertIn("metrics", diag)
        self.assertIn("metrics", diag)
        self.assertIn("components", diag)