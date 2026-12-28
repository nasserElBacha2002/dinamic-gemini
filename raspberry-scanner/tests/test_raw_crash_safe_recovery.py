"""P0-01: non-destructive JSONL tail recovery."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore


_SESSION = "550e8400-e29b-41d4-a716-4466554400aa"


def _physical_line(seq: int, event_id: str) -> str:
    return json.dumps(
        {
            "record_type": "PHYSICAL",
            "event_id": event_id,
            "sequence": seq,
            "scanner_sequence": seq,
            "received_at_utc": "t",
            "payload_text": f"c{seq}",
            "payload_bytes_b64": "",
            "payload_utf8_valid": True,
        },
        separators=(",", ":"),
    )


class RawCrashSafeRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.store = RawCaptureEventStore(self.root, "device")
        self.events = self.root / _SESSION / "events.jsonl"

    def test_valid_json_without_newline_gets_newline_only(self) -> None:
        line = _physical_line(1, "e1")
        self.events.parent.mkdir(parents=True)
        self.events.write_bytes(line.encode("utf-8"))
        before_hash = hashlib.sha256(self.events.read_bytes()).hexdigest()
        meta = {
            "capture_session_id": _SESSION,
            "device_id": "device",
            "aisle_code": "A",
            "started_at": "t",
            "next_sequence": 2,
        }
        (self.root / _SESSION / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        self.store.resume_session(_SESSION)
        after = self.events.read_bytes()
        self.assertTrue(after.endswith(b"\n"))
        self.assertTrue(after.startswith(line.encode("utf-8")))
        self.assertEqual(hashlib.sha256(line.encode("utf-8")).hexdigest(), hashlib.sha256(line.encode()).hexdigest())
        self.assertNotEqual(before_hash, hashlib.sha256(after).hexdigest())
        self.assertEqual(self.store.count_physical_events(_SESSION), 1)
        self.assertEqual(list((self.root / _SESSION / "forensic").glob("*")), [])

    def test_truncated_tail_preserves_prefix_bytes(self) -> None:
        line1 = _physical_line(1, "e1") + "\n"
        bad = line1 + _physical_line(2, "e2")[:-5]
        self.events.parent.mkdir(parents=True)
        self.events.write_bytes(bad.encode("utf-8"))
        prefix_hash = hashlib.sha256(line1.encode("utf-8")).hexdigest()
        (self.root / _SESSION / "meta.json").write_text(
            json.dumps(
                {
                    "capture_session_id": _SESSION,
                    "device_id": "device",
                    "aisle_code": "A",
                    "started_at": "t",
                    "next_sequence": 3,
                }
            ),
            encoding="utf-8",
        )
        self.store.resume_session(_SESSION)
        preserved = self.events.read_bytes()
        self.assertEqual(hashlib.sha256(preserved).hexdigest(), prefix_hash)
        self.assertTrue(list((self.root / _SESSION / "forensic").glob("*.bin")))
        self.assertEqual(self.store.count_physical_events(_SESSION), 1)


if __name__ == "__main__":
    unittest.main()