"""Parse and validate lossless ``raw_events.jsonl`` inside a local inventory ZIP."""

from __future__ import annotations

import base64
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any

from src.application.services.local_inventory_package_parser import LocalInventoryPackageError

PHYSICAL_RECORD_TYPES = frozenset({"PHYSICAL", "TRANSPORT"})
ALLOWED_RECORD_TYPES = frozenset({"PHYSICAL", "TRANSPORT", "ENRICHMENT"})
PHOTO_STATUSES = frozenset({"COMPLETE", "FAILED", "ABSENT", "PENDING"})
RAW_EVENTS_SCHEMA_VERSION = 1
RAW_EVENTS_FILENAME = "raw_events.jsonl"
_SHA256_HEX_LEN = 64
_REQUIRED_COUNT_KEYS = ("physical_event_count", "raw_record_count")
_OPTIONAL_COUNT_KEYS = (
    "photo_complete_event_count",
    "photo_failed_event_count",
    "photo_absent_event_count",
)


@dataclass(frozen=True)
class ParsedRawPhysicalEvent:
    event_id: str
    sequence: int
    scanner_sequence: int | None
    received_at_utc: str
    record_type: str
    payload_bytes: bytes
    payload_bytes_b64: str
    payload_text: str | None
    payload_utf8_valid: bool
    payload_sha256: str
    transport_kind: str | None
    transport_detail: str | None
    capture_session_id: str
    device_id: str | None
    classification: str | None
    accepted: bool | None
    capture_photo_id: str | None
    photo_status: str
    recognition_error: str | None
    recognition: dict[str, Any] | None
    original_json: str


@dataclass(frozen=True)
class ParsedRawEvents:
    jsonl_bytes: bytes
    checksum_sha256: str
    physical_event_count: int
    raw_record_count: int
    classification_counts: dict[str, int]
    photo_complete_event_count: int
    photo_failed_event_count: int
    photo_absent_event_count: int
    events: tuple[ParsedRawPhysicalEvent, ...]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_sha256_hex(value: str) -> bool:
    if len(value) != _SHA256_HEX_LEN:
        return False
    return all(ch in "0123456789abcdef" for ch in value)


def _payload_bytes_from_row(row: dict[str, Any]) -> tuple[bytes, str]:
    b64 = row.get("payload_bytes_b64")
    if not isinstance(b64, str) or not b64.strip():
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENT_PAYLOAD_INVALID",
            "payload_bytes_b64 is required",
        )
    try:
        payload = base64.b64decode(b64.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENT_PAYLOAD_INVALID",
            "payload_bytes_b64 is not valid base64",
        ) from exc
    return payload, b64


def _payload_utf8_valid_from_row(row: dict[str, Any]) -> bool:
    value = row.get("payload_utf8_valid")
    if not isinstance(value, bool):
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENT_PAYLOAD_INVALID",
            "payload_utf8_valid must be a boolean",
        )
    return value


def _require_envelope_session(capture_session_id: str | None) -> str:
    session_id = (capture_session_id or "").strip()
    if not session_id:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENT_SESSION_MISMATCH",
            "capture_session_id is required when raw_events.jsonl is present",
        )
    return session_id


def _physical_session_id(row: dict[str, Any], *, event_id: str, envelope_session: str) -> str:
    session_id = str(row.get("capture_session_id") or "").strip()
    if not session_id:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENT_SESSION_MISMATCH",
            f"event {event_id} is missing capture_session_id",
        )
    if session_id != envelope_session:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENT_SESSION_MISMATCH",
            f"event {event_id} capture_session_id does not match the package",
        )
    return session_id


def _manifest_int(section: dict[str, Any], key: str) -> int:
    if key not in section:
        raise LocalInventoryPackageError(
            "PACKAGE_MANIFEST_INVALID",
            f"manifest.raw_events.{key} is required when raw_events.jsonl is present",
        )
    try:
        return int(section[key])
    except (TypeError, ValueError) as exc:
        raise LocalInventoryPackageError(
            "PACKAGE_MANIFEST_INVALID",
            f"manifest.raw_events.{key} must be an integer",
        ) from exc


def photo_status_for_event(
    capture_photo_id: str | None,
    *,
    included_photo_ids: frozenset[str],
    missing_photo_ids: frozenset[str],
) -> str:
    photo_id = (capture_photo_id or "").strip()
    if not photo_id:
        return "ABSENT"
    if photo_id in included_photo_ids:
        return "COMPLETE"
    if photo_id in missing_photo_ids:
        return "FAILED"
    return "ABSENT"


def parse_raw_events_jsonl(
    jsonl_bytes: bytes,
    *,
    capture_session_id: str | None,
    included_photo_ids: frozenset[str],
    missing_photo_ids: frozenset[str],
) -> ParsedRawEvents:
    envelope_session = _require_envelope_session(capture_session_id)
    try:
        text = jsonl_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENTS_INVALID_ENCODING",
            "raw_events.jsonl must be UTF-8",
        ) from exc

    physical: dict[str, dict[str, Any]] = {}
    original_lines: dict[str, str] = {}
    physical_sessions: dict[str, str] = {}
    enrichments: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    record_count = 0
    seen_sequences: set[int] = set()

    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENTS_CORRUPT",
                f"raw_events.jsonl line {line_number} is not valid JSON",
            ) from exc
        if not isinstance(row, dict):
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENTS_CORRUPT",
                f"raw_events.jsonl line {line_number} must be a JSON object",
            )
        record_type = str(row.get("record_type") or "")
        if record_type not in ALLOWED_RECORD_TYPES:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENT_TYPE_INVALID",
                f"unsupported record_type {record_type!r} at line {line_number}",
            )
        event_id = str(row.get("event_id") or "").strip()
        if not event_id:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENT_ID_REQUIRED",
                f"raw event at line {line_number} is missing event_id",
            )
        record_count += 1
        if record_type in PHYSICAL_RECORD_TYPES:
            if event_id in physical:
                raise LocalInventoryPackageError(
                    "PACKAGE_RAW_EVENT_DUPLICATE",
                    f"duplicate physical event_id: {event_id}",
                )
            try:
                sequence = int(row["sequence"])
            except (KeyError, TypeError, ValueError) as exc:
                raise LocalInventoryPackageError(
                    "PACKAGE_RAW_EVENT_SEQUENCE_INVALID",
                    f"physical event {event_id} has an invalid sequence",
                ) from exc
            if sequence in seen_sequences:
                raise LocalInventoryPackageError(
                    "PACKAGE_RAW_EVENT_SEQUENCE_INVALID",
                    f"duplicate physical sequence {sequence}",
                )
            seen_sequences.add(sequence)
            physical_sessions[event_id] = _physical_session_id(
                row, event_id=event_id, envelope_session=envelope_session
            )
            physical[event_id] = row
            original_lines[event_id] = line
            order.append(event_id)
        else:
            if event_id in enrichments:
                raise LocalInventoryPackageError(
                    "PACKAGE_RAW_EVENT_DUPLICATE",
                    f"duplicate enrichment for event_id: {event_id}",
                )
            enrichments[event_id] = row

    for event_id, enrichment in enrichments.items():
        if event_id not in physical:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENT_ORPHAN_ENRICHMENT",
                f"enrichment references unknown event_id {event_id}",
            )
        photo_id = str(enrichment.get("capture_photo_id") or "").strip()
        if photo_id and photo_id not in included_photo_ids and photo_id not in missing_photo_ids:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENT_PHOTO_UNDECLARED",
                f"event {event_id} references undeclared capture_photo_id {photo_id}",
            )

    events: list[ParsedRawPhysicalEvent] = []
    classification_counts: Counter[str] = Counter()
    photo_complete = 0
    photo_failed = 0
    photo_absent = 0
    for event_id in order:
        row = physical[event_id]
        enrichment_row = enrichments.get(event_id)
        payload, payload_b64 = _payload_bytes_from_row(row)
        payload_text = row.get("payload_text")
        payload_utf8_valid = _payload_utf8_valid_from_row(row)
        capture_photo_id = None
        classification = None
        accepted: bool | None = None
        recognition_error = None
        recognition = None
        if enrichment_row is not None:
            capture_photo_id = str(enrichment_row.get("capture_photo_id") or "").strip() or None
            classification_raw = enrichment_row.get("classification")
            classification = (
                str(classification_raw).strip() if classification_raw is not None else None
            ) or None
            accepted_raw = enrichment_row.get("accepted")
            if isinstance(accepted_raw, bool):
                accepted = accepted_raw
            recognition_error_raw = enrichment_row.get("recognition_error")
            recognition_error = (
                str(recognition_error_raw) if recognition_error_raw is not None else None
            )
            rec = enrichment_row.get("recognition")
            recognition = rec if isinstance(rec, dict) else None
        if classification:
            classification_counts[classification] += 1
        photo_status = photo_status_for_event(
            capture_photo_id,
            included_photo_ids=included_photo_ids,
            missing_photo_ids=missing_photo_ids,
        )
        if photo_status == "COMPLETE":
            photo_complete += 1
        elif photo_status == "FAILED":
            photo_failed += 1
        else:
            photo_absent += 1
        scanner_sequence_raw = row.get("scanner_sequence")
        try:
            scanner_sequence = (
                int(scanner_sequence_raw) if scanner_sequence_raw is not None else None
            )
        except (TypeError, ValueError):
            scanner_sequence = None
        events.append(
            ParsedRawPhysicalEvent(
                event_id=event_id,
                sequence=int(row["sequence"]),
                scanner_sequence=scanner_sequence,
                received_at_utc=str(row.get("received_at_utc") or ""),
                record_type=str(row.get("record_type") or "PHYSICAL"),
                payload_bytes=payload,
                payload_bytes_b64=payload_b64,
                payload_text=str(payload_text) if isinstance(payload_text, str) else None,
                payload_utf8_valid=payload_utf8_valid,
                payload_sha256=_sha256_hex(payload),
                transport_kind=(
                    str(row["transport_kind"]) if row.get("transport_kind") is not None else None
                ),
                transport_detail=(
                    str(row["transport_detail"])
                    if row.get("transport_detail") is not None
                    else None
                ),
                capture_session_id=physical_sessions[event_id],
                device_id=str(row["device_id"]).strip() if row.get("device_id") else None,
                classification=classification,
                accepted=accepted,
                capture_photo_id=capture_photo_id,
                photo_status=photo_status,
                recognition_error=recognition_error,
                recognition=recognition,
                original_json=original_lines[event_id],
            )
        )

    return ParsedRawEvents(
        jsonl_bytes=jsonl_bytes,
        checksum_sha256=_sha256_hex(jsonl_bytes),
        physical_event_count=len(events),
        raw_record_count=record_count,
        classification_counts=dict(sorted(classification_counts.items())),
        photo_complete_event_count=photo_complete,
        photo_failed_event_count=photo_failed,
        photo_absent_event_count=photo_absent,
        events=tuple(events),
    )


def validate_raw_events_manifest(
    manifest: dict[str, Any],
    parsed: ParsedRawEvents,
) -> None:
    section = manifest.get("raw_events")
    if not isinstance(section, dict):
        raise LocalInventoryPackageError(
            "PACKAGE_MANIFEST_INVALID",
            "manifest.raw_events must be an object when raw_events.jsonl is present",
        )
    declared_checksum = str(section.get("checksum_sha256") or "").strip().lower()
    if not _is_sha256_hex(declared_checksum):
        raise LocalInventoryPackageError(
            "PACKAGE_MANIFEST_INVALID",
            "manifest.raw_events.checksum_sha256 must be a 64-character sha256 hex digest",
        )
    if declared_checksum != parsed.checksum_sha256:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENTS_CHECKSUM_MISMATCH",
            "raw_events.jsonl checksum does not match manifest",
        )
    required_actuals = {
        "physical_event_count": parsed.physical_event_count,
        "raw_record_count": parsed.raw_record_count,
    }
    for key in _REQUIRED_COUNT_KEYS:
        declared = _manifest_int(section, key)
        if declared != required_actuals[key]:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENTS_COUNT_MISMATCH",
                f"manifest.raw_events.{key} does not match raw_events.jsonl",
            )
    optional_actuals = {
        "photo_complete_event_count": parsed.photo_complete_event_count,
        "photo_failed_event_count": parsed.photo_failed_event_count,
        "photo_absent_event_count": parsed.photo_absent_event_count,
    }
    for key in _OPTIONAL_COUNT_KEYS:
        if key not in section:
            continue
        declared = _manifest_int(section, key)
        if declared != optional_actuals[key]:
            raise LocalInventoryPackageError(
                "PACKAGE_RAW_EVENTS_COUNT_MISMATCH",
                f"manifest.raw_events.{key} does not match raw_events.jsonl",
            )
    declared_classes = section.get("classification_counts")
    if not isinstance(declared_classes, dict):
        raise LocalInventoryPackageError(
            "PACKAGE_MANIFEST_INVALID",
            "manifest.raw_events.classification_counts is required when raw_events.jsonl is present",
        )
    normalized: dict[str, int] = {}
    for class_name, count in declared_classes.items():
        try:
            normalized[str(class_name)] = int(count)
        except (TypeError, ValueError) as exc:
            raise LocalInventoryPackageError(
                "PACKAGE_MANIFEST_INVALID",
                "manifest.raw_events.classification_counts values must be integers",
            ) from exc
    if normalized != parsed.classification_counts:
        raise LocalInventoryPackageError(
            "PACKAGE_RAW_EVENTS_COUNT_MISMATCH",
            "manifest.raw_events.classification_counts does not match raw_events.jsonl",
        )
