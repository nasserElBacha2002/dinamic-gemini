"""P0-01 / P0-02: RAW stats reconciliation and JSONL recovery."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore


_SESSION = "550e8400-e29b-41d4-a716-446655440099"


def _begin(store: RawCaptureEventStore) -> None:
    store.begin_session(
        capture_session_id=_SESSION,
        aisle_code="A1",
        started_at="2026-01-01T00:00:00Z",
        inventory_id="inv",
        aisle_id="aisle",
        client_id="client",
        supplier_id=None,
    )


class RawStatsRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.store = RawCaptureEventStore(self.root, "device")

    def _events_path(self) -> Path:
        return self.root / _SESSION / "events.jsonl"

    def _stats_path(self) -> Path:
        return self.root / _SESSION / "stats.json"

    def test_stats_missing_after_physical_persisted(self) -> None:
        _begin(self.store)
        for i in range(10):
            self.store.append_physical_event(
                scanner_sequence=i,
                payload=b"X",
                received_at_utc="2026-01-01T00:00:00Z",
                received_at_monotonic=float(i),
            )
        self._stats_path().unlink()
        reopened = RawCaptureEventStore(self.root, "device")
        self.assertEqual(reopened.count_physical_events(_SESSION), 10)

    def test_stale_stats_reconciled_after_crash_before_bump(self) -> None:
        _begin(self.store)
        self.store.append_physical_event(
            scanner_sequence=1,
            payload=b"A",
            received_at_utc="2026-01-01T00:00:00Z",
            received_at_monotonic=1.0,
        )
        stats = json.loads(self._stats_path().read_text(encoding="utf-8"))
        stats["physical_count"] = 0
        stats["indexed_bytes"] = 0
        self._stats_path().write_text(json.dumps(stats), encoding="utf-8")
        self.assertEqual(self.store.count_physical_events(_SESSION), 1)

    def test_corrupt_stats_json_rebuilt(self) -> None:
        _begin(self.store)
        self.store.append_physical_event(
            scanner_sequence=1,
            payload=b"A",
            received_at_utc="2026-01-01T00:00:00Z",
            received_at_monotonic=1.0,
        )
        self._stats_path().write_text("{not-json", encoding="utf-8")
        self.assertEqual(self.store.count_physical_events(_SESSION), 1)

    def test_incomplete_tail_recover_and_append(self) -> None:
        directory = self.root / _SESSION
        directory.mkdir(parents=True)
        line1 = json.dumps(
            {
                "record_type": "PHYSICAL",
                "event_id": "e1",
                "sequence": 1,
                "scanner_sequence": 1,
                "received_at_utc": "t",
                "payload_text": "A",
                "payload_bytes_b64": "QQ==",
                "payload_utf8_valid": True,
            },
            separators=(",", ":"),
        )
        line2_partial = (
            json.dumps(
                {"record_type": "PHYSICAL", "event_id": "e2", "sequence": 2},
                separators=(",", ":"),
            )
            + ',"trunc":'
        )
        self._events_path().write_text(line1 + "\n" + line2_partial, encoding="utf-8")
        (directory / "meta.json").write_text(
            json.dumps(
                {
                    "capture_session_id": _SESSION,
                    "device_id": "device",
                    "aisle_code": "A1",
                    "started_at": "t",
                    "next_sequence": 3,
                }
            ),
            encoding="utf-8",
        )
        store = RawCaptureEventStore(self.root, "device")
        store.resume_session(_SESSION)
        self.assertEqual(store.count_physical_events(_SESSION), 1)
        store.append_physical_event(
            scanner_sequence=3,
            payload=b"B",
            received_at_utc="2026-01-01T00:00:01Z",
            received_at_monotonic=3.0,
        )
        self.assertEqual(store.count_physical_events(_SESSION), 2)
        text = self._events_path().read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(text.count("\n"), 2)
        forensic = list((directory / "forensic").glob("incomplete_jsonl_tail_*.bin"))
        self.assertTrue(forensic)

    def test_resume_after_reopen_with_new_reads(self) -> None:
        _begin(self.store)
        self.store.append_physical_event(
            scanner_sequence=1,
            payload=b"same",
            received_at_utc="t",
            received_at_monotonic=1.0,
        )
        self.store.append_physical_event(
            scanner_sequence=2,
            payload=b"same",
            received_at_utc="t",
            received_at_monotonic=2.0,
        )
        reopened = self.store.reopen_for_tests(_SESSION)
        reopened.append_physical_event(
            scanner_sequence=3,
            payload=b"same",
            received_at_utc="t",
            received_at_monotonic=3.0,
        )
        self.assertEqual(reopened.count_physical_events(_SESSION), 3)

    def test_enrichment_does_not_increment_physical(self) -> None:
        _begin(self.store)
        event_id = self.store.append_physical_event(
            scanner_sequence=1,
            payload=b"x",
            received_at_utc="t",
            received_at_monotonic=1.0,
        )
        self.store.append_enrichment(event_id, scanner_sequence=1, decision=None)
        stats = self.store.load_stats(_SESSION)
        self.assertEqual(stats.physical_count, 1)
        self.assertEqual(stats.enrichment_count, 1)

    def test_concurrent_stats_reads_during_append(self) -> None:
        _begin(self.store)
        stop = threading.Event()
        errors: list[Exception] = []

        def reader() -> None:
            try:
                while not stop.is_set():
                    count = self.store.count_physical_events(_SESSION)
                    if count < 0:
                        raise AssertionError("negative count")
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        for i in range(200):
            self.store.append_physical_event(
                scanner_sequence=i,
                payload=f"n-{i}".encode(),
                received_at_utc="t",
                received_at_monotonic=float(i),
            )
        stop.set()
        thread.join(timeout=5)
        self.assertEqual([], errors)
        self.assertEqual(self.store.count_physical_events(_SESSION), 200)

    def test_export_bytes_after_recovery(self) -> None:
        _begin(self.store)
        for i in range(5):
            self.store.append_physical_event(
                scanner_sequence=i,
                payload=f"c-{i}".encode(),
                received_at_utc="t",
                received_at_monotonic=float(i),
            )
        exported = self.store.export_jsonl_bytes(_SESSION)
        self.assertIn(b"PHYSICAL", exported)
        self.assertEqual(exported.count(b"\n"), 5)


if __name__ == "__main__":
    unittest.main()