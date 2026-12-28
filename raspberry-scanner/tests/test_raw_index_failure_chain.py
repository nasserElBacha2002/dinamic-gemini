"""P0-02: reconcile after stats failures without losing count of prior appends."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore


class RawIndexFailureChainTests(unittest.TestCase):
    def test_two_appends_with_failed_stats_bump_between(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "device")
        session_id = "550e8400-e29b-41d4-a716-4466554400cc"
        store.begin_session(
            capture_session_id=session_id,
            aisle_code="A",
            started_at="t",
            inventory_id=None,
            aisle_id=None,
            client_id=None,
            supplier_id=None,
        )
        calls = {"n": 0}
        original = store._write_stats_locked

        def flaky_write(sid: str, stats) -> None:  # type: ignore[no-untyped-def]
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated stats fsync failure")
            original(sid, stats)

        with patch.object(store, "_write_stats_locked", side_effect=flaky_write):
            store.append_physical_event(
                scanner_sequence=1,
                payload=b"a",
                received_at_utc="t",
                received_at_monotonic=1.0,
            )
        store.append_physical_event(
            scanner_sequence=2,
            payload=b"b",
            received_at_utc="t",
            received_at_monotonic=2.0,
        )
        self.assertEqual(store.count_physical_events(session_id), 2)

    def test_corrupt_stats_types_reset_safely(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "device")
        session_id = "550e8400-e29b-41d4-a716-4466554400cd"
        store.begin_session(
            capture_session_id=session_id,
            aisle_code="A",
            started_at="t",
            inventory_id=None,
            aisle_id=None,
            client_id=None,
            supplier_id=None,
        )
        store.append_physical_event(
            scanner_sequence=1,
            payload=b"z",
            received_at_utc="t",
            received_at_monotonic=1.0,
        )
        stats_path = root / session_id / "stats.json"
        stats_path.write_text('{"physical_count": -3, "indexed_bytes": 99999}', encoding="utf-8")
        self.assertEqual(store.count_physical_events(session_id), 1)


if __name__ == "__main__":
    unittest.main()