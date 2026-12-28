# DIN-738 — Scan–photo correlation pipeline

## Overview

Each accepted `record()` with session persistence reserves a photo row (`event_id`, `association_state`, `photo_timing`) and enqueues a bounded JPEG job. RAW serial ingest remains independent: camera, queue, or photo metadata failures must not stop RAW capture.

Export-facing `PhotoStatus` values: `CAPTURING`, `COMPLETE`, `PHOTO_FAILED`.

## Association states

| `association_state` | Meaning |
|---------------------|---------|
| `PENDING` / `CAPTURING` | Reserved or worker in progress |
| `COMPLETE` | JPEG on disk, metadata persisted |
| `FAILED` | Capture error (timeout, invalid JPEG, etc.) |
| `CAMERA_DISABLED` | No camera configured |
| `CAMERA_UNAVAILABLE` | `CameraError.code == camera_not_found` |
| `QUEUE_SATURATED` | Bounded queue rejected `put(block=False)` |
| `LATE_POTENTIALLY_INCORRECT` | Latency above threshold when frame monotonic is comparable |
| `PERSIST_FAILED` | JPEG written; session persist failed; hash/path recorded |
| `INTERRUPTED_UNKNOWN` | Worker interrupted before terminal state (skipped if JPEG hash exists) |

## Pipeline control

- `DINAMIC_PHOTO_QUEUE_MAX_PENDING` (default 32).
- `pipeline_inflight` increment and `put(block=False)` run under the same `record()` lock to reduce races with `finish()`.
- Worker errors mark the photo failed; they do not set `pipeline_fatal` (unlike `record()` metadata persist failure).

## Latency (`photo_timing`)

- Serial integration should set `Reading.received_at_monotonic`.
- Without monotonic: `frame_latency_comparable: false`, optional `latency_note`; no late flag from latency alone; `total_latency_ms_unavailable` in timing when applicable.

## Export (DIN-735)

Manifest photo entries may include `association_state`, `error`, and `photo_timing` (extra fields; backward compatible).

## Telemetry

`build_session(..., capture_telemetry_provider=capture_service.photo_pipeline_telemetry)` wires `ScannerSession` capture telemetry in `app.py`.

## Benchmark (simulator only)

```bash
cd raspberry-scanner
python3 scripts/benchmark_photo_pipeline.py --events 500 --queue-max 16
```