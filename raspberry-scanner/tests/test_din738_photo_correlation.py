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
    PHOTO_ASSOCIATION_CAMERA_UNAVAILABLE,
    PHOTO_ASSOCIATION_FAILED,
    PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT,
    PHOTO_ASSOCIATION_PERSIST_FAILED,
    PHOTO_ASSOCIATION_QUEUE_SATURATED,
    CaptureSessionStore,
)
from unittest.mock import patch
from inventory_context_fixture import install_test_inventory_context
from raw_capture_store import RawCaptureEventStore
from scanner_service import Reading, ScannerSession
from scanner_test_isolation import cleanup_all_registered_scanner_stacks, register_scanner_test_stack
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
    capture = CaptureService(
        FakeRecognition(),
        root / "exports",
        camera=camera,
        session_store=sessions,
        raw_event_store=raw_store,
        photos_root=root / "photos",
        bind_inventory_context=False,
        **kwargs,
    )
    register_scanner_test_stack(capture, None)
    return capture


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

    def tearDown(self) -> None:
        cleanup_all_registered_scanner_stacks()

    def _position(self, seq: int, *, event_id: str | None = None) -> Reading:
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
            event_id=event_id,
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
        self.assertFalse(any(p["status"] == "CAPTURING" for p in photos))
        events_by_id = {e.event_id: e for e in events}
        for photo in photos:
            event_id = photo.get("event_id")
            assert event_id
            enrichment = events_by_id[event_id].enrichment
            assert enrichment is not None
            self.assertEqual(enrichment.get("capture_photo_id"), photo["capture_photo_id"])
            if photo["status"] == "COMPLETE":
                path = self.root / "photos" / session_id / str(photo["file_name"])
                self.assertTrue(path.is_file())
        session.stop()

    def test_duplicate_scans_get_distinct_photo_ids(self) -> None:
        capture = build_capture_service(self.root, FakeCamera())
        capture.start("A1")
        capture.record(self._position(1))
        capture.record(self._position(2))
        capture.wait_for_photo_pipeline_idle()
        ids = [p["capture_photo_id"] for p in capture.snapshot()["photos"]]
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])

    def test_raw_enrichment_links_capture_photo_id(self) -> None:
        raw_store = RawCaptureEventStore(self.root / "raw", "din738")
        capture = build_capture_service(self.root, FakeCamera(), raw_store=raw_store)
        capture.start("A1")
        line = _scan_lines("SKU-ENRICH")[0]
        event_id = capture.ingest_serial_line(line, 1)
        capture.record(self._position(1, event_id=event_id))
        capture.wait_for_photo_pipeline_idle()
        session_id = str(capture.snapshot()["capture_session_id"])
        events = raw_store.merged_events(session_id)
        self.assertEqual(
            events[0].enrichment.get("capture_photo_id"),
            capture.snapshot()["photos"][0]["capture_photo_id"],
        )

    def test_missing_monotonic_skips_late_association(self) -> None:
        capture = build_capture_service(self.root, FakeCamera(delay_seconds=0.12), late_ms=5.0)
        capture.start("A1")
        reading = Reading(
            1,
            "json-not-exported",
            time.time(),
            self._position(1).decision,
        )
        capture.record(reading)
        capture.wait_for_photo_pipeline_idle()
        photo = capture.snapshot()["photos"][0]
        self.assertFalse(photo.get("photo_timing", {}).get("frame_latency_comparable", True))
        self.assertNotEqual(
            photo.get("association_state"), PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT
        )

    def test_camera_not_found_vs_timeout_codes(self) -> None:
        class TimeoutCamera:
            def capture_jpeg_timed(self):
                raise CameraError("camera_capture_timeout", code="camera_capture_timeout")

        capture = build_capture_service(self.root, TimeoutCamera())
        capture.start("A1")
        capture.record(self._position(1))
        capture.wait_for_photo_pipeline_idle()
        photo = capture.snapshot()["photos"][0]
        self.assertEqual(photo["status"], "PHOTO_FAILED")
        self.assertEqual(photo["association_state"], PHOTO_ASSOCIATION_FAILED)

        nf_root = self.root / "nf"
        class NotFoundCamera:
            def capture_jpeg_timed(self):
                raise CameraError("rpicam_not_found", code="camera_not_found")

        capture2 = build_capture_service(nf_root, NotFoundCamera())
        capture2.start("A1")
        capture2.record(self._position(1))
        capture2.wait_for_photo_pipeline_idle()
        self.assertEqual(
            capture2.snapshot()["photos"][0]["association_state"],
            PHOTO_ASSOCIATION_CAMERA_UNAVAILABLE,
        )

    def test_metadata_persist_failure_keeps_photo_hash(self) -> None:
        capture = build_capture_service(self.root, FakeCamera())
        store = capture._session_store
        assert store is not None
        real_save = store.save
        failed_once = {"done": False}

        def flaky_save(state) -> None:
            for photo in state.photos:
                if (
                    photo.status == "COMPLETE"
                    and photo.photo_sha256
                    and photo.association_state != PHOTO_ASSOCIATION_PERSIST_FAILED
                ):
                    if not failed_once["done"]:
                        failed_once["done"] = True
                        raise OSError("disk full")
            real_save(state)

        capture.start("A1")
        with patch.object(store, "save", side_effect=flaky_save):
            capture.record(self._position(1))
            capture.wait_for_photo_pipeline_idle()
        photo = capture.snapshot()["photos"][0]
        self.assertEqual(photo["association_state"], PHOTO_ASSOCIATION_PERSIST_FAILED)
        self.assertIsNotNone(photo.get("photo_sha256"))
        self.assertIn("metadata_persist_failed", str(photo.get("error")))

    def test_metadata_persist_failure_durable_after_double_save_error(self) -> None:
        capture = build_capture_service(self.root, FakeCamera())
        store = capture._session_store
        assert store is not None
        real_save = store.save

        def flaky_save(state) -> None:
            if any(
                photo.photo_sha256
                and (
                    photo.status == "COMPLETE"
                    or photo.association_state == PHOTO_ASSOCIATION_PERSIST_FAILED
                )
                for photo in state.photos
            ):
                raise OSError("disk full")
            real_save(state)

        capture.start("A1")
        with patch.object(store, "save", side_effect=flaky_save):
            capture.record(self._position(1))
            capture.wait_for_photo_pipeline_idle()
        session_id = str(capture.snapshot()["capture_session_id"])
        reloaded = store.load_session(session_id)
        assert reloaded is not None
        self.assertEqual(reloaded.photos[0].association_state, PHOTO_ASSOCIATION_PERSIST_FAILED)
        self.assertEqual(reloaded.photos[0].status, "PHOTO_FAILED")
        self.assertIsNotNone(reloaded.photos[0].photo_sha256)
        self.assertNotEqual(reloaded.photos[0].association_state, "CAPTURING")

    def test_finish_waits_when_enqueue_inflight_reserved(self) -> None:
        capture = build_capture_service(self.root, FakeCamera(delay_seconds=0.05))
        capture.start("A1")
        gate = threading.Event()
        assert capture._photo_queue is not None
        real_put = capture._photo_queue.put

        def gated_put(item, block=True, timeout=None) -> None:
            if item is not None:
                gate.wait(5.0)
            real_put(item, block=block, timeout=timeout)

        capture._photo_queue.put = gated_put  # type: ignore[method-assign]
        record_thread = threading.Thread(target=lambda: capture.record(self._position(1)))
        record_thread.start()
        time.sleep(0.05)
        finish_done = threading.Event()

        def run_finish() -> None:
            capture.finish()
            finish_done.set()

        finish_thread = threading.Thread(target=run_finish)
        finish_thread.start()
        time.sleep(0.1)
        self.assertFalse(finish_done.is_set())
        gate.set()
        finish_thread.join(timeout=5.0)
        record_thread.join(timeout=5.0)
        self.assertTrue(finish_done.is_set())

    def test_crash_recovery_preserves_association_state(self) -> None:
        capture = build_capture_service(self.root, FakeCamera())
        capture.start("A1")
        capture.record(self._position(1))
        capture.wait_for_photo_pipeline_idle()
        session_id = str(capture.snapshot()["capture_session_id"])
        expected_assoc = capture.snapshot()["photos"][0]["association_state"]
        store = capture._session_store
        assert store is not None
        reloaded = store.load_session(session_id)
        assert reloaded is not None
        self.assertEqual(reloaded.photos[0].association_state, expected_assoc)
        self.assertEqual(reloaded.photos[0].status, "COMPLETE")


if __name__ == "__main__":
    unittest.main()