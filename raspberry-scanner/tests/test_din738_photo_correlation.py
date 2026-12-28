"""DIN-738: scan–photo correlation, latency, and photo pipeline control."""

from __future__ import annotations

import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from camera import CameraError, FakeCamera
from capture import CaptureService
from capture_session_store import (
    PHOTO_ASSOCIATION_CAMERA_DISABLED,
    PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT,
    PHOTO_ASSOCIATION_QUEUE_SATURATED,
    CaptureSessionStore,
)
from inventory_context_fixture import install_test_inventory_context
from raw_capture_store import RawCaptureEventStore
from scanner_service import Reading, ScannerSession
from test_raw_capture_din734 import FakeRecognition, QueueReader, _scan_lines


def build_capture_service(
    root: Path,
    camera,
    *,
    queue_max: int | None = None,
    late_ms: float | None = None,
    raw_store: RawCaptureEventStore | None = None,
) -> CaptureService:
    install_test_inventory_context(root, aisle_code="A1", aisle_id="aisle-a1")
    sessions = CaptureSessionStore(root / "sessions")
    kwargs: dict = {}
    if queue_max is not None:
        kwargs["photo_queue_max_pending"] = queue_max
    if late_ms is not None:
        kwargs["photo_late_association_threshold_ms"] = late_ms
    return CaptureService(
        FakeRecognition(),
        root / "exports",
        camera=camera,
        session_store=sessions,
        raw_event_store=raw_store,
        photos_root=root / "photos",
        bind_inventory_context=False,
        **kwargs,
    )


class VariableLatencyCamera:
    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self._lock = threading.Lock()
        self._calls = 0

    def capture_jpeg(self) -> bytes:
        return self.capture_jpeg_timed().jpeg

    def capture_jpeg_timed(self):
        from camera import CaptureJpegResult

        delay = self._rng.uniform(0.001, 0.02)
        if self._rng.random() < 0.08:
            raise CameraError("simulated_camera_failure")
        time.sleep(delay)
        with self._lock:
            self._calls += 1
            token = self._calls
        mono = time.monotonic()
        return CaptureJpegResult(
            jpeg=bytes([0xFF, 0xD8, token & 0xFF, 0xFF, 0xD9]),
            capture_started_monotonic=mono - delay,
            capture_finished_monotonic=mono,
            timestamp_source="process_interval",
            timestamp_precision="measured",
        )


class Din738PhotoCorrelationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())

    def _position(self, seq: int) -> Reading:
        return Reading(
            seq,
            "json-not-exported",
            time.time(),
            {
                "accepted": True,
                "classification": "POSITION",
                "recognition": {
                    "results": {
                        "POSITION": {
                            "status": "VALID",
                            "source": "DINAMIC",
                            "position_id": "POS1",
                            "pallet": "04",
                            "side": "RIGHT",
                        }
                    }
                },
            },
            received_at_monotonic=time.monotonic(),
        )

    def test_camera_disabled_explicit_state(self) -> None:
        capture = build_capture_service(self.root, None)
        capture.start("A1")
        capture.record(self._position(1))
        self.assertEqual(
            capture.snapshot()["photos"][0]["association_state"],
            PHOTO_ASSOCIATION_CAMERA_DISABLED,
        )

    def test_late_association_flag(self) -> None:
        capture = build_capture_service(self.root, FakeCamera(delay_seconds=0.12), late_ms=5.0)
        capture.start("A1")
        capture.record(self._position(1))
        capture.wait_for_photo_pipeline_idle()
        photo = capture.snapshot()["photos"][0]
        self.assertEqual(photo["association_state"], PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT)

    def test_queue_saturation(self) -> None:
        capture = build_capture_service(
            self.root, FakeCamera(delay_seconds=0.12), queue_max=1
        )
        capture.start("A1")
        for seq in range(1, 5):
            capture.record(self._position(seq))
        capture.wait_for_photo_pipeline_idle(timeout=60.0)
        self.assertGreater(capture.photo_pipeline_telemetry()["queue_saturation_count"], 0)
        self.assertTrue(
            any(
                p.get("association_state") == PHOTO_ASSOCIATION_QUEUE_SATURATED
                for p in capture.snapshot()["photos"]
            )
        )

    def test_thousand_event_integrity(self) -> None:
        rng = random.Random(738)
        raw_store = RawCaptureEventStore(self.root / "raw", "din738")
        capture = build_capture_service(
            self.root,
            VariableLatencyCamera(rng),
            queue_max=16,
            late_ms=25.0,
            raw_store=raw_store,
        )
        reader = QueueReader()
        session = ScannerSession(
            lambda: reader,
            max_readings=5000,
            reading_policy=FakeRecognition().process,
            raw_capture_handler=capture.ingest_serial_line,
            reading_listener=capture.record,
            capture_telemetry_provider=capture.photo_pipeline_telemetry,
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        payloads = []
        for idx in range(1000):
            kind = idx % 5
            if kind == 0:
                payloads.append(f"REJECT-{idx:04d}".encode())
            elif kind == 1:
                payloads.append(f"UNKNOWN-{idx:04d}".encode())
            elif kind == 2:
                payloads.append(f"AMBIG-{idx:04d}".encode())
            elif kind == 3:
                payloads.append(f"POSITION|X|{idx:02d}|LEFT".encode())
            else:
                payloads.append(f"SKU-{idx:04d}".encode())
        reader.put(_scan_lines(*payloads))
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            if session.snapshot()["count"] == 1000:
                break
            time.sleep(0.05)
        self.assertEqual(session.snapshot()["count"], 1000)
        capture.wait_for_photo_pipeline_idle(timeout=180.0)
        events = raw_store.merged_events(session_id)
        self.assertEqual(len(events), 1000)
        photos = capture.snapshot()["photos"]
        self.assertEqual(len(photos), 1000)
        self.assertEqual({p["event_id"] for p in photos}, {e.event_id for e in events})


if __name__ == "__main__":
    unittest.main()