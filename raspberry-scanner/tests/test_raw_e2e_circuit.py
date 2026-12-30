"""COR-14 / P0-03: serial → RAW → ZIP → parser (backend contract)."""

from __future__ import annotations

import hashlib
import os
import random
import sys
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path

_tests_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(_tests_dir))
sys.path.insert(0, str(_tests_dir.parent))
sys.path.insert(0, str(_tests_dir.parents[1] / "backend"))
sys.modules.setdefault("pyodbc", types.ModuleType("pyodbc"))

from camera import FakeCamera
from local_package_contract import RAW_EVENTS_FILENAME
from session_package_export import SessionPackageExportContext, export_finished_session_package
from src.application.services.local_inventory_package_parser import parse_local_inventory_package
from src.domain.product_labels.format import build_product_label_payload
from test_din735_lossless_package import build_export_stack
from test_raw_capture_din734 import _scan_lines


class RawE2ECircuitTests(unittest.TestCase):
    def wait_for(self, predicate, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("condition not met")

    def test_serial_to_zip_preserves_physical_events(self) -> None:
        root = Path(tempfile.mkdtemp())
        physical_target = int(os.environ.get("DINAMIC_E2E_PHYSICAL_COUNT", "200"))
        capture, session, raw_store, reader, store = build_export_stack(
            root, camera=FakeCamera()
        )
        context = SessionPackageExportContext(
            inventory_id="inventory-1",
            aisle_id="aisle-1",
            device_id="device-rpi-1",
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        rng = random.Random(42)
        payloads: list[bytes] = []
        valid = build_product_label_payload(label_id="A1B2C3D4E5", internal_code="SKU", quantity=1)
        for i in range(physical_target):
            if i % 5 == 0:
                payloads.append(valid)
            elif i % 11 == 0:
                payloads.append(b"REJECT-READ")
            elif i % 13 == 0:
                payloads.append(b"\xff\xfebinary")
            else:
                payloads.append(f"X-{i}-{rng.randint(0, 3)}".encode("utf-8"))
        for batch_start in range(0, len(payloads), 40):
            reader.put(_scan_lines(*payloads[batch_start : batch_start + 40]))
        self.wait_for(
            lambda: raw_store.count_physical_events(session_id) >= physical_target,
            timeout=max(30.0, physical_target * 0.05),
        )
        session.stop()
        capture.wait_for_photo_pipeline_idle()
        capture.finish()
        exported_count = raw_store.count_physical_events(session_id)
        self.assertEqual(exported_count, physical_target)
        result = export_finished_session_package(
            session_store=store,
            photos_root=root / "photos",
            output_directory=root / "packages",
            capture_session_id=session_id,
            context=context,
            raw_event_store=raw_store,
        )
        jsonl_disk = (raw_store.root / session_id / "events.jsonl").read_bytes()
        with zipfile.ZipFile(result.zip_path) as zf:
            jsonl_zip = zf.read(RAW_EVENTS_FILENAME)
        self.assertEqual(jsonl_disk, jsonl_zip)
        parsed = parse_local_inventory_package(result.zip_path.read_bytes())
        self.assertEqual(parsed.raw_physical_event_count, physical_target)
        self.assertEqual(len(parsed.raw_events), physical_target)
        merged_payloads = [e.payload_bytes for e in parsed.raw_events]
        self.assertEqual(len(merged_payloads), len(set(e.event_id for e in parsed.raw_events)))
        on_disk_physical = [
            e.payload_bytes for e in raw_store.merged_events(session_id)
        ]
        self.assertEqual(len(on_disk_physical), physical_target)
        self.assertEqual(
            hashlib.sha256(jsonl_zip).hexdigest(),
            parsed.manifest["raw_events"]["checksum_sha256"],
        )


if __name__ == "__main__":
    unittest.main()