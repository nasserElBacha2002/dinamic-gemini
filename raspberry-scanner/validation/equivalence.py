"""Verify lossless equivalence across received frames, RAW, ZIP and backend parse."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import types
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from local_package_contract import RAW_EVENTS_FILENAME
from raw_capture_store import RawCaptureEventStore
from raw_events_export import load_raw_events_export

# Optional backend parser (same contract as import; no production DB).
_BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))
sys.modules.setdefault("pyodbc", types.ModuleType("pyodbc"))

try:
    from src.application.services.local_inventory_package_parser import (
        parse_local_inventory_package,
    )
except ImportError:  # pragma: no cover - exercised in unittest with path setup
    parse_local_inventory_package = None  # type: ignore[misc, assignment]


@dataclass
class EquivalenceViolation:
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class EquivalenceReport:
    ok: bool
    physical_frames_received: int
    physical_on_disk: int
    transport_frames_received: int
    transport_on_disk: int
    zip_physical_count: int | None
    backend_physical_count: int | None
    unique_physical_payloads: int
    physical_payload_repetitions: int
    transport_retries_on_disk: int
    violations: list[EquivalenceViolation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["violations"] = [asdict(v) for v in self.violations]
        return payload


def _load_frames_log(path: Path) -> tuple[list[bytes], list[dict[str, Any]]]:
    physical: list[bytes] = []
    transport: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        kind = str(row.get("entry_kind") or "")
        if kind == "physical":
            physical.append(
                base64.b64decode(str(row["payload_b64"]).encode("ascii"), validate=True)
            )
        elif kind == "transport_diagnostic":
            transport.append(row)
    return physical, transport


def _payload_chain(payloads: list[bytes]) -> list[str]:
    return [hashlib.sha256(payload).hexdigest() for payload in payloads]


def _iter_jsonl_records(data: bytes) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in data.splitlines():
        if not line.strip():
            continue
        parsed = json.loads(line)
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


def _physical_payloads_from_jsonl(data: bytes) -> list[bytes]:
    payloads: list[bytes] = []
    for row in _iter_jsonl_records(data):
        if str(row.get("record_type")) != "PHYSICAL":
            continue
        b64 = row.get("payload_bytes_b64")
        if not isinstance(b64, str):
            raise ValueError("PHYSICAL row missing payload_bytes_b64")
        payloads.append(base64.b64decode(b64.encode("ascii"), validate=True))
    return payloads


def _count_transport_rows(data: bytes) -> int:
    return sum(
        1
        for row in _iter_jsonl_records(data)
        if str(row.get("record_type")) == "TRANSPORT"
    )


def verify_raw_equivalence(
    *,
    frames_received_path: Path,
    raw_session_root: Path,
    capture_session_id: str,
    zip_path: Path | None = None,
    backend_audit_path: Path | None = None,
) -> EquivalenceReport:
    """Compare received frames vs persisted RAW vs optional ZIP/backend audit."""
    violations: list[EquivalenceViolation] = []
    physical_frames, transport_frames = _load_frames_log(frames_received_path)

    store = RawCaptureEventStore(raw_session_root, "equivalence-check")
    export = load_raw_events_export(
        store,
        capture_session_id,
        included_photo_ids=frozenset(),
        missing_photo_ids=frozenset(),
    )
    if export is None:
        violations.append(
            EquivalenceViolation(
                "RAW_EXPORT_MISSING",
                "No exportable RAW session found on disk",
                {"capture_session_id": capture_session_id},
            )
        )
        return EquivalenceReport(
            ok=False,
            physical_frames_received=len(physical_frames),
            physical_on_disk=0,
            transport_frames_received=len(transport_frames),
            transport_on_disk=0,
            zip_physical_count=None,
            backend_physical_count=None,
            unique_physical_payloads=len(set(_payload_chain(physical_frames))),
            physical_payload_repetitions=max(
                0, len(physical_frames) - len(set(_payload_chain(physical_frames)))
            ),
            transport_retries_on_disk=0,
            violations=violations,
        )

    disk_physical = _physical_payloads_from_jsonl(export.jsonl_bytes)
    transport_on_disk = _count_transport_rows(export.jsonl_bytes)

    if len(physical_frames) != len(disk_physical):
        violations.append(
            EquivalenceViolation(
                "PHYSICAL_COUNT_MISMATCH",
                "Received physical frame count does not match PHYSICAL rows on disk",
                {
                    "frames": len(physical_frames),
                    "disk": len(disk_physical),
                },
            )
        )
    if _payload_chain(physical_frames) != _payload_chain(disk_physical):
        violations.append(
            EquivalenceViolation(
                "PHYSICAL_ORDER_OR_PAYLOAD_MISMATCH",
                "Physical payload sequence differs between frames log and RAW on disk",
            )
        )

    if len(transport_frames) != transport_on_disk:
        violations.append(
            EquivalenceViolation(
                "TRANSPORT_COUNT_MISMATCH",
                "Transport diagnostics in frames log do not match TRANSPORT rows on disk",
                {
                    "frames": len(transport_frames),
                    "disk": transport_on_disk,
                },
            )
        )

    # Repetition is allowed; loss would show up as a count/order mismatch above.
    unique_hashes = set(_payload_chain(disk_physical))
    repetitions = max(0, len(disk_physical) - len(unique_hashes))

    zip_physical_count: int | None = None
    if zip_path is not None:
        if not zip_path.is_file():
            violations.append(
                EquivalenceViolation(
                    "ZIP_MISSING",
                    "ZIP path does not exist",
                    {"zip_path": str(zip_path)},
                )
            )
        else:
            with zipfile.ZipFile(zip_path) as zf:
                try:
                    zip_bytes = zf.read(RAW_EVENTS_FILENAME)
                except KeyError:
                    violations.append(
                        EquivalenceViolation(
                            "ZIP_RAW_EVENTS_MISSING",
                            f"{RAW_EVENTS_FILENAME} not found inside ZIP",
                        )
                    )
                    zip_bytes = b""
            if zip_bytes:
                zip_physical = _physical_payloads_from_jsonl(zip_bytes)
                zip_physical_count = len(zip_physical)
                export_bytes, _, _ = store.build_export_jsonl_bytes(capture_session_id)
                if zip_bytes != export_bytes:
                    violations.append(
                        EquivalenceViolation(
                            "ZIP_RAW_NOT_LOSSLESS",
                            "ZIP raw_events.jsonl bytes differ from exportable on-disk RAW",
                            {
                                "zip_sha256": hashlib.sha256(zip_bytes).hexdigest(),
                                "disk_export_sha256": hashlib.sha256(export_bytes).hexdigest(),
                            },
                        )
                    )
                if _payload_chain(zip_physical) != _payload_chain(disk_physical):
                    violations.append(
                        EquivalenceViolation(
                            "ZIP_PHYSICAL_SEQUENCE_MISMATCH",
                            "ZIP PHYSICAL payload sequence differs from on-disk RAW",
                        )
                    )
                if parse_local_inventory_package is not None:
                    parsed = parse_local_inventory_package(zip_path.read_bytes())
                    if parsed.raw_physical_event_count != len(disk_physical):
                        violations.append(
                            EquivalenceViolation(
                                "BACKEND_PARSE_COUNT_MISMATCH",
                                "Backend parser physical count differs from on-disk RAW",
                                {
                                    "parsed": parsed.raw_physical_event_count,
                                    "disk": len(disk_physical),
                                },
                            )
                        )
                    parsed_hashes = [
                        hashlib.sha256(event.payload_bytes).hexdigest()
                        for event in parsed.raw_events
                    ]
                    if parsed_hashes != _payload_chain(disk_physical):
                        violations.append(
                            EquivalenceViolation(
                                "BACKEND_PARSE_PAYLOAD_MISMATCH",
                                "Backend parsed payload sequence differs from on-disk RAW",
                            )
                        )

    backend_physical_count: int | None = None
    if backend_audit_path is not None and backend_audit_path.is_file():
        audit = json.loads(backend_audit_path.read_text(encoding="utf-8"))
        backend_physical_count = int(audit.get("physical_event_count", -1))
        if backend_physical_count != len(disk_physical):
            violations.append(
                EquivalenceViolation(
                    "BACKEND_AUDIT_COUNT_MISMATCH",
                    "Backend audit physical count differs from on-disk RAW",
                    {
                        "audit": backend_physical_count,
                        "disk": len(disk_physical),
                    },
                )
            )
        audit_transport = audit.get("transport_event_count")
        if audit_transport is not None and int(audit_transport) != transport_on_disk:
            violations.append(
                EquivalenceViolation(
                    "BACKEND_AUDIT_TRANSPORT_MISMATCH",
                    "Backend audit TRANSPORT count differs from on-disk RAW",
                )
            )

    ok = not violations
    return EquivalenceReport(
        ok=ok,
        physical_frames_received=len(physical_frames),
        physical_on_disk=len(disk_physical),
        transport_frames_received=len(transport_frames),
        transport_on_disk=transport_on_disk,
        zip_physical_count=zip_physical_count,
        backend_physical_count=backend_physical_count,
        unique_physical_payloads=len(unique_hashes),
        physical_payload_repetitions=repetitions,
        transport_retries_on_disk=transport_on_disk,
        violations=violations,
    )