"""P1-02 regression: backward block reads assemble JSONL split across chunks."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore

_SESSION = "880e8400-e29b-41d4-a716-4466554400dd"


def _physical_line(seq: int, event_id: str, extra: str = "") -> str:
    return json.dumps(
        {
            "record_type": "PHYSICAL",
            "event_id": event_id,
            "sequence": seq,
            "scanner_sequence": seq,
            "received_at_utc": "t",
            "payload_text": f"c{seq}{extra}",
            "payload_bytes_b64": "",
            "payload_utf8_valid": True,
        },
        separators=(",", ":"),
    )


def _enrichment(event_id: str, label: str) -> str:
    return json.dumps(
        {
            "record_type": "ENRICHMENT",
            "event_id": event_id,
            "received_at_utc": "t",
            "recognition_status": "ACCEPTED",
            "matched_label": label,
        },
        separators=(",", ":"),
    )


def _canonical_physical_ids(store: RawCaptureEventStore, session: str) -> list[str]:
    integrity = store._parse_jsonl_locked(session)
    return [
        event_id
        for event_id in integrity.reception_order
        if event_id in integrity.physical_rows
    ]


class RawBlockBoundaryReaderTests(unittest.TestCase):
    def test_split_line_at_block_boundary_matches_canonical(self) -> None:
        root = Path(tempfile.mkdtemp())
        window = 64
        store = RawCaptureEventStore(root, "device", reverse_scan_window=window)
        lines = [_physical_line(i, f"e{i}", extra=("×" * 40)) + "\n" for i in range(1, 25)]
        lines.append(_physical_line(25, "split", extra=("π" * 80)) + "\n")
        lines.append(_enrichment("split", "LBL") + "\n")
        payload = "".join(lines).encode("utf-8")
        session_dir = root / _SESSION
        session_dir.mkdir(parents=True)
        (session_dir / "events.jsonl").write_bytes(payload)
        (session_dir / "meta.json").write_text(
            json.dumps(
                {
                    "capture_session_id": _SESSION,
                    "device_id": "device",
                    "aisle_code": "A",
                    "started_at": "t",
                    "next_sequence": 99,
                }
            ),
            encoding="utf-8",
        )
        store.resume_session(_SESSION)
        canonical = _canonical_physical_ids(store, _SESSION)
        merged = store.recent_merged_physical(_SESSION, limit=len(canonical))
        seen = [m.event_id for m in merged]
        self.assertEqual(seen, list(reversed(canonical)))
        self.assertIn("split", seen)

    def test_utf8_multibyte_split_across_blocks(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "device", reverse_scan_window=32)
        text = "café-" + ("é" * 30)
        line = _physical_line(1, "utf8", extra=text) + "\n"
        session_dir = root / _SESSION
        session_dir.mkdir(parents=True)
        (session_dir / "events.jsonl").write_bytes(line.encode("utf-8"))
        (session_dir / "meta.json").write_text(
            json.dumps(
                {
                    "capture_session_id": _SESSION,
                    "device_id": "device",
                    "aisle_code": "A",
                    "started_at": "t",
                    "next_sequence": 2,
                }
            ),
            encoding="utf-8",
        )
        store.resume_session(_SESSION)
        merged = store.recent_merged_physical(_SESSION, limit=1)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].event_id, "utf8")