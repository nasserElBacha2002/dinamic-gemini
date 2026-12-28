#!/usr/bin/env python3
"""Benchmark RAW panel counters (development host; not Raspberry Pi results)."""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from raw_capture_store import RawCaptureEventStore


def populate(store: RawCaptureEventStore, session_id: str, count: int) -> None:
    store.begin_session(
        capture_session_id=session_id,
        aisle_code="B",
        started_at="2026-01-01T00:00:00Z",
        inventory_id="inv",
        aisle_id="aisle",
        client_id="client",
        supplier_id=None,
    )
    for i in range(count):
        store.append_physical_event(
            scanner_sequence=i,
            payload=f"SKU-{i}".encode(),
            received_at_utc="2026-01-01T00:00:00Z",
            received_at_monotonic=float(i),
        )
    store.end_session(session_id)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--counts", nargs="+", type=int, default=[1000, 5000, 10000])
    args = parser.parse_args()
    for count in args.counts:
        root = Path(tempfile.mkdtemp())
        store = RawCaptureEventStore(root, "bench")
        session_id = f"550e8400-e29b-41d4-a716-{count:012x}"[:36]
        t0 = time.perf_counter()
        populate(store, session_id, count)
        write_s = time.perf_counter() - t0
        t1 = time.perf_counter()
        physical = store.count_physical_events(session_id)
        t2 = time.perf_counter()
        recent = store.recent_merged_physical(session_id, limit=5)
        t3 = time.perf_counter()
        total, page = store.merged_physical_page(session_id, offset=0, limit=25)
        t4 = time.perf_counter()
        print(
            f"count={count} physical={physical} write_s={write_s:.3f} "
            f"count_s={t2 - t1:.3f} recent5_s={t3 - t2:.3f} page25_s={t4 - t3:.3f} "
            f"recent={len(recent)} page_items={len(page)} total={total}"
        )


if __name__ == "__main__":
    main()