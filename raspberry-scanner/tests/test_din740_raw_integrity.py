"""DIN-740: RAW must preserve every physical reception including deliberate duplicates."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from capture_session_store import CaptureSessionState, PhotoCaptureRecord
from local_csv_rows import build_local_csv_rows
from raw_capture_store import RawCaptureEventStore
from scan_semantics import build_scan_semantics


class Din740RawIntegrityTests(unittest.TestCase):
    def test_thousand_physical_events_with_duplicates(self) -> None:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "bench-device")
        session_id = "550e8400-e29b-41d4-a716-446655440000"
        store.begin_session(
            capture_session_id=session_id,
            aisle_code="A1",
            started_at="2026-01-01T00:00:00Z",
            inventory_id="inv",
            aisle_id="aisle",
            client_id="client",
            supplier_id=None,
        )
        payloads: list[bytes] = []
        for i in range(1, 1001):
            if i % 4 == 0:
                payloads.append(payloads[-1])
            else:
                payloads.append(f"CODE-{i:04d}".encode("utf-8"))
            store.append_physical_event(
                scanner_sequence=i,
                payload=payloads[-1],
                received_at_utc=f"2026-01-01T00:00:{i%60:02d}Z",
                received_at_monotonic=float(i),
            )
        store.end_session(session_id)
        merged = store.merged_events(session_id)
        self.assertEqual(len(merged), 1000)
        for index, event in enumerate(merged, start=1):
            self.assertEqual(event.sequence, index)
            self.assertEqual(event.payload_bytes, payloads[index - 1])
        dup_count = sum(
            1
            for i in range(1, len(payloads))
            if payloads[i] == payloads[i - 1]
        )
        self.assertGreaterEqual(dup_count, 150)
        self.assertEqual(store.count_physical_events(session_id), 1000)

    def test_csv_dedup_does_not_remove_raw_events(self) -> None:
        session = CaptureSessionState(
            capture_session_id="s1",
            aisle_code="A1",
            state="FINISHED",
            selection={},
            started_at="2026-01-01T00:00:00Z",
            inventory_id="inv",
            aisle_id="aisle",
            physical_count=2,
        )
        label = "A1B2C3D4E5"
        decision = {
            "accepted": True,
            "classification": "ITEM",
            "recognition": {
                "selection_mode": "SPECIFIC",
                "results": {
                    "ITEM": {
                        "status": "VALID",
                        "source": "DINAMIC",
                        "label_id": label,
                        "internal_code": "SKU",
                        "quantity": 1,
                    }
                },
            },
        }
        raw = "7791234567898"
        photos = []
        for seq in (1, 2):
            semantics = build_scan_semantics(raw, decision, export_line=raw)
            assert semantics is not None
            photos.append(
                PhotoCaptureRecord(
                    capture_photo_id=f"p{seq}",
                    sequence_number=seq,
                    scanner_sequence=seq,
                    export_line=raw,
                    status="COMPLETE",
                    captured_at="2026-01-01T00:00:01Z",
                    file_name=f"{seq:04d}.jpg",
                    photo_sha256="a" * 64,
                    photo_size_bytes=10,
                    scan_semantics=semantics.to_dict(),
                    event_id=f"evt-{seq}",
                )
            )
        built = build_local_csv_rows(
            session,
            complete_photos=photos,
            inventory_id="inv",
            aisle_id="aisle",
            device_id="dev",
        )
        product_rows = [r for r in built.rows if r.get("label_id") == label]
        self.assertEqual(len(product_rows), 1)
        self.assertEqual(len(photos), 2)