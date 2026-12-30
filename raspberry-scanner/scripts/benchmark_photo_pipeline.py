#!/usr/bin/env python3
"""Simulator-only benchmark for DIN-738 photo pipeline (no hardware camera)."""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from camera import FakeCamera
from capture import CaptureService
from capture_session_store import CaptureSessionStore
from inventory_context_fixture import install_test_inventory_context
from scanner_service import Reading
from test_raw_capture_din734 import FakeRecognition


def _position(seq: int) -> Reading:
    return Reading(
        seq,
        "json-not-exported",
        time.time(),
        {
            "accepted": True,
            "classification": "POSITION",
            "recognition": {
                "results": {
                    "POSITION": {
                        "status": "VALID",
                        "source": "DINAMIC",
                        "position_id": "POS1",
                        "pallet": "04",
                        "side": "RIGHT",
                    }
                }
            },
        },
        received_at_monotonic=time.monotonic(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=200)
    parser.add_argument("--queue-max", type=int, default=16)
    parser.add_argument("--camera-delay", type=float, default=0.005)
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="din738-bench-"))
    install_test_inventory_context(root)
    capture = CaptureService(
        FakeRecognition(),
        root / "exports",
        camera=FakeCamera(delay_seconds=args.camera_delay),
        session_store=CaptureSessionStore(root / "sessions"),
        photos_root=root / "photos",
        bind_inventory_context=False,
        photo_queue_max_pending=args.queue_max,
    )
    capture.start("A1")
    started = time.monotonic()
    for seq in range(1, args.events + 1):
        capture.record(_position(seq))
    capture.wait_for_photo_pipeline_idle(timeout=300.0)
    elapsed = time.monotonic() - started
    telem = capture.photo_pipeline_telemetry()
    photos = capture.snapshot()["photos"]
    complete = sum(1 for p in photos if p["status"] == "COMPLETE")
    print(
        f"events={args.events} complete={complete} "
        f"queue_saturation={telem.get('queue_saturation_count')} "
        f"elapsed_s={elapsed:.2f} "
        f"photos_per_s={args.events / elapsed:.1f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())