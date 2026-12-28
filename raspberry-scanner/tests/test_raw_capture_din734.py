"""DIN-734: lossless RAW capture persistence and integrity tests."""

from __future__ import annotations

import json
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from camera import FakeCamera
from capture import CaptureError, CaptureService
from capture_session_store import CaptureSessionStore
from inventory_context_fixture import install_test_inventory_context
from raw_capture_store import RawCaptureEventStore, RawCapturePersistenceError
from scanner_service import (
    RawScanLine,
    ScannerSession,
    SerialTransportError,
)
from scanner_test_isolation import (
    cleanup_all_registered_scanner_stacks,
    register_scanner_test_stack,
)

def _scan_lines(*payloads: bytes | str) -> list[RawScanLine]:
    now = time.time()
    mono = time.monotonic()
    lines: list[RawScanLine] = []
    for item in payloads:
        payload = item if isinstance(item, bytes) else item.encode("utf-8")
        lines.append(RawScanLine(payload=payload, received_at=now, received_at_monotonic=mono))
    return lines


class QueueReader:
    def __init__(self) -> None:
        import queue

        self._queue: queue.Queue[list[RawScanLine] | Exception] = queue.Queue()

    def put(self, value: list[RawScanLine] | Exception) -> None:
        self._queue.put(value)

    def read(self, timeout_seconds: float) -> list[RawScanLine]:
        import queue

        try:
            item = self._queue.get(timeout=timeout_seconds)
        except queue.Empty:
            return []
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        return


class FakeRecognition:
    def __init__(self, client_id: str = "client-a", supplier_id: str = "supplier-a") -> None:
        self.value = {
            "selection_mode": "SPECIFIC" if supplier_id else "ALL",
            "client_id": client_id,
            "supplier_id": supplier_id,
        }

    def selection(self):
        return self.value

    def process(self, raw: str) -> dict[str, object]:
        if raw.startswith("REJECT"):
            return {"accepted": False, "classification": "REJECTED"}
        if raw.startswith("UNKNOWN"):
            return {
                "accepted": False,
                "classification": "UNKNOWN",
                "recognition": {"results": {}},
            }
        if raw.startswith("AMBIG"):
            return {
                "accepted": False,
                "classification": "AMBIGUOUS",
                "recognition": {"results": {}},
            }
        if raw == "BADPOLICY":
            raise RuntimeError("recognition exploded")
        if raw.startswith("POSITION|"):
            return {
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
            }
        return {
            "accepted": True,
            "classification": "ITEM",
            "recognition": {
                "results": {"ITEM": {"status": "VALID", "source": "DINAMIC"}}
            },
        }


def build_integrated_stack(
    root: Path,
    *,
    camera: FakeCamera | None = None,
) -> tuple[CaptureService, ScannerSession, RawCaptureEventStore, QueueReader]:
    install_test_inventory_context(root, aisle_code="A1", aisle_id="aisle-a1")
    export_dir = root / "exports"
    sessions = CaptureSessionStore(root / "sessions")
    raw_root = root / "raw"
    raw_store = RawCaptureEventStore(raw_root, "test-device")
    recognition = FakeRecognition()
    capture = CaptureService(
        recognition,
        export_dir,
        camera=camera,
        session_store=sessions,
        raw_event_store=raw_store,
        photos_root=root / "photos",
        bind_inventory_context=False,
    )
    reader = QueueReader()
    session = ScannerSession(
        lambda: reader,
        max_readings=50,
        reading_policy=recognition.process,
        raw_capture_handler=capture.ingest_serial_line,
        raw_transport_handler=capture.report_serial_transport_error,
        reading_listener=capture.record,
        listener_error_handler=capture.report_listener_error,
    )
    register_scanner_test_stack(capture, session)
    return capture, session, raw_store, reader


class RawCaptureDin734Tests(unittest.TestCase):
    def wait_for(self, predicate, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("condition not met")

    def wait_for_raw_count(
        self,
        raw_store: RawCaptureEventStore,
        session_id: str,
        expected: int,
        timeout: float = 3.0,
    ) -> None:
        self.wait_for(
            lambda: raw_store.count_all_receptions(session_id) == expected,
            timeout=timeout,
        )

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        cleanup_all_registered_scanner_stacks()

    def test_valid_duplicate_and_rejected_reads_all_persisted(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = capture.snapshot()["capture_session_id"]
        session.start()
        reader.put(_scan_lines("SKU-1", "SKU-1", "REJECT-1", "UNKNOWN-9", "AMBIG-1"))
        self.wait_for(lambda: session.snapshot()["count"] == 5)
        session.stop()
        events = raw_store.merged_events(str(session_id))
        self.assertEqual(len(events), 5)
        self.assertEqual(
            [event.payload_bytes for event in events],
            [b"SKU-1", b"SKU-1", b"REJECT-1", b"UNKNOWN-9", b"AMBIG-1"],
        )
        self.assertEqual(len({event.event_id for event in events}), 5)

    def test_recognition_failure_still_persists_raw(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("BADPOLICY", "SKU-2"))
        self.wait_for(lambda: session.snapshot()["count"] == 2)
        events = raw_store.merged_events(session_id)
        self.assertEqual(len(events), 2)
        self.assertIsNotNone(events[0].enrichment)

    def test_no_camera_still_persists(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root, camera=None)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("SKU-3"))
        self.wait_for_raw_count(raw_store, session_id, 1)
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        self.assertEqual(raw_store.count_all_receptions(session_id), 1)

    def test_persistence_failure_halts_acquisition(self) -> None:
        capture, session, _raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session.start()
        with patch.object(
            RawCaptureEventStore,
            "append_physical_event",
            side_effect=RawCapturePersistenceError("disk full"),
        ):
            reader.put(_scan_lines("SKU-4"))
            self.wait_for(lambda: session.snapshot().get("acquisition_halted"))
        self.assertFalse(capture.snapshot()["state"] == "ACTIVE" and capture.snapshot().get("error") is None)

    def test_session_isolation(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        first_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("ONE"))
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        capture.finish()
        capture.start("A1")
        second_id = str(capture.snapshot()["capture_session_id"])
        reader.put(_scan_lines("TWO"))
        self.wait_for(lambda: session.snapshot()["count"] == 2)
        self.assertEqual(raw_store.count_all_receptions(first_id), 1)
        self.assertEqual(raw_store.count_all_receptions(second_id), 1)

    def test_restart_reopens_raw_log(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("BEFORE"))
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        session.stop()
        reopened = raw_store.reopen_for_tests(session_id)
        self.assertEqual(reopened.count_all_receptions(session_id), 1)
        self.assertEqual(reopened.merged_events(session_id)[0].payload_bytes, b"BEFORE")

    def test_transport_overflow_diagnostic_persisted(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(SerialTransportError("overflow", partial_payload=b"partial"))
        self.wait_for(lambda: raw_store.count_all_receptions(session_id) >= 1)
        events = raw_store.merged_events(session_id)
        self.assertEqual(events[-1].transport_kind, "BUFFER_OVERFLOW")

    def test_no_artificial_duplication_on_single_physical_read(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("ONCE"))
        self.wait_for_raw_count(raw_store, session_id, 1)
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        self.assertEqual(raw_store.count_all_receptions(session_id), 1)

    def test_burst_and_fragmented_serial_preserves_order(self) -> None:
        from scanner_service import SerialLineReader
        from unittest.mock import patch

        reader = SerialLineReader.__new__(SerialLineReader)
        reader._fd = 1
        reader._buffer = bytearray()
        chunks = [b"a", b"b", b"c\n", b"de", b"f\r\n", b"g\nh\n"]
        payloads: list[bytes] = []
        with patch("scanner_service.select.select", return_value=([1], [], [])), patch(
            "scanner_service.os.read", side_effect=chunks
        ):
            for _ in chunks:
                for line in reader.read(0):
                    payloads.append(line.payload)
        self.assertEqual(payloads, [b"abc", b"def", b"g", b"h"])

    def test_thousand_read_integrity_p0(self) -> None:
        rng = random.Random(734)
        expected_payloads: list[bytes] = []
        labels = [
            b"SKU-%04d",
            b"REJECT-%04d",
            b"UNKNOWN-%04d",
            b"AMBIG-%04d",
            b"\xffbinary-%04d",
            b"",
        ]
        for index in range(1000):
            template = rng.choice(labels)
            if template == b"":
                payload = b""
            else:
                payload = template % index
            if expected_payloads and rng.random() < 0.22:
                payload = expected_payloads[rng.randrange(len(expected_payloads))]
            expected_payloads.append(payload)

        capture, session, raw_store, reader = build_integrated_stack(self.root, camera=None)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()

        batch_size = 25
        for offset in range(0, len(expected_payloads), batch_size):
            batch = expected_payloads[offset : offset + batch_size]
            reader.put(_scan_lines(*batch))
        self.wait_for(
            lambda: session.snapshot()["count"] == 1000,
            timeout=15.0,
        )
        session.stop()

        reopened = raw_store.reopen_for_tests(session_id)
        merged = reopened.merged_events(session_id)
        self.assertEqual(len(merged), 1000)
        self.assertEqual(len({event.event_id for event in merged}), 1000)
        self.assertEqual([event.payload_bytes for event in merged], expected_payloads)
        for expected, event in zip(expected_payloads, merged, strict=True):
            self.assertEqual(event.payload_bytes, expected)
        sequences = [event.sequence for event in merged]
        self.assertEqual(sequences, list(range(1, 1001)))

    def test_enrichment_persistence_failure_halts_and_subsequent_scan_not_silent_loss(
        self,
    ) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        calls = 0
        original_append = RawCaptureEventStore.append_enrichment

        def flaky_enrich(store, event_id, **kwargs):
            nonlocal calls
            calls += 1
            if calls >= 2:
                raise RawCapturePersistenceError("enrich disk full")
            return original_append(store, event_id, **kwargs)

        with patch.object(RawCaptureEventStore, "append_enrichment", flaky_enrich):
            reader.put(_scan_lines("SKU-first", "SKU-second"))
            self.wait_for(lambda: session.snapshot()["count"] == 2)
            self.wait_for(
                lambda: bool(
                    capture.snapshot().get("raw_persistence_fatal")
                    or session.snapshot().get("acquisition_halted")
                )
            )
        self.assertTrue(session.snapshot().get("acquisition_halted"))
        self.assertEqual(raw_store.count_all_receptions(session_id), 2)
        reader.put(_scan_lines("SKU-third"))
        time.sleep(0.25)
        self.assertEqual(raw_store.count_all_receptions(session_id), 2)
        self.assertTrue(capture.snapshot().get("raw_persistence_fatal"))

    def test_crash_recovery_next_sequence_from_jsonl(self) -> None:
        root = Path(tempfile.mkdtemp())
        raw_store = RawCaptureEventStore(root / "raw", "dev")
        session_id = "sess-crash"
        raw_store.begin_session(
            capture_session_id=session_id,
            aisle_code="A1",
            started_at="2020-01-01T00:00:00Z",
            inventory_id=None,
            aisle_id=None,
            client_id="c",
            supplier_id=None,
        )
        event_id = raw_store.append_physical_event(
            scanner_sequence=1,
            payload=b"one",
            received_at_utc="2020-01-01T00:00:00Z",
            received_at_monotonic=1.0,
        )
        self.assertTrue(event_id)
        meta_path = raw_store._meta_path(session_id)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["next_sequence"] = 1
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        raw_store.end_session(session_id)
        raw_store.begin_session(
            capture_session_id=session_id,
            aisle_code="A1",
            started_at="2020-01-01T00:00:00Z",
            inventory_id=None,
            aisle_id=None,
            client_id="c",
            supplier_id=None,
        )
        raw_store.append_physical_event(
            scanner_sequence=2,
            payload=b"two",
            received_at_utc="2020-01-01T00:00:01Z",
            received_at_monotonic=2.0,
        )
        sequences = [event.sequence for event in raw_store.merged_events(session_id)]
        self.assertEqual(sequences, [1, 2])

    def test_missing_meta_rebuild_from_jsonl(self) -> None:
        root = Path(tempfile.mkdtemp())
        raw_store = RawCaptureEventStore(root / "raw", "dev")
        session_id = "sess-rebuild"
        raw_store.begin_session(
            capture_session_id=session_id,
            aisle_code="A1",
            started_at="2020-01-01T00:00:00Z",
            inventory_id=None,
            aisle_id=None,
            client_id="c",
            supplier_id=None,
        )
        raw_store.append_physical_event(
            scanner_sequence=1,
            payload=b"keep",
            received_at_utc="2020-01-01T00:00:00Z",
            received_at_monotonic=1.0,
        )
        raw_store._meta_path(session_id).unlink()
        raw_store.end_session(session_id)
        raw_store.begin_session(
            capture_session_id=session_id,
            aisle_code="A1",
            started_at="2020-01-01T00:00:00Z",
            inventory_id=None,
            aisle_id=None,
            client_id="c",
            supplier_id=None,
        )
        self.assertEqual(raw_store.load_meta(session_id).next_sequence, 2)

    def test_export_failed_scan_policy(self) -> None:
        capture, session, raw_store, reader = build_integrated_stack(self.root)
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        reader.put(_scan_lines("SKU-ok"))
        self.wait_for_raw_count(raw_store, session_id, 1)
        self.wait_for(lambda: session.snapshot()["count"] == 1)
        capture.mark_export_failed("export boom")
        before = raw_store.count_all_receptions(session_id)
        self.assertEqual(before, 1)
        reader.put(_scan_lines("SKU-late"))
        self.wait_for(lambda: session.snapshot().get("acquisition_halted"))
        self.assertEqual(raw_store.count_all_receptions(session_id), before)
        self.assertTrue(session.snapshot().get("acquisition_halted"))


if __name__ == "__main__":
    unittest.main()