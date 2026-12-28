"""P0-02 regression: per-line JSONL parsing survives mid-file UTF-8/JSON corruption."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore

_SESSION = "770e8400-e29b-41d4-a716-4466554400cc"


def _physical_line(seq: int, event_id: str) -> str:
    return json.dumps(
        {
            "record_type": "PHYSICAL",
            "event_id": event_id,
            "sequence": seq,
            "scanner_sequence": seq,
            "received_at_utc": "t",
            "payload_text": f"code{seq}",
            "payload_bytes_b64": "",
            "payload_utf8_valid": True,
        },
        separators=(",", ":"),
    )


class RawUtf8CorruptionParseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.store = RawCaptureEventStore(self.root, "device")
        self.events = self.root / _SESSION / "events.jsonl"

    def _bootstrap(self) -> None:
        meta = {
            "capture_session_id": _SESSION,
            "device_id": "device",
            "aisle_code": "A",
            "started_at": "t",
            "next_sequence": 10,
        }
        (self.root / _SESSION / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def test_recovers_valid_rows_around_invalid_utf8_line(self) -> None:
        blob = (
            (_physical_line(1, "e1") + "\n").encode("utf-8")
            + b"\xff\xfe{bad\n"
            + (_physical_line(3, "e3") + "\n").encode("utf-8")
            + (_physical_line(4, "e4") + "\n").encode("utf-8")
        )
        self.events.parent.mkdir(parents=True)
        self.events.write_bytes(blob)
        self._bootstrap()
        self.store.resume_session(_SESSION)
        integrity = self.store._parse_jsonl_locked(_SESSION)
        self.assertEqual(set(integrity.physical_rows), {"e1", "e3", "e4"})
        self.assertGreaterEqual(len(integrity.parse_errors), 1)
        self.assertEqual(self.store.count_physical_events(_SESSION), 3)
        forensic = list((self.root / _SESSION / "forensic").glob("jsonl_line_error_*.bin"))
        self.assertGreaterEqual(len(forensic), 1)

    def test_base64_binary_payload_still_physical(self) -> None:
        raw = b"\xc0\xff\xee"
        line = json.dumps(
            {
                "record_type": "PHYSICAL",
                "event_id": "bin1",
                "sequence": 1,
                "scanner_sequence": 1,
                "received_at_utc": "t",
                "payload_text": None,
                "payload_bytes_b64": base64.b64encode(raw).decode("ascii"),
                "payload_utf8_valid": False,
            },
            separators=(",", ":"),
        )
        self.events.parent.mkdir(parents=True)
        self.events.write_text(line + "\n", encoding="utf-8")
        self._bootstrap()
        self.store.resume_session(_SESSION)
        self.assertEqual(self.store.count_physical_events(_SESSION), 1)

    def test_incremental_index_after_corrupt_segment(self) -> None:
        blob = (
            (_physical_line(1, "e1") + "\n").encode("utf-8")
            + b"{not-json}\n"
            + (_physical_line(2, "e2") + "\n").encode("utf-8")
        )
        self.events.parent.mkdir(parents=True)
        self.events.write_bytes(blob)
        self._bootstrap()
        reopened = RawCaptureEventStore(self.root, "device")
        reopened.resume_session(_SESSION)
        stats = reopened.counters_snapshot(_SESSION)
        self.assertEqual(stats["physical_count"], 2)
        self.assertGreaterEqual(stats["parse_error_count"], 1)