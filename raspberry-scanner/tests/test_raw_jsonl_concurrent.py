import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore


class RawJsonlConcurrentTests(unittest.TestCase):
    def test_append_while_reading(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "device")
        session_id = "550e8400-e29b-41d4-a716-446655440000"
        store.begin_session(
            capture_session_id=session_id,
            aisle_code="A1",
            started_at="2026-01-01T00:00:00Z",
            inventory_id="inv",
            aisle_id="aisle",
            client_id="c",
            supplier_id=None,
        )
        stop = threading.Event()
        errors: list[Exception] = []

        def reader() -> None:
            try:
                while not stop.is_set():
                    store.count_physical_events(session_id)
                    store.recent_merged_physical(session_id, limit=3)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        for i in range(100):
            store.append_physical_event(
                scanner_sequence=i,
                payload=f"code-{i}".encode(),
                received_at_utc="2026-01-01T00:00:00Z",
                received_at_monotonic=float(i),
            )
        stop.set()
        thread.join(timeout=5)
        self.assertEqual([], errors)
        self.assertEqual(store.count_physical_events(session_id), 100)

    def test_incomplete_tail_detected(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "device")
        session_id = "550e8400-e29b-41d4-a716-446655440001"
        directory = root / session_id
        directory.mkdir(parents=True)
        line = json.dumps(
            {"record_type": "PHYSICAL", "event_id": "e1", "sequence": 1},
            separators=(",", ":"),
        )
        (directory / "events.jsonl").write_text(line, encoding="utf-8")
        report = store.integrity_report(session_id)
        self.assertTrue(report.get("incomplete_tail"))