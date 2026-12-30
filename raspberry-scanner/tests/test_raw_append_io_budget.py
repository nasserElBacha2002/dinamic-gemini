"""P1-01: append must not read the full JSONL history each time."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore


class RawAppendIoBudgetTests(unittest.TestCase):
    def test_append_does_not_read_entire_history(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "device")
        session_id = "550e8400-e29b-41d4-a716-4466554400bb"
        store.begin_session(
            capture_session_id=session_id,
            aisle_code="A",
            started_at="t",
            inventory_id=None,
            aisle_id=None,
            client_id=None,
            supplier_id=None,
        )
        for i in range(300):
            store.append_physical_event(
                scanner_sequence=i,
                payload=f"x-{i}".encode(),
                received_at_utc="t",
                received_at_monotonic=float(i),
            )
        size = (root / session_id / "events.jsonl").stat().st_size
        store.reset_diagnostic_bytes_read()
        store.append_physical_event(
            scanner_sequence=999,
            payload=b"tail",
            received_at_utc="t",
            received_at_monotonic=999.0,
        )
        read = store.diagnostic_bytes_read()
        self.assertLess(read, size // 2)
        self.assertLess(read, 1024 * 1024)


if __name__ == "__main__":
    unittest.main()