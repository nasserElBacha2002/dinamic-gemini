"""Regression: RAW monitor pagination order and completeness."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raw_capture_store import RawCaptureEventStore

_SESSION = "990e8400-e29b-41d4-a716-4466554400ee"


def _physical(seq: int, event_id: str) -> str:
    return json.dumps(
        {
            "record_type": "PHYSICAL",
            "event_id": event_id,
            "sequence": seq,
            "scanner_sequence": seq,
            "received_at_utc": f"t{seq}",
            "payload_text": f"code{seq}",
            "payload_bytes_b64": "",
            "payload_utf8_valid": True,
        },
        separators=(",", ":"),
    )


def _enrichment(event_id: str) -> str:
    return json.dumps(
        {
            "record_type": "ENRICHMENT",
            "event_id": event_id,
            "recorded_at_utc": "t",
            "classification": "ACCEPTED",
        },
        separators=(",", ":"),
    )


def _write_file(store_root: Path, lines: list[str]) -> RawCaptureEventStore:
    session_dir = store_root / _SESSION
    session_dir.mkdir(parents=True)
    (session_dir / "events.jsonl").write_text("".join(lines), encoding="utf-8")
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
    store = RawCaptureEventStore(store_root, "device")
    store.resume_session(_SESSION)
    return store


class RawPaginationTests(unittest.TestCase):
    def test_pages_newest_first_without_duplicates(self) -> None:
        root = Path(tempfile.mkdtemp())
        phys = [_physical(i, f"e{i}") + "\n" for i in range(1, 7)]
        store = _write_file(root, phys)
        page_size = 3
        seen: list[str] = []
        for page in range(3):
            offset = page * page_size
            _, events = store.merged_physical_page(
                _SESSION, offset=offset, limit=page_size
            )
            seen.extend(e.event_id for e in events)
        self.assertEqual(seen, ["e6", "e5", "e4", "e3", "e2", "e1"])
        self.assertEqual(len(seen), len(set(seen)))

    def test_partial_last_page_and_offset_past_end(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = _write_file(root, [_physical(i, f"e{i}") + "\n" for i in range(1, 5)])
        total, page = store.merged_physical_page(_SESSION, offset=0, limit=3)
        self.assertEqual(total, 4)
        self.assertEqual([e.event_id for e in page], ["e4", "e3", "e2"])
        _, tail = store.merged_physical_page(_SESSION, offset=3, limit=3)
        self.assertEqual([e.event_id for e in tail], ["e1"])
        _, empty = store.merged_physical_page(_SESSION, offset=10, limit=3)
        self.assertEqual(empty, [])

    def test_recent_feed_matches_newest_window(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = _write_file(root, [_physical(i, f"e{i}") + "\n" for i in range(1, 11)])
        recent = store.recent_merged_physical(_SESSION, limit=5)
        self.assertEqual([e.event_id for e in recent], ["e10", "e9", "e8", "e7", "e6"])

    def test_heavy_enrichment_still_pages_all_physical(self) -> None:
        root = Path(tempfile.mkdtemp())
        lines: list[str] = []
        for i in range(1, 11):
            eid = f"e{i}"
            for _ in range(12):
                lines.append(_enrichment(eid) + "\n")
            lines.append(_physical(i, eid) + "\n")
        store = _write_file(root, lines)
        collected: list[str] = []
        offset = 0
        limit = 4
        while True:
            _, page = store.merged_physical_page(_SESSION, offset=offset, limit=limit)
            if not page:
                break
            collected.extend(e.event_id for e in page)
            offset += limit
        self.assertEqual(collected, [f"e{i}" for i in range(10, 0, -1)])

    def test_walk_all_pages_matches_canonical_physical(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = _write_file(root, [_physical(i, f"e{i}") + "\n" for i in range(1, 21)])
        integrity = store._parse_jsonl_locked(_SESSION)
        canonical = [
            integrity.physical_rows[eid]["sequence"]
            for eid in integrity.reception_order
            if eid in integrity.physical_rows
        ]
        paged: list[int] = []
        offset = 0
        limit = 7
        while True:
            _, page = store.merged_physical_page(_SESSION, offset=offset, limit=limit)
            if not page:
                break
            paged.extend(e.sequence for e in page)
            offset += limit
        self.assertEqual(paged, sorted(canonical, reverse=True))
        self.assertEqual(len(paged), len(canonical))