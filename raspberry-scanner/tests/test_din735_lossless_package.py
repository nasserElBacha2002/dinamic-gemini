"""DIN-735: lossless ZIP export of DIN-734 RAW events."""

from __future__ import annotations

import hashlib
import json
import random
import sys
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
sys.modules.setdefault("pyodbc", types.ModuleType("pyodbc"))

from camera import FakeCamera
from capture import CaptureService
from capture_session_store import CaptureSessionStore
from inventory_context_fixture import install_test_inventory_context
from local_package_contract import RAW_EVENTS_FILENAME
from raw_capture_store import RawCaptureEventStore
from scanner_service import ScannerSession
from session_package_export import (
    SessionPackageExportContext,
    export_finished_session_package,
)
from src.application.services.local_inventory_package_parser import (
    parse_local_inventory_package,
)
from src.domain.product_labels.format import build_product_label_payload
from test_raw_capture_din734 import FakeRecognition, QueueReader, _scan_lines


def build_export_stack(
    root: Path,
    *,
    camera: FakeCamera | None = None,
) -> tuple[CaptureService, ScannerSession, RawCaptureEventStore, QueueReader, CaptureSessionStore]:
    install_test_inventory_context(root)
    export_dir = root / "exports"
    sessions = CaptureSessionStore(root / "sessions")
    raw_root = root / "raw-capture-events"
    raw_store = RawCaptureEventStore(raw_root, "device-rpi-1")
    recognition = FakeRecognition()
    capture = CaptureService(
        recognition,
        export_dir,
        camera=camera,
        session_store=sessions,
        raw_event_store=raw_store,
        photos_root=root / "photos",
        bind_inventory_context=True,
    )
    reader = QueueReader()
    session = ScannerSession(
        lambda: reader,
        max_readings=2000,
        reading_policy=recognition.process,
        raw_capture_handler=capture.ingest_serial_line,
        raw_transport_handler=capture.report_serial_transport_error,
        reading_listener=capture.record,
        listener_error_handler=capture.report_listener_error,
    )
    return capture, session, raw_store, reader, sessions


class Din735LosslessPackageTests(unittest.TestCase):
    def wait_for(self, predicate, timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("condition not met")

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.out = self.root / "packages"
        self.context = SessionPackageExportContext(
            inventory_id="inventory-1",
            aisle_id="aisle-1",
            device_id="device-rpi-1",
        )

    def test_repeated_and_rejected_reads_are_all_in_zip(self) -> None:
        capture, session, raw_store, reader, store = build_export_stack(
            self.root, camera=FakeCamera()
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        valid = build_product_label_payload(label_id="A1B2C3D4E5", internal_code="SKU", quantity=1)
        same_sku = build_product_label_payload(
            label_id="B2C3D4E5F6", internal_code="SKU", quantity=1
        )
        reader.put(
            _scan_lines(
                valid,
                valid,
                same_sku,
                "REJECT-1",
                "AMBIG-1",
                "UNKNOWN-9",
            )
        )
        self.wait_for(lambda: session.snapshot()["count"] == 6)
        session.stop()
        capture.wait_for_photo_pipeline_idle()
        capture.finish()
        result = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
        )
        zip_bytes = result.zip_path.read_bytes()
        parsed = parse_local_inventory_package(zip_bytes)
        self.assertEqual(parsed.raw_physical_event_count, 6)
        session_events = raw_store.merged_events(session_id)
        self.assertEqual(len(session_events), 6)
        self.assertEqual(
            [e.payload_bytes for e in parsed.raw_events],
            [e.payload_bytes for e in session_events],
        )
        with zipfile.ZipFile(result.zip_path) as zf:
            jsonl = zf.read(RAW_EVENTS_FILENAME)
        self.assertEqual(jsonl, (raw_store.root / session_id / "events.jsonl").read_bytes())
        self.assertEqual(
            parsed.manifest["raw_events"]["checksum_sha256"],
            hashlib.sha256(jsonl).hexdigest(),
        )
        self.assertLess(parsed.manifest["summary"]["product_result_count"], 6)

    def test_all_photos_failed_still_exports_raw(self) -> None:
        capture, session, raw_store, reader, store = build_export_stack(
            self.root, camera=FakeCamera(fail_after=1)
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        valid = build_product_label_payload(label_id="A1B2C3D4E5", internal_code="SKU", quantity=1)
        reader.put(_scan_lines(valid, "REJECT-1"))
        self.wait_for(lambda: session.snapshot()["count"] == 2)
        session.stop()
        capture.wait_for_photo_pipeline_idle()
        capture.finish()
        result = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
        )
        parsed = parse_local_inventory_package(result.zip_path.read_bytes())
        self.assertEqual(parsed.raw_physical_event_count, 2)
        self.assertEqual(parsed.status, "PARTIAL")

    def test_no_camera_package_without_photos_keeps_raw(self) -> None:
        capture, session, raw_store, reader, store = build_export_stack(
            self.root, camera=None
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        valid = build_product_label_payload(label_id="A1B2C3D4E5", internal_code="SKU", quantity=1)
        reader.put(_scan_lines(valid, valid, "REJECT-1"))
        self.wait_for(lambda: session.snapshot()["count"] == 3)
        session.stop()
        capture.finish()
        result = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
        )
        parsed = parse_local_inventory_package(result.zip_path.read_bytes())
        self.assertEqual(parsed.raw_physical_event_count, 3)
        self.assertEqual(parsed.included_photo_count, 0)

    def test_reexport_does_not_create_physical_events(self) -> None:
        capture, session, raw_store, reader, store = build_export_stack(
            self.root, camera=FakeCamera()
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        valid = build_product_label_payload(label_id="A1B2C3D4E5", internal_code="SKU", quantity=1)
        reader.put(_scan_lines(valid))
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        session.stop()
        capture.wait_for_photo_pipeline_idle()
        capture.finish()
        first = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
            export_id="export-a",
        )
        second = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
            export_id="export-b",
        )
        self.assertEqual(raw_store.count_all_receptions(session_id), 1)
        first_parsed = parse_local_inventory_package(first.zip_path.read_bytes())
        second_parsed = parse_local_inventory_package(second.zip_path.read_bytes())
        self.assertEqual(
            [e.event_id for e in first_parsed.raw_events],
            [e.event_id for e in second_parsed.raw_events],
        )

    def test_event_photo_association(self) -> None:
        capture, session, raw_store, reader, store = build_export_stack(
            self.root, camera=FakeCamera()
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("D1|0123456789|SKU|1|X"))
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        self.wait_for(
            lambda: any(
                (event.enrichment or {}).get("capture_photo_id")
                for event in raw_store.merged_events(session_id)
            )
        )
        session.stop()
        capture.wait_for_photo_pipeline_idle()
        capture.finish()
        result = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
        )
        parsed = parse_local_inventory_package(result.zip_path.read_bytes())
        self.assertEqual(len(parsed.raw_events), 1)
        photo_id = parsed.raw_events[0].capture_photo_id
        self.assertTrue(photo_id)
        self.assertIn(photo_id, {p.capture_photo_id for p in parsed.photos})
        self.assertEqual(parsed.raw_events[0].photo_status, "COMPLETE")

    def test_thousand_read_export_recovers_lossless_raw(self) -> None:
        rng = random.Random(735)
        expected: list[bytes] = []
        templates = [
            b"SKU-%04d",
            b"REJECT-%04d",
            b"UNKNOWN-%04d",
            b"AMBIG-%04d",
            b"\xffbinary-%04d",
        ]
        for index in range(1000):
            template = rng.choice(templates)
            payload = template % index
            if expected and rng.random() < 0.22:
                payload = expected[rng.randrange(len(expected))]
            expected.append(payload)

        capture, session, raw_store, reader, store = build_export_stack(
            self.root, camera=None
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        for offset in range(0, 1000, 25):
            reader.put(_scan_lines(*expected[offset : offset + 25]))
        self.wait_for(lambda: session.snapshot()["count"] == 1000, timeout=20.0)
        session.stop()
        capture.finish()
        self.assertEqual(raw_store.count_all_receptions(session_id), 1000)

        result = export_finished_session_package(
            session_store=store,
            photos_root=self.root / "photos",
            output_directory=self.out,
            capture_session_id=session_id,
            context=self.context,
            raw_event_store=raw_store,
        )
        parsed = parse_local_inventory_package(result.zip_path.read_bytes())
        self.assertEqual(parsed.raw_physical_event_count, 1000)
        self.assertEqual(len({e.event_id for e in parsed.raw_events}), 1000)
        self.assertEqual([e.payload_bytes for e in parsed.raw_events], expected)
        self.assertEqual([e.sequence for e in parsed.raw_events], list(range(1, 1001)))
        with zipfile.ZipFile(result.zip_path) as zf:
            self.assertEqual(
                zf.read(RAW_EVENTS_FILENAME),
                (raw_store.root / session_id / "events.jsonl").read_bytes(),
            )
        with zipfile.ZipFile(result.zip_path) as zf:
            manifest = json.loads(zf.read("manifest.json"))
        self.assertEqual(manifest["raw_events"]["physical_event_count"], 1000)
        self.assertLessEqual(
            manifest["summary"]["product_result_count"],
            1000,
        )


if __name__ == "__main__":
    unittest.main()
