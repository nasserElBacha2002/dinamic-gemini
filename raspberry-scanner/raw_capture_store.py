"""Durable per-capture-session RAW scan event log (append-only JSONL).

Internal contract for DIN-735 (ZIP lossless export):
- One directory per ``capture_session_id`` under the store root.
- ``meta.json`` holds session context and monotonic ``next_sequence``.
- ``events.jsonl`` is append-only. Each physical reception is one line with
  ``record_type`` ``PHYSICAL``. Recognition enrichment is a second line with
  ``record_type`` ``ENRICHMENT`` referencing ``event_id``.
- ``payload_text`` is present only when ``payload_bytes`` is valid UTF-8;
  otherwise ``payload_bytes_b64`` carries the lossless octets.
- Consumers merge PHYSICAL + optional ENRICHMENT by ``event_id``.

Events are never deduplicated, updated in place, or removed by the scanner.

Commit protocol (sequence integrity):
- On session open (``begin_session`` / ``resume_session``), ``next_sequence`` is synced from
  ``events.jsonl`` (``1 + max(sequence)`` among PHYSICAL/TRANSPORT rows) when the log exists.
- On append, the store **write-aheads**: persist ``meta.next_sequence`` (reserved) before
  appending the JSONL line. A crash may leave a sequence gap but never a duplicate ``sequence``.
- If ``meta.json`` is missing but ``events.jsonl`` exists, ``begin_session`` rebuilds meta from
  caller context and syncs ``next_sequence`` from the log.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from durable_io import fsync_directory

RecordType = Literal["PHYSICAL", "ENRICHMENT", "TRANSPORT"]
TransportKind = Literal[
    "LINE",
    "BUFFER_OVERFLOW",
    "EMPTY_PAYLOAD",
]


class RawCapturePersistenceError(OSError):
    """RAW event could not be written durably."""


RAW_PERSISTENCE_ERROR_PREFIX = "raw_capture_persistence_failed:"
RAW_CAPTURE_NOT_ACTIVE_PREFIX = "raw_capture_session_not_active:"


def is_raw_acquisition_fatal_error(message: str | None) -> bool:
    """True when UART acquisition must halt (see also ``acquisition_halted``)."""
    if not message:
        return False
    return message.startswith(RAW_PERSISTENCE_ERROR_PREFIX) or message.startswith(
        RAW_CAPTURE_NOT_ACTIVE_PREFIX
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


_BLOCK_SCAN_BYTES = 256 * 1024


def _split_complete_jsonl_lines(data: bytes) -> tuple[list[bytes], bytes]:
    """Split on ``\\n``; returns complete lines and trailing partial bytes."""
    if not data:
        return [], b""
    if data.endswith(b"\n"):
        parts = data.split(b"\n")
        return [part for part in parts if part], b""
    parts = data.split(b"\n")
    tail = parts.pop() if parts else data
    lines = [part for part in parts if part]
    return lines, tail


def _ingest_parsed_row(
    row: dict[str, Any],
    *,
    physical: dict[str, dict[str, Any]],
    transport: dict[str, dict[str, Any]],
    enrichments: dict[str, dict[str, Any]],
    order: list[str],
) -> None:
    record_type = row.get("record_type")
    event_id = str(row.get("event_id") or "")
    if record_type == "PHYSICAL" and event_id:
        physical[event_id] = row
        order.append(event_id)
    elif record_type == "TRANSPORT" and event_id:
        transport[event_id] = row
        order.append(event_id)
    elif record_type == "ENRICHMENT" and event_id:
        enrichments[event_id] = row


def _lossless_payload_fields(payload: bytes) -> dict[str, Any]:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return {
            "payload_text": None,
            "payload_bytes_b64": base64.b64encode(payload).decode("ascii"),
            "payload_utf8_valid": False,
        }
    return {
        "payload_text": text,
        "payload_bytes_b64": base64.b64encode(payload).decode("ascii"),
        "payload_utf8_valid": True,
    }


@dataclass
class RawCaptureSessionMeta:
    capture_session_id: str
    device_id: str
    aisle_code: str
    started_at: str
    inventory_id: str | None = None
    aisle_id: str | None = None
    client_id: str | None = None
    supplier_id: str | None = None
    next_sequence: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "capture_session_id": self.capture_session_id,
            "device_id": self.device_id,
            "aisle_code": self.aisle_code,
            "started_at": self.started_at,
            "inventory_id": self.inventory_id,
            "aisle_id": self.aisle_id,
            "client_id": self.client_id,
            "supplier_id": self.supplier_id,
            "next_sequence": self.next_sequence,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RawCaptureSessionMeta:
        return cls(
            capture_session_id=str(raw["capture_session_id"]),
            device_id=str(raw["device_id"]),
            aisle_code=str(raw["aisle_code"]),
            started_at=str(raw.get("started_at") or ""),
            inventory_id=(
                str(raw["inventory_id"]).strip() if raw.get("inventory_id") else None
            ),
            aisle_id=str(raw["aisle_id"]).strip() if raw.get("aisle_id") else None,
            client_id=str(raw["client_id"]).strip() if raw.get("client_id") else None,
            supplier_id=(
                str(raw["supplier_id"]).strip() if raw.get("supplier_id") else None
            ),
            next_sequence=int(raw.get("next_sequence", 1)),
        )


@dataclass(frozen=True)
class MergedRawEvent:
    """Physical reception merged with the latest enrichment when present."""

    event_id: str
    sequence: int
    scanner_sequence: int
    received_at_utc: str
    received_at_monotonic: float | None
    payload_bytes: bytes
    transport_kind: str
    transport_detail: str | None
    enrichment: dict[str, Any] | None


@dataclass
class RawJsonlIntegrity:
    """Result of parsing ``events.jsonl`` (partial tail lines are reported, not dropped)."""

    physical_rows: dict[str, dict[str, Any]]
    transport_rows: dict[str, dict[str, Any]]
    enrichments: dict[str, dict[str, Any]]
    reception_order: list[str]
    incomplete_tail: str | None
    parse_errors: list[str]


@dataclass
class RawSessionStats:
    """Derived index for ``events.jsonl``; always rebuildable from the log."""

    physical_count: int = 0
    transport_count: int = 0
    enrichment_count: int = 0
    incomplete_tail: bool = False
    parse_error_count: int = 0
    indexed_bytes: int = 0
    max_sequenced: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "physical_count": self.physical_count,
            "transport_count": self.transport_count,
            "enrichment_count": self.enrichment_count,
            "incomplete_tail": self.incomplete_tail,
            "parse_error_count": self.parse_error_count,
            "indexed_bytes": self.indexed_bytes,
            "max_sequenced": self.max_sequenced,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RawSessionStats:
        def _nn_int(value: object, *, name: str) -> int:
            try:
                number = int(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise ValueError(f"invalid_{name}")
            if number < 0:
                raise ValueError(f"negative_{name}")
            return number

        try:
            return cls(
                physical_count=_nn_int(raw.get("physical_count", 0), name="physical_count"),
                transport_count=_nn_int(raw.get("transport_count", 0), name="transport_count"),
                enrichment_count=_nn_int(
                    raw.get("enrichment_count", 0), name="enrichment_count"
                ),
                incomplete_tail=bool(raw.get("incomplete_tail")),
                parse_error_count=_nn_int(
                    raw.get("parse_error_count", 0), name="parse_error_count"
                ),
                indexed_bytes=_nn_int(raw.get("indexed_bytes", 0), name="indexed_bytes"),
                max_sequenced=_nn_int(raw.get("max_sequenced", 0), name="max_sequenced"),
            )
        except ValueError:
            return cls()


class RawCaptureEventStore:
    def __init__(
        self,
        root: Path,
        device_id: str,
        *,
        reverse_scan_window: int = 512 * 1024,
    ) -> None:
        self._root = root
        self._device_id = device_id
        self._lock = threading.RLock()
        self._active_meta: RawCaptureSessionMeta | None = None
        self._diag_bytes_read = 0
        self._reverse_scan_window = max(256, int(reverse_scan_window))

    def diagnostic_bytes_read(self) -> int:
        return self._diag_bytes_read

    def reset_diagnostic_bytes_read(self) -> None:
        self._diag_bytes_read = 0

    def _meter_read(self, amount: int) -> None:
        if amount > 0:
            self._diag_bytes_read += amount

    def counters_snapshot(self, capture_session_id: str) -> dict[str, object]:
        """Single coherent reconcile for physical/transport/enrichment counters."""
        with self._lock:
            stats = self._reconcile_stats_locked(capture_session_id)
            return {
                "physical_count": stats.physical_count,
                "transport_count": stats.transport_count,
                "enrichment_count": stats.enrichment_count,
                "incomplete_tail": stats.incomplete_tail,
                "parse_error_count": stats.parse_error_count,
                "stats_drift": False,
                "indexed_bytes": stats.indexed_bytes,
            }

    def list_forensic_artifacts(self, capture_session_id: str) -> list[dict[str, object]]:
        directory = self._forensic_dir(capture_session_id)
        if not directory.is_dir():
            return []
        items: list[dict[str, object]] = []
        for path in sorted(directory.glob("incomplete_jsonl_tail_*.bin")):
            items.append(
                {
                    "name": path.name,
                    "size_bytes": path.stat().st_size,
                    "relative_path": f"forensic/{path.name}",
                }
            )
        return items

    @property
    def root(self) -> Path:
        return self._root

    def _session_dir(self, capture_session_id: str) -> Path:
        return self._root / capture_session_id

    def _meta_path(self, capture_session_id: str) -> Path:
        return self._session_dir(capture_session_id) / "meta.json"

    def _events_path(self, capture_session_id: str) -> Path:
        return self._session_dir(capture_session_id) / "events.jsonl"

    def _stats_path(self, capture_session_id: str) -> Path:
        return self._session_dir(capture_session_id) / "stats.json"

    def _forensic_dir(self, capture_session_id: str) -> Path:
        return self._session_dir(capture_session_id) / "forensic"

    def begin_session(
        self,
        *,
        capture_session_id: str,
        aisle_code: str,
        started_at: str | None,
        inventory_id: str | None,
        aisle_id: str | None,
        client_id: str | None,
        supplier_id: str | None,
    ) -> None:
        with self._lock:
            if self._active_meta is not None:
                if self._active_meta.capture_session_id == capture_session_id:
                    self._sync_meta_next_sequence_locked(self._active_meta)
                    return
                raise RawCapturePersistenceError("raw_capture_session_already_active")
            existing = self.load_meta(capture_session_id)
            if existing is not None:
                meta = existing
            elif self._events_path(capture_session_id).is_file():
                meta = RawCaptureSessionMeta(
                    capture_session_id=capture_session_id,
                    device_id=self._device_id,
                    aisle_code=aisle_code,
                    started_at=started_at or _utc_now_iso(),
                    inventory_id=inventory_id,
                    aisle_id=aisle_id,
                    client_id=client_id,
                    supplier_id=supplier_id,
                )
            else:
                meta = RawCaptureSessionMeta(
                    capture_session_id=capture_session_id,
                    device_id=self._device_id,
                    aisle_code=aisle_code,
                    started_at=started_at or _utc_now_iso(),
                    inventory_id=inventory_id,
                    aisle_id=aisle_id,
                    client_id=client_id,
                    supplier_id=supplier_id,
                )
            previous_next = meta.next_sequence
            self._recover_jsonl_tail_locked(capture_session_id)
            self._sync_meta_next_sequence_locked(meta)
            if existing is None or meta.next_sequence != previous_next:
                self._write_meta_locked(meta)
            self._reconcile_stats_locked(capture_session_id, force_full=True)
            self._active_meta = meta

    def resume_session(self, capture_session_id: str) -> None:
        with self._lock:
            if self._active_meta is not None:
                if self._active_meta.capture_session_id == capture_session_id:
                    self._sync_meta_next_sequence_locked(self._active_meta)
                    self._write_meta_locked(self._active_meta)
                    return
                raise RawCapturePersistenceError("raw_capture_session_already_active")
        meta = self.load_meta(capture_session_id)
        if meta is None:
            raise RawCapturePersistenceError("raw_capture_meta_missing")
        with self._lock:
            self._recover_jsonl_tail_locked(capture_session_id)
            self._sync_meta_next_sequence_locked(meta)
            self._write_meta_locked(meta)
            self._reconcile_stats_locked(capture_session_id, force_full=True)
            self._active_meta = meta

    def end_session(self, capture_session_id: str | None = None) -> None:
        with self._lock:
            if capture_session_id is None:
                self._active_meta = None
                return
            if (
                self._active_meta is not None
                and self._active_meta.capture_session_id == capture_session_id
            ):
                self._active_meta = None

    def load_meta(self, capture_session_id: str) -> RawCaptureSessionMeta | None:
        path = self._meta_path(capture_session_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(raw, dict):
            return None
        return RawCaptureSessionMeta.from_dict(raw)

    def append_physical_event(
        self,
        *,
        scanner_sequence: int,
        payload: bytes,
        received_at_utc: str,
        received_at_monotonic: float | None,
        transport_kind: TransportKind = "LINE",
        transport_detail: str | None = None,
    ) -> str:
        event_id = str(uuid.uuid4())
        with self._lock:
            meta = self._require_active_meta()
            sequence = meta.next_sequence
            meta.next_sequence = sequence + 1
            session_id = meta.capture_session_id
            body: dict[str, Any] = {
                "record_type": "PHYSICAL",
                "event_id": event_id,
                "capture_session_id": session_id,
                "device_id": meta.device_id,
                "sequence": sequence,
                "scanner_sequence": scanner_sequence,
                "received_at_utc": received_at_utc,
                "received_at_monotonic": received_at_monotonic,
                "transport_kind": transport_kind,
                "transport_detail": transport_detail,
                **_lossless_payload_fields(payload),
            }
            try:
                self._write_meta_locked(meta)
                self._append_jsonl_locked(session_id, body)
            except OSError as exc:
                raise RawCapturePersistenceError(str(exc)) from exc
        return event_id

    def append_transport_diagnostic(
        self,
        *,
        scanner_sequence: int | None,
        payload: bytes,
        received_at_utc: str,
        received_at_monotonic: float | None,
        transport_kind: TransportKind,
        transport_detail: str,
    ) -> str:
        event_id = str(uuid.uuid4())
        with self._lock:
            meta = self._require_active_meta()
            sequence = meta.next_sequence
            meta.next_sequence = sequence + 1
            session_id = meta.capture_session_id
            body: dict[str, Any] = {
                "record_type": "TRANSPORT",
                "event_id": event_id,
                "capture_session_id": session_id,
                "device_id": meta.device_id,
                "sequence": sequence,
                "scanner_sequence": scanner_sequence,
                "received_at_utc": received_at_utc,
                "received_at_monotonic": received_at_monotonic,
                "transport_kind": transport_kind,
                "transport_detail": transport_detail,
                **_lossless_payload_fields(payload),
            }
            try:
                self._write_meta_locked(meta)
                self._append_jsonl_locked(session_id, body)
            except OSError as exc:
                raise RawCapturePersistenceError(str(exc)) from exc
        return event_id

    def append_enrichment(
        self,
        event_id: str,
        *,
        scanner_sequence: int,
        decision: dict[str, object] | None,
        capture_photo_id: str | None = None,
        recognition_error: str | None = None,
    ) -> None:
        with self._lock:
            meta = self._require_active_meta()
            body: dict[str, Any] = {
                "record_type": "ENRICHMENT",
                "event_id": event_id,
                "capture_session_id": meta.capture_session_id,
                "scanner_sequence": scanner_sequence,
                "recorded_at_utc": _utc_now_iso(),
                "accepted": (
                    decision.get("accepted") if isinstance(decision, dict) else None
                ),
                "classification": (
                    decision.get("classification")
                    if isinstance(decision, dict)
                    else None
                ),
                "recognition": (
                    decision.get("recognition")
                    if isinstance(decision, dict)
                    else None
                ),
                "capture_photo_id": capture_photo_id,
                "recognition_error": recognition_error,
            }
            try:
                self._append_jsonl_locked(meta.capture_session_id, body)
            except OSError as exc:
                raise RawCapturePersistenceError(str(exc)) from exc

    def load_stats(self, capture_session_id: str) -> RawSessionStats:
        with self._lock:
            return self._reconcile_stats_locked(capture_session_id)

    def count_physical_events(self, capture_session_id: str) -> int:
        return self.counters_snapshot(capture_session_id)["physical_count"]  # type: ignore[return-value]

    def count_transport_events(self, capture_session_id: str) -> int:
        return self.counters_snapshot(capture_session_id)["transport_count"]  # type: ignore[return-value]

    def merged_events(self, capture_session_id: str) -> list[MergedRawEvent]:
        with self._lock:
            integrity = self._parse_jsonl_locked(capture_session_id)
        return self._merged_from_integrity(integrity)

    def merged_physical_page(
        self, capture_session_id: str, *, offset: int, limit: int
    ) -> tuple[int, list[MergedRawEvent]]:
        with self._lock:
            stats = self._reconcile_stats_locked(capture_session_id)
            need = max(0, offset) + max(1, limit)
            collected = self._collect_physical_rows_backward_locked(
                capture_session_id, max_rows=need
            )
            window = collected[max(0, offset) : max(0, offset) + max(1, limit)]
            merged = self._merged_events_from_physical_rows(window)
            return stats.physical_count, merged

    def lookup_merged_event(
        self, capture_session_id: str, event_id: str
    ) -> MergedRawEvent | None:
        with self._lock:
            integrity = self._parse_jsonl_locked(capture_session_id)
            row = integrity.physical_rows.get(event_id) or integrity.transport_rows.get(
                event_id
            )
            if row is None:
                return None
            return MergedRawEvent(
                event_id=event_id,
                sequence=int(row["sequence"]),
                scanner_sequence=int(row.get("scanner_sequence") or 0),
                received_at_utc=str(row.get("received_at_utc") or ""),
                received_at_monotonic=(
                    float(row["received_at_monotonic"])
                    if row.get("received_at_monotonic") is not None
                    else None
                ),
                payload_bytes=_payload_bytes_from_row(row),
                transport_kind=str(row.get("transport_kind") or "LINE"),
                transport_detail=(
                    str(row["transport_detail"])
                    if row.get("transport_detail") is not None
                    else None
                ),
                enrichment=integrity.enrichments.get(event_id),
            )

    def recent_merged_physical(
        self, capture_session_id: str, *, limit: int = 5
    ) -> list[MergedRawEvent]:
        with self._lock:
            return self._recent_merged_physical_locked(capture_session_id, limit=limit)

    def integrity_report(
        self, capture_session_id: str, *, deep: bool = False
    ) -> dict[str, object]:
        with self._lock:
            stats = self._reconcile_stats_locked(capture_session_id)
            if not deep:
                return {
                    "stats": stats.to_dict(),
                    "incomplete_tail": stats.incomplete_tail,
                    "parse_errors": [],
                    "physical_in_log": stats.physical_count,
                    "stats_drift": False,
                }
            integrity = self._parse_jsonl_locked(capture_session_id)
        physical_in_log = sum(
            1
            for event_id in integrity.reception_order
            if integrity.physical_rows.get(event_id, {}).get("record_type") == "PHYSICAL"
        )
        drift = stats.physical_count != physical_in_log
        return {
            "stats": stats.to_dict(),
            "incomplete_tail": integrity.incomplete_tail,
            "parse_errors": integrity.parse_errors,
            "physical_in_log": physical_in_log,
            "stats_drift": drift,
        }

    def export_jsonl_bytes(self, capture_session_id: str) -> bytes:
        with self._lock:
            path = self._events_path(capture_session_id)
            try:
                return path.read_bytes()
            except FileNotFoundError:
                return b""

    def build_export_jsonl_bytes(
        self, capture_session_id: str
    ) -> tuple[bytes, bool, int]:
        """Lossless export bytes; rebuild valid lines when the on-disk log has corruption."""
        with self._lock:
            return self._build_export_jsonl_bytes_locked(capture_session_id)

    def count_all_receptions(self, capture_session_id: str) -> int:
        return self.count_physical_events(capture_session_id) + self.count_transport_events(
            capture_session_id
        )

    def _merged_from_integrity(self, integrity: RawJsonlIntegrity) -> list[MergedRawEvent]:
        merged: list[MergedRawEvent] = []
        for event_id in integrity.reception_order:
            row = integrity.physical_rows.get(event_id) or integrity.transport_rows.get(
                event_id
            )
            if row is None:
                continue
            payload = _payload_bytes_from_row(row)
            merged.append(
                MergedRawEvent(
                    event_id=event_id,
                    sequence=int(row["sequence"]),
                    scanner_sequence=int(row.get("scanner_sequence") or 0),
                    received_at_utc=str(row.get("received_at_utc") or ""),
                    received_at_monotonic=(
                        float(row["received_at_monotonic"])
                        if row.get("received_at_monotonic") is not None
                        else None
                    ),
                    payload_bytes=payload,
                    transport_kind=str(row.get("transport_kind") or "LINE"),
                    transport_detail=(
                        str(row["transport_detail"])
                        if row.get("transport_detail") is not None
                        else None
                    ),
                    enrichment=integrity.enrichments.get(event_id),
                )
            )
        return merged

    def _find_last_newline_offset_locked(self, path: Path) -> int | None:
        size = path.stat().st_size
        if size == 0:
            return None
        offset = size
        while offset > 0:
            read_size = min(_BLOCK_SCAN_BYTES, offset)
            offset -= read_size
            with open(path, "rb") as handle:
                handle.seek(offset)
                chunk = handle.read(read_size)
            self._meter_read(read_size)
            relative = chunk.rfind(b"\n")
            if relative >= 0:
                return offset + relative
        return None

    def _read_incomplete_suffix_locked(self, path: Path) -> tuple[int, bytes]:
        size = path.stat().st_size
        if size == 0:
            return 0, b""
        last_nl = self._find_last_newline_offset_locked(path)
        if last_nl is None:
            with open(path, "rb") as handle:
                incomplete = handle.read()
            self._meter_read(len(incomplete))
            return 0, incomplete
        if last_nl == size - 1:
            return size, b""
        prefix_len = last_nl + 1
        with open(path, "rb") as handle:
            handle.seek(prefix_len)
            incomplete = handle.read()
        self._meter_read(len(incomplete))
        return prefix_len, incomplete

    def _persist_forensic_blob_locked(
        self,
        capture_session_id: str,
        payload: bytes,
        *,
        prefix: str,
        line_offset: int | None = None,
    ) -> Path:
        forensic = self._forensic_dir(capture_session_id)
        forensic.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(payload).hexdigest()[:16]
        if line_offset is not None:
            forensic_path = forensic / f"{prefix}_offset_{line_offset}_{digest}.bin"
        else:
            forensic_path = forensic / f"{prefix}_{digest}.bin"
        if forensic_path.is_file():
            return forensic_path
        self._write_bytes_atomic(forensic_path, payload)
        return forensic_path

    def _build_export_jsonl_bytes_locked(
        self, capture_session_id: str
    ) -> tuple[bytes, bool, int]:
        path = self._events_path(capture_session_id)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return b"", False, 0
        if not data:
            return b"", False, 0
        lines, tail = _split_complete_jsonl_lines(data)
        valid_chunks: list[bytes] = []
        parse_errors = 0
        recovered = False
        offset = 0
        for line_bytes in lines:
            _, err = self._parse_jsonl_line_bytes(line_bytes, line_offset=offset)
            if err:
                parse_errors += 1
                recovered = True
                self._persist_forensic_blob_locked(
                    capture_session_id,
                    line_bytes,
                    prefix="jsonl_line_error",
                    line_offset=offset,
                )
                offset += len(line_bytes) + 1
                continue
            valid_chunks.append(line_bytes + b"\n")
            offset += len(line_bytes) + 1
        if tail:
            _, err = self._parse_jsonl_line_bytes(tail, line_offset=offset)
            if err:
                parse_errors += 1
                recovered = True
                self._persist_forensic_blob_locked(
                    capture_session_id,
                    tail,
                    prefix="jsonl_line_error",
                    line_offset=offset,
                )
            else:
                valid_chunks.append(tail + b"\n")
        if not recovered:
            return data, False, 0
        return b"".join(valid_chunks), True, parse_errors

    def _parse_jsonl_line_bytes(
        self, line_bytes: bytes, *, line_offset: int
    ) -> tuple[dict[str, Any] | None, str | None]:
        try:
            text = line_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return None, f"utf8_error:@{line_offset}"
        try:
            row = json.loads(text)
        except json.JSONDecodeError as exc:
            return None, f"json_error:{exc.msg}@{line_offset}"
        if not isinstance(row, dict):
            return None, f"row_not_object@{line_offset}"
        return row, None

    def _parse_jsonl_locked(self, capture_session_id: str) -> RawJsonlIntegrity:
        path = self._events_path(capture_session_id)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return RawJsonlIntegrity({}, {}, {}, [], None, [])
        self._meter_read(len(data))
        physical: dict[str, dict[str, Any]] = {}
        transport: dict[str, dict[str, Any]] = {}
        enrichments: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        parse_errors: list[str] = []
        lines, tail = _split_complete_jsonl_lines(data)
        offset = 0
        for line_bytes in lines:
            current_offset = offset
            row, err = self._parse_jsonl_line_bytes(
                line_bytes, line_offset=current_offset
            )
            offset += len(line_bytes) + 1
            if err:
                parse_errors.append(err)
                self._persist_forensic_blob_locked(
                    capture_session_id,
                    line_bytes,
                    prefix="jsonl_line_error",
                    line_offset=current_offset,
                )
                continue
            if row is not None:
                _ingest_parsed_row(
                    row,
                    physical=physical,
                    transport=transport,
                    enrichments=enrichments,
                    order=order,
                )
        incomplete_tail: str | None = None
        if tail:
            incomplete_tail = tail.decode("utf-8", errors="replace")
        return RawJsonlIntegrity(
            physical, transport, enrichments, order, incomplete_tail, parse_errors
        )

    def _load_stats_locked(self, capture_session_id: str) -> RawSessionStats:
        path = self._stats_path(capture_session_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return RawSessionStats()
        except json.JSONDecodeError:
            return RawSessionStats()
        if not isinstance(raw, dict):
            return RawSessionStats()
        stats = RawSessionStats.from_dict(raw)
        file_size = self._events_path(capture_session_id).stat().st_size if self._events_path(
            capture_session_id
        ).is_file() else 0
        if stats.indexed_bytes > file_size:
            return RawSessionStats()
        return stats

    def rebuild_stats(self, capture_session_id: str) -> RawSessionStats:
        with self._lock:
            stats = self._rebuild_stats_from_log_locked(capture_session_id)
            self._write_stats_locked(capture_session_id, stats)
            return stats

    def _rebuild_stats_from_log_locked(self, capture_session_id: str) -> RawSessionStats:
        integrity = self._parse_jsonl_locked(capture_session_id)
        physical = sum(
            1
            for event_id in integrity.reception_order
            if integrity.physical_rows.get(event_id, {}).get("record_type") == "PHYSICAL"
        )
        transport = len(integrity.transport_rows)
        enrichment = len(integrity.enrichments)
        indexed_bytes = self._complete_prefix_byte_length_locked(capture_session_id)
        max_seq = self._max_sequence_from_integrity(integrity)
        return RawSessionStats(
            physical_count=physical,
            transport_count=transport,
            enrichment_count=enrichment,
            incomplete_tail=bool(integrity.incomplete_tail),
            parse_error_count=len(integrity.parse_errors),
            indexed_bytes=indexed_bytes,
            max_sequenced=max_seq,
        )

    def _write_stats_locked(self, capture_session_id: str, stats: RawSessionStats) -> None:
        path = self._stats_path(capture_session_id)
        self._write_json_atomic(path, stats.to_dict())

    def _bump_stats_locked(
        self,
        capture_session_id: str,
        *,
        physical_delta: int = 0,
        transport_delta: int = 0,
        enrichment_delta: int = 0,
        sequence: int | None = None,
    ) -> None:
        path = self._events_path(capture_session_id)
        end_byte = path.stat().st_size
        stats = self._load_stats_locked(capture_session_id)
        start_byte = stats.indexed_bytes
        if start_byte < 0 or start_byte > end_byte:
            rebuilt = self._rebuild_stats_from_log_locked(capture_session_id)
            self._write_stats_locked(capture_session_id, rebuilt)
            return
        if end_byte > start_byte:
            delta = self._index_jsonl_range_locked(capture_session_id, start_byte, end_byte)
            stats.physical_count += delta.physical_count
            stats.transport_count += delta.transport_count
            stats.enrichment_count += delta.enrichment_count
            stats.parse_error_count += delta.parse_error_count
            stats.max_sequenced = max(stats.max_sequenced, delta.max_sequenced)
        elif physical_delta or transport_delta or enrichment_delta:
            stats.physical_count += physical_delta
            stats.transport_count += transport_delta
            stats.enrichment_count += enrichment_delta
        stats.indexed_bytes = end_byte
        stats.incomplete_tail = False
        if sequence is not None:
            stats.max_sequenced = max(stats.max_sequenced, int(sequence))
        self._write_stats_locked(capture_session_id, stats)

    def reopen_for_tests(self, capture_session_id: str) -> RawCaptureEventStore:
        """Return a new store instance that reloads persisted session state."""
        other = RawCaptureEventStore(self._root, self._device_id)
        other.resume_session(capture_session_id)
        return other

    def _max_event_sequence_in_log(self, capture_session_id: str) -> int:
        integrity = self._parse_jsonl_locked(capture_session_id)
        return self._max_sequence_from_integrity(integrity)

    def _max_sequence_from_integrity(self, integrity: RawJsonlIntegrity) -> int:
        maximum = 0
        for event_id in integrity.reception_order:
            row = integrity.physical_rows.get(event_id) or integrity.transport_rows.get(
                event_id
            )
            if row is None:
                continue
            try:
                maximum = max(maximum, int(row["sequence"]))
            except (KeyError, TypeError, ValueError):
                continue
        return maximum

    def _read_tail_bytes_locked(self, path: Path, *, max_bytes: int = 256 * 1024) -> bytes:
        size = path.stat().st_size
        if size == 0:
            return b""
        read_size = min(size, max_bytes)
        with open(path, "rb") as handle:
            handle.seek(size - read_size)
            chunk = handle.read(read_size)
        self._meter_read(read_size)
        return chunk

    def _complete_prefix_byte_length_locked(self, capture_session_id: str) -> int:
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return 0
        size = path.stat().st_size
        if size == 0:
            return 0
        last_nl = self._find_last_newline_offset_locked(path)
        if last_nl is None:
            return 0
        if last_nl == size - 1:
            return size
        return last_nl + 1

    def _write_bytes_atomic(self, path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            fsync_directory(path.parent)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    def _truncate_events_file_locked(self, path: Path, new_size: int) -> None:
        with open(path, "r+b") as handle:
            handle.truncate(new_size)
            handle.flush()
            os.fsync(handle.fileno())
        fsync_directory(path.parent)

    def _append_newline_locked(self, path: Path) -> None:
        with open(path, "ab") as handle:
            handle.write(b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        fsync_directory(path.parent)

    def _recover_jsonl_tail_locked(self, capture_session_id: str) -> None:
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return
        size = path.stat().st_size
        if size == 0:
            return
        prefix_len, incomplete = self._read_incomplete_suffix_locked(path)
        if not incomplete:
            return
        try:
            line_text = incomplete.decode("utf-8")
            row = json.loads(line_text)
            if isinstance(row, dict) and row.get("record_type") in {
                "PHYSICAL",
                "TRANSPORT",
                "ENRICHMENT",
            }:
                self._append_newline_locked(path)
                return
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        self._persist_forensic_blob_locked(
            capture_session_id, incomplete, prefix="incomplete_jsonl_tail"
        )
        if prefix_len < size:
            self._truncate_events_file_locked(path, prefix_len)

    def _reconcile_stats_locked(
        self, capture_session_id: str, *, force_full: bool = False
    ) -> RawSessionStats:
        path = self._events_path(capture_session_id)
        if not path.is_file():
            stats = RawSessionStats()
            self._write_stats_locked(capture_session_id, stats)
            return stats
        complete_bytes = self._complete_prefix_byte_length_locked(capture_session_id)
        stats = self._load_stats_locked(capture_session_id)
        needs_full = force_full or stats.indexed_bytes == 0
        if not needs_full and stats.indexed_bytes > complete_bytes:
            needs_full = True
        if not needs_full and stats.indexed_bytes < complete_bytes:
            delta_stats = self._index_jsonl_range_locked(
                capture_session_id, stats.indexed_bytes, complete_bytes
            )
            stats.physical_count += delta_stats.physical_count
            stats.transport_count += delta_stats.transport_count
            stats.enrichment_count += delta_stats.enrichment_count
            stats.parse_error_count += delta_stats.parse_error_count
            stats.max_sequenced = max(stats.max_sequenced, delta_stats.max_sequenced)
            stats.indexed_bytes = complete_bytes
            stats.incomplete_tail = delta_stats.incomplete_tail
            self._write_stats_locked(capture_session_id, stats)
            return stats
        if not needs_full and stats.indexed_bytes == complete_bytes:
            stats.incomplete_tail = not self._file_ends_with_newline(capture_session_id)
            return stats
        rebuilt = self._rebuild_stats_from_log_locked(capture_session_id)
        self._write_stats_locked(capture_session_id, rebuilt)
        return rebuilt

    def _index_jsonl_range_locked(
        self, capture_session_id: str, start_byte: int, end_byte: int
    ) -> RawSessionStats:
        path = self._events_path(capture_session_id)
        read_len = max(0, end_byte - start_byte)
        with open(path, "rb") as handle:
            handle.seek(max(0, start_byte))
            chunk = handle.read(read_len)
        self._meter_read(read_len)
        if not chunk:
            return RawSessionStats(indexed_bytes=end_byte)
        scan_at = 0
        if start_byte > 0:
            with open(path, "rb") as handle:
                handle.seek(start_byte - 1)
                previous = handle.read(1)
            self._meter_read(1)
            if previous != b"\n":
                relative_nl = chunk.find(b"\n")
                if relative_nl < 0:
                    return RawSessionStats(incomplete_tail=True)
                scan_at = relative_nl + 1
        lines, tail = _split_complete_jsonl_lines(chunk[scan_at:])
        line_offset = start_byte + scan_at
        physical = 0
        transport = 0
        enrichment = 0
        parse_errors = 0
        max_seq = 0
        for line_bytes in lines:
            if not line_bytes.strip():
                line_offset += len(line_bytes) + 1
                continue
            current_offset = line_offset
            row, err = self._parse_jsonl_line_bytes(
                line_bytes, line_offset=current_offset
            )
            line_offset += len(line_bytes) + 1
            if err or row is None:
                parse_errors += 1
                self._persist_forensic_blob_locked(
                    capture_session_id,
                    line_bytes,
                    prefix="jsonl_line_error",
                    line_offset=current_offset,
                )
                continue
            record_type = row.get("record_type")
            if record_type == "PHYSICAL":
                physical += 1
            elif record_type == "TRANSPORT":
                transport += 1
            elif record_type == "ENRICHMENT":
                enrichment += 1
            if record_type in {"PHYSICAL", "TRANSPORT"}:
                try:
                    max_seq = max(max_seq, int(row["sequence"]))
                except (KeyError, TypeError, ValueError):
                    pass
        return RawSessionStats(
            physical_count=physical,
            transport_count=transport,
            enrichment_count=enrichment,
            parse_error_count=parse_errors,
            max_sequenced=max_seq,
            incomplete_tail=bool(tail),
        )

    def _iter_jsonl_line_bytes_backward_locked(
        self, path: Path, *, max_lines: int | None = None
    ):
        """Yield complete JSONL line payloads from newest to oldest."""
        size = path.stat().st_size
        if size == 0:
            return
        window = self._reverse_scan_window
        carry = b""
        pos = size
        yielded = 0
        while pos > 0 and (max_lines is None or yielded < max_lines):
            read_len = min(window, pos)
            pos -= read_len
            with open(path, "rb") as handle:
                handle.seek(pos)
                chunk = handle.read(read_len)
            self._meter_read(read_len)
            data = chunk + carry
            if pos > 0:
                delimiter = data.find(b"\n")
                if delimiter < 0:
                    carry = data
                    continue
                carry = data[:delimiter]
                lines_block = data[delimiter + 1 :]
            else:
                lines_block = data
                carry = b""
            if not lines_block:
                continue
            for line_bytes in reversed(lines_block.split(b"\n")):
                if not line_bytes:
                    continue
                yield line_bytes
                yielded += 1
                if max_lines is not None and yielded >= max_lines:
                    return
        if carry and (max_lines is None or yielded < max_lines):
            yield carry

    def _file_ends_with_newline(self, capture_session_id: str) -> bool:
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return True
        size = path.stat().st_size
        if size == 0:
            return True
        with open(path, "rb") as handle:
            handle.seek(size - 1)
            last = handle.read(1)
        self._meter_read(1)
        return last == b"\n"

    def _rows_from_backward_lines_locked(
        self, path: Path, *, max_physical: int
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        physical_rows: list[dict[str, Any]] = []
        enrichments: dict[str, dict[str, Any]] = {}
        for line_bytes in self._iter_jsonl_line_bytes_backward_locked(path):
            row, err = self._parse_jsonl_line_bytes(line_bytes, line_offset=-1)
            if err or row is None:
                continue
            record_type = row.get("record_type")
            event_id = str(row.get("event_id") or "")
            if record_type == "ENRICHMENT" and event_id:
                enrichments.setdefault(event_id, row)
            elif record_type == "PHYSICAL" and event_id:
                physical_rows.append(row)
                if len(physical_rows) >= max_physical:
                    break
        return physical_rows, enrichments

    def _recent_merged_physical_locked(
        self, capture_session_id: str, *, limit: int
    ) -> list[MergedRawEvent]:
        limit = max(1, limit)
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return []
        physical_rows, enrichments = self._rows_from_backward_lines_locked(
            path, max_physical=limit
        )
        return self._merged_events_from_physical_rows(
            [(row, enrichments.get(str(row.get("event_id") or ""))) for row in physical_rows]
        )

    def _collect_physical_rows_backward_locked(
        self, capture_session_id: str, *, max_rows: int
    ) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
        max_rows = max(1, max_rows)
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return []
        physical_rows, enrichments = self._rows_from_backward_lines_locked(
            path, max_physical=max_rows
        )
        return [
            (row, enrichments.get(str(row.get("event_id") or ""))) for row in physical_rows
        ]

    def _merged_events_from_physical_rows(
        self, rows: list[tuple[dict[str, Any], dict[str, Any] | None]]
    ) -> list[MergedRawEvent]:
        merged: list[MergedRawEvent] = []
        for row, enrichment in rows:
            event_id = str(row["event_id"])
            payload = _payload_bytes_from_row(row)
            merged.append(
                MergedRawEvent(
                    event_id=event_id,
                    sequence=int(row["sequence"]),
                    scanner_sequence=int(row.get("scanner_sequence") or 0),
                    received_at_utc=str(row.get("received_at_utc") or ""),
                    received_at_monotonic=(
                        float(row["received_at_monotonic"])
                        if row.get("received_at_monotonic") is not None
                        else None
                    ),
                    payload_bytes=payload,
                    transport_kind=str(row.get("transport_kind") or "LINE"),
                    transport_detail=(
                        str(row["transport_detail"])
                        if row.get("transport_detail") is not None
                        else None
                    ),
                    enrichment=enrichment,
                )
            )
        return merged

    def _sync_meta_next_sequence_locked(self, meta: RawCaptureSessionMeta) -> None:
        floor = self._max_event_sequence_in_log(meta.capture_session_id)
        if meta.next_sequence <= floor:
            meta.next_sequence = floor + 1

    def _require_active_meta(self) -> RawCaptureSessionMeta:
        if self._active_meta is None:
            raise RawCapturePersistenceError("raw_capture_session_not_active")
        return self._active_meta

    def _write_meta_locked(self, meta: RawCaptureSessionMeta) -> None:
        path = self._meta_path(meta.capture_session_id)
        self._session_dir(meta.capture_session_id).mkdir(parents=True, exist_ok=True)
        self._write_json_atomic(path, meta.to_dict())

    def _append_jsonl_locked(self, capture_session_id: str, payload: dict[str, Any]) -> None:
        path = self._events_path(capture_session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        encoded = (line + "\n").encode("utf-8")
        with open(path, "ab") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        fsync_directory(path.parent)
        record_type = payload.get("record_type")
        physical_delta = 1 if record_type == "PHYSICAL" else 0
        transport_delta = 1 if record_type == "TRANSPORT" else 0
        enrichment_delta = 1 if record_type == "ENRICHMENT" else 0
        sequence = payload.get("sequence")
        try:
            self._bump_stats_locked(
                capture_session_id,
                physical_delta=physical_delta,
                transport_delta=transport_delta,
                enrichment_delta=enrichment_delta,
                sequence=int(sequence) if sequence is not None else None,
            )
        except OSError:
            pass

    def _write_json_atomic(self, path: Path, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            fsync_directory(path.parent)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def _payload_bytes_from_row(row: dict[str, Any]) -> bytes:
    b64 = row.get("payload_bytes_b64")
    if isinstance(b64, str) and b64:
        return base64.b64decode(b64.encode("ascii"))
    text = row.get("payload_text")
    if isinstance(text, str):
        return text.encode("utf-8")
    return b""


def decode_payload_for_recognition(payload: bytes) -> str:
    """UTF-8 decode for recognition only; invalid bytes become U+FFFD."""
    return payload.decode("utf-8", errors="replace")