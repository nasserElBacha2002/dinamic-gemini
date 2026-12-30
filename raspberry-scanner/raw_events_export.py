"""Build lossless ``raw_events.jsonl`` from the DIN-734 RAW capture store.

Copies ``events.jsonl`` bytes without rewriting lines when the log is clean.
Recovered sessions emit only valid JSONL lines (manifest marks integrity recovery).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from local_package_contract import (
    CHECKSUM_ALGORITHM,
    RAW_EVENTS_FILENAME,
    RAW_EVENTS_SCHEMA_VERSION,
)
from raw_capture_store import MergedRawEvent, RawCaptureEventStore

PHYSICAL_RECORD_TYPES = frozenset({"PHYSICAL", "TRANSPORT"})


class RawEventsExportError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class RawEventsExport:
    jsonl_bytes: bytes
    checksum_sha256: str
    physical_event_count: int
    raw_record_count: int
    classification_counts: dict[str, int]
    photo_complete_event_count: int
    photo_failed_event_count: int
    photo_absent_event_count: int
    merged_events: tuple[MergedRawEvent, ...]
    integrity_recovered: bool = False
    source_parse_error_count: int = 0


def raw_events_path(store: RawCaptureEventStore, capture_session_id: str) -> Path:
    return store.root / capture_session_id / "events.jsonl"


def load_raw_events_export(
    store: RawCaptureEventStore,
    capture_session_id: str,
    *,
    included_photo_ids: frozenset[str],
    missing_photo_ids: frozenset[str],
) -> RawEventsExport | None:
    path = raw_events_path(store, capture_session_id)
    if not path.is_file():
        return None
    jsonl_bytes, recovered, parse_errors = store.build_export_jsonl_bytes(
        capture_session_id
    )
    if not jsonl_bytes.strip():
        return None
    physical_count, record_count = _count_jsonl_records(jsonl_bytes)
    merged = tuple(store.merged_events(capture_session_id))
    if len(merged) != physical_count:
        raise RawEventsExportError(
            "EXPORT_RAW_EVENTS_COUNT_MISMATCH",
            "merged physical events do not match JSONL PHYSICAL/TRANSPORT rows",
        )
    classification_counts = Counter()
    photo_complete = 0
    photo_failed = 0
    photo_absent = 0
    for event in merged:
        enrichment = event.enrichment if isinstance(event.enrichment, dict) else None
        classification = (
            str(enrichment.get("classification") or "").strip() if enrichment else ""
        )
        if classification:
            classification_counts[classification] += 1
        status = _photo_status_for_event(
            enrichment,
            included_photo_ids=included_photo_ids,
            missing_photo_ids=missing_photo_ids,
        )
        if status == "COMPLETE":
            photo_complete += 1
        elif status == "FAILED":
            photo_failed += 1
        else:
            photo_absent += 1
    return RawEventsExport(
        jsonl_bytes=jsonl_bytes,
        checksum_sha256=hashlib.sha256(jsonl_bytes).hexdigest(),
        physical_event_count=physical_count,
        raw_record_count=record_count,
        classification_counts=dict(sorted(classification_counts.items())),
        photo_complete_event_count=photo_complete,
        photo_failed_event_count=photo_failed,
        photo_absent_event_count=photo_absent,
        merged_events=merged,
        integrity_recovered=recovered,
        source_parse_error_count=parse_errors,
    )


def raw_events_manifest_section(
    export: RawEventsExport,
    *,
    productive_row_count: int,
) -> dict[str, Any]:
    section: dict[str, Any] = {
        "schema_version": RAW_EVENTS_SCHEMA_VERSION,
        "file_name": RAW_EVENTS_FILENAME,
        "checksum_sha256": export.checksum_sha256,
        "checksum_algorithm": CHECKSUM_ALGORITHM,
        "physical_event_count": export.physical_event_count,
        "raw_record_count": export.raw_record_count,
        "classification_counts": export.classification_counts,
        "photo_complete_event_count": export.photo_complete_event_count,
        "photo_failed_event_count": export.photo_failed_event_count,
        "photo_absent_event_count": export.photo_absent_event_count,
        "productive_row_count": productive_row_count,
    }
    if export.integrity_recovered:
        section["integrity_recovered"] = True
        section["source_parse_error_count"] = export.source_parse_error_count
    return section


def _count_jsonl_records(jsonl_bytes: bytes) -> tuple[int, int]:
    physical = 0
    records = 0
    try:
        text = jsonl_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RawEventsExportError(
            "EXPORT_RAW_EVENTS_INVALID_ENCODING",
            "raw_events.jsonl must be UTF-8",
        ) from exc
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RawEventsExportError(
                "EXPORT_RAW_EVENTS_CORRUPT",
                "raw_events.jsonl contains a non-JSON line",
            ) from exc
        if not isinstance(row, dict):
            raise RawEventsExportError(
                "EXPORT_RAW_EVENTS_CORRUPT",
                "raw_events.jsonl lines must be JSON objects",
            )
        records += 1
        if row.get("record_type") in PHYSICAL_RECORD_TYPES:
            physical += 1
    return physical, records


def _photo_status_for_event(
    enrichment: dict[str, Any] | None,
    *,
    included_photo_ids: frozenset[str],
    missing_photo_ids: frozenset[str],
) -> str:
    photo_id = ""
    if enrichment is not None:
        photo_id = str(enrichment.get("capture_photo_id") or "").strip()
    if not photo_id:
        return "ABSENT"
    if photo_id in included_photo_ids:
        return "COMPLETE"
    if photo_id in missing_photo_ids:
        return "FAILED"
    return "ABSENT"