"""Regression: export valid RAW after on-disk corruption + forensic idempotency."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore
from raw_events_export import load_raw_events_export

_SESSION = "aa0e8400-e29b-41d4-a716-4466554400ff"


def _physical(seq: int, event_id: str, code: str) -> str:
    return json.dumps(
        {
            "record_type": "PHYSICAL",
            "event_id": event_id,
            "sequence": seq,
            "scanner_sequence": seq,
            "received_at_utc": "t",
            "payload_text": code,
            "payload_bytes_b64": "",
            "payload_utf8_valid": True,
        },
        separators=(",", ":"),
    )


class RawRecoveredExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.store = RawCaptureEventStore(self.root, "device")
        self.session_dir = self.root / _SESSION
        self.session_dir.mkdir(parents=True)

    def _bootstrap_meta(self) -> None:
        (self.session_dir / "meta.json").write_text(
            json.dumps(
                {
                    "capture_session_id": _SESSION,
                    "device_id": "device",
                    "aisle_code": "A",
                    "started_at": "t",
                    "next_sequence": 20,
                }
            ),
            encoding="utf-8",
        )

    def test_clean_export_is_byte_identical(self) -> None:
        lines = [_physical(i, f"e{i}", f"c{i}") + "\n" for i in range(1, 4)]
        raw = "".join(lines).encode("utf-8")
        (self.session_dir / "events.jsonl").write_bytes(raw)
        self._bootstrap_meta()
        self.store.resume_session(_SESSION)
        export = load_raw_events_export(
            self.store,
            _SESSION,
            included_photo_ids=frozenset(),
            missing_photo_ids=frozenset(),
        )
        assert export is not None
        self.assertFalse(export.integrity_recovered)
        self.assertEqual(export.jsonl_bytes, raw)

    def test_corrupt_middle_exports_all_valid_physical(self) -> None:
        blob = (
            (_physical(1, "e1", "c1") + "\n").encode("utf-8")
            + b"{bad-json\n"
            + (_physical(3, "e3", "c3") + "\n").encode("utf-8")
            + (_physical(4, "e4", "c4") + "\n").encode("utf-8")
        )
        (self.session_dir / "events.jsonl").write_bytes(blob)
        self._bootstrap_meta()
        self.store.resume_session(_SESSION)
        export = load_raw_events_export(
            self.store,
            _SESSION,
            included_photo_ids=frozenset(),
            missing_photo_ids=frozenset(),
        )
        assert export is not None
        self.assertTrue(export.integrity_recovered)
        self.assertEqual(export.physical_event_count, 3)
        self.assertEqual(
            [e.payload_bytes.decode() for e in export.merged_events],
            ["c1", "c3", "c4"],
        )
        self.assertEqual(export.source_parse_error_count, 1)

    def test_repeated_parse_does_not_multiply_forensic_files(self) -> None:
        blob = (_physical(1, "e1", "c1") + "\n").encode("utf-8") + b"\xffbad\n"
        (self.session_dir / "events.jsonl").write_bytes(blob)
        self._bootstrap_meta()
        self.store.resume_session(_SESSION)
        self.store._parse_jsonl_locked(_SESSION)
        self.store._parse_jsonl_locked(_SESSION)
        self.store.build_export_jsonl_bytes(_SESSION)
        forensic = list((self.session_dir / "forensic").glob("jsonl_line_error_*.bin"))
        self.assertEqual(len(forensic), 1)