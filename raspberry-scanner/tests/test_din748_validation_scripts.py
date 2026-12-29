"""DIN-748: offline validation scripts (synthetic data, equivalence, metrics)."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

_tests_dir = Path(__file__).resolve().parent
_root = _tests_dir.parent
sys.path.insert(0, str(_tests_dir))
sys.path.insert(0, str(_root))
sys.path.insert(0, str(_root.parent / "backend"))
sys.modules.setdefault("pyodbc", types.ModuleType("pyodbc"))

from camera import FakeCamera  # noqa: E402
from local_package_contract import RAW_EVENTS_FILENAME  # noqa: E402
from session_package_export import (  # noqa: E402
    SessionPackageExportContext,
    export_finished_session_package,
)
from test_din735_lossless_package import build_export_stack  # noqa: E402
from test_raw_capture_din734 import _scan_lines  # noqa: E402
from validation.equivalence import verify_raw_equivalence  # noqa: E402
from validation.metrics import build_metrics_report, write_metrics_csv  # noqa: E402
from validation.synthetic_data import generate_synthetic_bundle  # noqa: E402


class Din748SyntheticBundleTests(unittest.TestCase):
    def test_generate_produces_manifest_and_raw(self) -> None:
        root = Path(tempfile.mkdtemp())
        manifest = generate_synthetic_bundle(
            root,
            seed=748,
            physical_count=120,
            photo_count=5,
            photo_total_bytes=50_000,
        )
        self.assertEqual(manifest.physical_frame_count, 120)
        self.assertTrue((root / "frames_received.jsonl").is_file())
        events_path = root / "raw_session" / manifest.capture_session_id / "events.jsonl"
        self.assertTrue(events_path.is_file())
        report = verify_raw_equivalence(
            frames_received_path=root / "frames_received.jsonl",
            raw_session_root=root / "raw_session",
            capture_session_id=manifest.capture_session_id,
        )
        self.assertTrue(report.ok, report.violations)
        self.assertGreater(report.physical_payload_repetitions, 0)


class Din748MetricsTests(unittest.TestCase):
    def test_metrics_percentiles_on_synthetic_samples(self) -> None:
        root = Path(tempfile.mkdtemp())
        generate_synthetic_bundle(root, seed=1, physical_count=10, photo_count=1, photo_total_bytes=1024)
        report = build_metrics_report(root / "diagnostics_samples.jsonl")
        self.assertGreater(report.sample_count, 0)
        self.assertIsNotNone(report.latency_ms.p50)
        csv_path = root / "metrics.csv"
        write_metrics_csv(report, csv_path)
        self.assertTrue(csv_path.is_file())


class Din748EquivalenceZipTests(unittest.TestCase):
    def test_zip_matches_raw_stack(self) -> None:
        root = Path(tempfile.mkdtemp())
        capture, session, raw_store, reader, store = build_export_stack(
            root, camera=FakeCamera()
        )
        capture.start("A1")
        session_id = str(capture.snapshot()["capture_session_id"])
        session.start()
        payloads = [f"CODE-{index}".encode("utf-8") for index in range(30)]
        reader.put(_scan_lines(*payloads))
        self.wait_for(lambda: raw_store.count_physical_events(session_id) >= 30)
        session.stop()
        capture.finish()
        frames_path = root / "frames.jsonl"
        lines = []
        for index, payload in enumerate(payloads):
            import base64
            import hashlib

            lines.append(
                json.dumps(
                    {
                        "line_index": index,
                        "entry_kind": "physical",
                        "scanner_sequence": index + 1,
                        "payload_b64": base64.b64encode(payload).decode("ascii"),
                        "payload_sha256": hashlib.sha256(payload).hexdigest(),
                    }
                )
            )
        frames_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        result = export_finished_session_package(
            session_store=store,
            photos_root=root / "photos",
            output_directory=root / "packages",
            capture_session_id=session_id,
            context=SessionPackageExportContext(
                inventory_id="inventory-1",
                aisle_id="aisle-1",
                device_id="device-rpi-1",
            ),
            raw_event_store=raw_store,
        )
        with zipfile.ZipFile(result.zip_path) as zf:
            self.assertIn(RAW_EVENTS_FILENAME, zf.namelist())

        report = verify_raw_equivalence(
            frames_received_path=frames_path,
            raw_session_root=raw_store.root,
            capture_session_id=session_id,
            zip_path=result.zip_path,
        )
        self.assertTrue(report.ok, report.violations)
        self.assertEqual(report.zip_physical_count, 30)

    def wait_for(self, predicate, timeout: float = 10.0) -> None:
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("condition not met")


if __name__ == "__main__":
    unittest.main()