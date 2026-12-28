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


class RawCaptureEventStore:
    def __init__(self, root: Path, device_id: str) -> None:
        self._root = root
        self._device_id = device_id
        self._lock = threading.Lock()
        self._active_meta: RawCaptureSessionMeta | None = None

    @property
    def root(self) -> Path:
        return self._root

    def _session_dir(self, capture_session_id: str) -> Path:
        return self._root / capture_session_id

    def _meta_path(self, capture_session_id: str) -> Path:
        return self._session_dir(capture_session_id) / "meta.json"

    def _events_path(self, capture_session_id: str) -> Path:
        return self._session_dir(capture_session_id) / "events.jsonl"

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
            self._sync_meta_next_sequence_locked(meta)
            if existing is None or meta.next_sequence != previous_next:
                self._write_meta_locked(meta)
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
            self._sync_meta_next_sequence_locked(meta)
            self._write_meta_locked(meta)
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

    def merged_events(self, capture_session_id: str) -> list[MergedRawEvent]:
        path = self._events_path(capture_session_id)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        physical: dict[str, dict[str, Any]] = {}
        enrichments: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            record_type = row.get("record_type")
            event_id = str(row.get("event_id") or "")
            if record_type in {"PHYSICAL", "TRANSPORT"} and event_id:
                physical[event_id] = row
                order.append(event_id)
            elif record_type == "ENRICHMENT" and event_id:
                enrichments[event_id] = row
        merged: list[MergedRawEvent] = []
        for event_id in order:
            row = physical[event_id]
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
                    enrichment=enrichments.get(event_id),
                )
            )
        return merged

    def count_all_receptions(self, capture_session_id: str) -> int:
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return 0
        count = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("record_type") in {"PHYSICAL", "TRANSPORT"}:
                count += 1
        return count

    def reopen_for_tests(self, capture_session_id: str) -> RawCaptureEventStore:
        """Return a new store instance that reloads persisted session state."""
        other = RawCaptureEventStore(self._root, self._device_id)
        other.resume_session(capture_session_id)
        return other

    def _max_event_sequence_in_log(self, capture_session_id: str) -> int:
        path = self._events_path(capture_session_id)
        if not path.is_file():
            return 0
        maximum = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            if row.get("record_type") not in {"PHYSICAL", "TRANSPORT"}:
                continue
            try:
                maximum = max(maximum, int(row["sequence"]))
            except (KeyError, TypeError, ValueError):
                continue
        return maximum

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
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        fsync_directory(path.parent)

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