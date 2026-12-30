"""P0-01 regression: large incomplete JSONL tails must not wipe valid prefix."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore

_SESSION = "660e8400-e29b-41d4-a716-4466554400bb"


def _physical_line(seq: int, event_id: str, payload: str = "c") -> str:
    return json.dumps(
        {
            "record_type": "PHYSICAL",
            "event_id": event_id,
            "sequence": seq,
            "scanner_sequence": seq,
            "received_at_utc": "t",
            "payload_text": f"{payload}{seq}",
            "payload_bytes_b64": "",
            "payload_utf8_valid": True,
        },
        separators=(",", ":"),
    )


def _write_session(events: bytes) -> tuple[Path, RawCaptureEventStore]:
    root = Path(tempfile.mkdtemp())
    events_path = root / _SESSION / "events.jsonl"
    events_path.parent.mkdir(parents=True)
    events_path.write_bytes(events)
    meta = {
        "capture_session_id": _SESSION,
        "device_id": "device",
        "aisle_code": "A",
        "started_at": "t",
        "next_sequence": 99,
    }
    (root / _SESSION / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    store = RawCaptureEventStore(root, "device")
    return events_path, store


class RawLargeTailRecoveryTests(unittest.TestCase):
    def test_prefix_preserved_when_incomplete_tail_exceeds_256k(self) -> None:
        good = (_physical_line(1, "e1") + "\n").encode("utf-8")
        incomplete = b"X" * (300 * 1024)
        events_path, store = _write_session(good + incomplete)
        prefix_hash = hashlib.sha256(good).hexdigest()
        store.resume_session(_SESSION)
        after = events_path.read_bytes()
        self.assertEqual(hashlib.sha256(after).hexdigest(), prefix_hash)
        self.assertEqual(store.count_physical_events(_SESSION), 1)
        forensic = list((events_path.parent / "forensic").glob("incomplete_jsonl_tail_*.bin"))
        self.assertEqual(len(forensic), 1)
        self.assertEqual(forensic[0].read_bytes(), incomplete)

    def test_many_valid_lines_large_corrupt_tail(self) -> None:
        lines = "".join(_physical_line(i, f"e{i}") + "\n" for i in range(1, 51))
        good = lines.encode("utf-8")
        incomplete = b"{" + b"z" * (520 * 1024)
        events_path, store = _write_session(good + incomplete)
        store.resume_session(_SESSION)
        self.assertEqual(events_path.read_bytes(), good)
        self.assertEqual(store.count_physical_events(_SESSION), 50)

    def test_valid_record_larger_than_block_without_interior_newline(self) -> None:
        big_payload = "p" * (400 * 1024)
        line = _physical_line(1, "big", payload=big_payload) + "\n"
        events_path, store = _write_session(line.encode("utf-8"))
        store.resume_session(_SESSION)
        self.assertEqual(store.count_physical_events(_SESSION), 1)

    def test_recovery_idempotent_after_forensic_persisted(self) -> None:
        good = (_physical_line(1, "e1") + "\n").encode("utf-8")
        incomplete = b"partial-bytes"
        events_path, store = _write_session(good + incomplete)
        store.resume_session(_SESSION)
        first_size = events_path.stat().st_size
        store.reopen_for_tests(_SESSION).resume_session(_SESSION)
        self.assertEqual(events_path.stat().st_size, first_size)
        self.assertEqual(store.count_physical_events(_SESSION), 1)

    def test_forensic_failure_prevents_truncation(self) -> None:
        good = (_physical_line(1, "e1") + "\n").encode("utf-8")
        incomplete = b"not-json"
        events_path, store = _write_session(good + incomplete)
        original = events_path.read_bytes()
        with mock.patch.object(
            store, "_persist_forensic_blob_locked", side_effect=OSError("disk-full")
        ):
            with self.assertRaises(OSError):
                store._recover_jsonl_tail_locked(_SESSION)
        self.assertEqual(events_path.read_bytes(), original)