"""Ephemeral aisle capture, photo evidence, and atomic Dinamic Scanner TXT export."""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from camera import Camera, CameraError, CaptureJpegResult
from capture_session_store import (
    PHOTO_ASSOCIATION_CAMERA_DISABLED,
    PHOTO_ASSOCIATION_CAMERA_UNAVAILABLE,
    PHOTO_ASSOCIATION_CAPTURING,
    PHOTO_ASSOCIATION_COMPLETE,
    PHOTO_ASSOCIATION_FAILED,
    PHOTO_ASSOCIATION_INTERRUPTED,
    PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT,
    PHOTO_ASSOCIATION_PERSIST_FAILED,
    PHOTO_ASSOCIATION_QUEUE_SATURATED,
    CaptureSessionState,
    CaptureSessionStore,
    PhotoCaptureRecord,
)
from inventory_context import (
    InventoryContextError,
    resolve_or_provision_aisle_for_capture,
)
from raw_capture_store import (
    RAW_CAPTURE_NOT_ACTIVE_PREFIX,
    RAW_PERSISTENCE_ERROR_PREFIX,
    RawCaptureEventStore,
    RawCapturePersistenceError,
    is_raw_acquisition_fatal_error,
)
from recognition import RecognitionService
from scan_semantics import build_audit_scan_semantics, build_scan_semantics
from scanner_service import RawScanLine, Reading, SerialTransportError

LOGGER = logging.getLogger(__name__)

_CAMERA_OPERATION_ERRORS = (CameraError, OSError, TimeoutError, ValueError)


class CaptureError(ValueError):
    """A local capture cannot start, record, or export safely."""


@dataclass(frozen=True)
class ExportRecord:
    sequence: int
    line: str


@dataclass(frozen=True)
class _PhotoCaptureJob:
    capture_photo_id: str
    sequence_number: int
    scanner_sequence: int
    export_line: str
    file_name: str
    session_id: str
    event_id: str | None
    frame_received_at_utc: str
    frame_received_at_monotonic: float | None
    enqueued_at_monotonic: float


@dataclass(frozen=True)
class _PhotoReservation:
    capture_photo_id: str | None
    job: _PhotoCaptureJob | None
    reserved_inflight: bool


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _photo_pipeline_config_from_environment() -> tuple[int, float, float]:
    try:
        max_pending = int(os.environ.get("DINAMIC_PHOTO_QUEUE_MAX_PENDING", "32"))
        late_ms = float(os.environ.get("DINAMIC_PHOTO_LATE_ASSOCIATION_THRESHOLD_MS", "500"))
        finish_timeout = float(
            os.environ.get("DINAMIC_PHOTO_PIPELINE_FINISH_TIMEOUT_SEC", "120")
        )
    except (TypeError, ValueError) as exc:
        raise CaptureError("photo_pipeline_configuration_invalid") from exc
    return max(1, max_pending), max(0.0, late_ms), max(5.0, finish_timeout)


def _ms_between(start: float, end: float) -> float:
    return max(0.0, (end - start) * 1000.0)


def _percentile(samples: list[float], pct: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


class CaptureService:
    """Owns aisle capture; durable per-session state when a camera store is configured."""

    def __init__(
        self,
        recognition: RecognitionService,
        export_directory: Path,
        *,
        camera: Camera | None = None,
        session_store: CaptureSessionStore | None = None,
        raw_event_store: RawCaptureEventStore | None = None,
        photos_root: Path | None = None,
        bind_inventory_context: bool = True,
        photo_queue_max_pending: int | None = None,
        photo_late_association_threshold_ms: float | None = None,
        photo_pipeline_finish_timeout_sec: float | None = None,
    ) -> None:
        self._recognition = recognition
        self._export_directory = export_directory
        self._camera = camera
        self._session_store = session_store
        self._raw_event_store = raw_event_store
        self._photos_root = photos_root or (export_directory / "photos")
        self._bind_inventory_context = bind_inventory_context
        self._inventory_id: str | None = None
        self._aisle_id: str | None = None
        self._lock = threading.Lock()
        self._state = "IDLE"
        self._accepting_records = True
        self._aisle_code: str | None = None
        self._selection: dict[str, object] | None = None
        self._records: list[ExportRecord] = []
        self._photo_records: list[PhotoCaptureRecord] = []
        self._capture_session_id: str | None = None
        self._next_sequence_number = 1
        self._accepted_count = 0
        self._physical_count = 0
        self._f2_accepted_count = 0
        self._rejected_count = 0
        self._not_exportable_count = 0
        self._listener_error: str | None = None
        self._started_at: str | None = None
        self._finished_at: str | None = None
        self._filename: str | None = None
        self._archived_filename: str | None = None
        self._error: str | None = None
        self._photo_queue: queue.Queue[_PhotoCaptureJob | None] | None = None
        self._photo_worker: threading.Thread | None = None
        self._pipeline_cond = threading.Condition()
        self._pipeline_inflight = 0
        self._pipeline_fatal_error: str | None = None
        self._camera_session_epoch = 0
        self._camera_open_epoch: int | None = None
        self._camera_io_lock = threading.Lock()
        self._event_id_to_photo_id: dict[str, str] = {}
        env_max, env_late_ms, env_finish = _photo_pipeline_config_from_environment()
        self._photo_queue_max_pending = photo_queue_max_pending or env_max
        self._photo_late_threshold_ms = (
            photo_late_association_threshold_ms
            if photo_late_association_threshold_ms is not None
            else env_late_ms
        )
        self._photo_pipeline_finish_timeout = (
            photo_pipeline_finish_timeout_sec
            if photo_pipeline_finish_timeout_sec is not None
            else env_finish
        )
        self._photo_queue_saturation_count = 0
        self._photo_worker_degradation: str | None = None
        self._photo_last_total_latency_ms: float | None = None
        self._photo_total_latency_samples: deque[float] = deque(maxlen=2000)
        self._camera_state = "enabled" if self._camera is not None else "disabled"
        if self._session_store is not None and self._camera is not None:
            self._photo_queue = queue.Queue(maxsize=self._photo_queue_max_pending)
            self._photo_worker = threading.Thread(
                target=self._photo_worker_loop,
                name="capture-photo-worker",
                daemon=True,
            )
            self._photo_worker.start()
        self._restore_active_session_if_present()
        self._restore_recoverable_session_if_present()

    def start(self, aisle_code: object, *, inventory_id: object | None = None) -> dict[str, object]:
        code = _validate_aisle_code(aisle_code)
        selection = self._recognition.selection()
        if not selection.get("client_id"):
            raise CaptureError("client_selection_required")
        requested_inventory_id = (
            inventory_id.strip() if isinstance(inventory_id, str) else None
        )
        bound_inventory_id: str | None = None
        aisle_id: str | None = None
        if self._session_store is not None and self._bind_inventory_context:
            try:
                resolved = resolve_or_provision_aisle_for_capture(
                    code,
                    inventory_id=requested_inventory_id,
                    client_id=str(selection.get("client_id") or "") or None,
                )
            except InventoryContextError as exc:
                raise CaptureError(exc.code) from exc
            bound_inventory_id = resolved.inventory_id
            aisle_id = resolved.aisle_id
        with self._lock:
            if self._state != "IDLE" and self._state != "FINISHED":
                raise CaptureError("capture_requires_resolution")
            self._state = "ACTIVE"
            self._accepting_records = True
            self._aisle_code = code
            self._inventory_id = bound_inventory_id
            self._aisle_id = aisle_id
            self._selection = selection
            self._records = []
            self._photo_records = []
            self._capture_session_id = str(uuid.uuid4())
            self._next_sequence_number = 1
            self._accepted_count = 0
            self._physical_count = 0
            self._f2_accepted_count = 0
            self._rejected_count = 0
            self._not_exportable_count = 0
            self._started_at = _utc_now_iso()
            self._finished_at = None
            self._filename = None
            self._archived_filename = None
            self._error = None
            self._listener_error = None
            self._event_id_to_photo_id = {}
            self._photo_queue_saturation_count = 0
            self._photo_worker_degradation = None
            self._photo_last_total_latency_ms = None
            self._photo_total_latency_samples.clear()
            self._pipeline_inflight = 0
            if self._raw_event_store is not None:
                self._raw_event_store.end_session()
            self._begin_raw_session_locked(selection)
            self._persist_session_locked()
            LOGGER.info(
                "capture started aisle=%s session=%s",
                code,
                self._capture_session_id,
            )
            snapshot = self._snapshot_locked()
            self._camera_session_epoch += 1
            open_epoch = self._camera_session_epoch
        threading.Thread(
            target=lambda: self._open_camera_session_async(open_epoch),
            name="camera-session-open",
            daemon=True,
        ).start()
        return snapshot

    def abort_start(self, error: str) -> dict[str, object]:
        with self._lock:
            if self._state != "ACTIVE" or self._records:
                raise CaptureError("capture_abort_not_available")
            self._state = "IDLE"
            self._accepting_records = False
            self._aisle_code = None
            self._selection = None
            self._started_at = None
            self._capture_session_id = None
            self._error = error
            if self._session_store is not None:
                self._session_store.clear_active_pointer()
            snapshot = self._snapshot_locked()
        self._close_camera_session()
        return snapshot

    def ingest_serial_line(self, line: RawScanLine, scanner_sequence: int) -> str:
        """Persist a physical scan before recognition.

        When ``raw_event_store`` is configured for an active capture session, persistence
        failures raise ``CaptureError`` (fatal). Operators should treat ``capture.error``
        together with ``scanner.acquisition_halted`` as a stopped acquisition.
        """
        with self._lock:
            self._raise_if_pipeline_fatal()
            if not self._require_raw_ingest_or_skip_locked():
                return ""
        received_at_utc = (
            datetime.fromtimestamp(line.received_at, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
        try:
            return self._raw_event_store.append_physical_event(
                scanner_sequence=scanner_sequence,
                payload=line.payload,
                received_at_utc=received_at_utc,
                received_at_monotonic=line.received_at_monotonic,
                transport_kind="EMPTY_PAYLOAD" if line.payload == b"" else "LINE",
            )
        except RawCapturePersistenceError as exc:
            with self._lock:
                self._fail_raw_persistence_locked(str(exc))

    def report_serial_transport_error(
        self, exc: SerialTransportError, scanner_sequence: int | None
    ) -> None:
        with self._lock:
            if self._raw_event_store is None or self._capture_session_id is None:
                return
            if self._state != "ACTIVE":
                raise CaptureError(
                    f"{RAW_CAPTURE_NOT_ACTIVE_PREFIX} capture_state={self._state}"
                )
        try:
            self._raw_event_store.append_transport_diagnostic(
                scanner_sequence=scanner_sequence,
                payload=exc.partial_payload,
                received_at_utc=_utc_now_iso(),
                received_at_monotonic=time.monotonic(),
                transport_kind="BUFFER_OVERFLOW",
                transport_detail=str(exc),
            )
        except RawCapturePersistenceError as err:
            with self._lock:
                self._fail_raw_persistence_locked(str(err))

    def record(self, reading: Reading) -> None:
        job_to_enqueue: _PhotoCaptureJob | None = None
        enrichment_photo_id: str | None = None
        with self._lock:
            self._raise_if_pipeline_fatal()
            if self._state != "ACTIVE" or not self._accepting_records:
                return
            self._physical_count += 1
            decision = reading.decision or {}
            semantics_dict: dict[str, Any] | None = None
            export_line = reading.value
            if decision.get("accepted") is True:
                self._f2_accepted_count += 1
                line = _export_line(reading.value, decision)
                if line is None:
                    self._not_exportable_count += 1
                    semantics = build_audit_scan_semantics(reading.value, decision)
                    semantics_dict = semantics.to_dict()
                else:
                    semantics = build_scan_semantics(
                        reading.value,
                        decision,
                        export_line=line,
                    )
                    semantics_dict = semantics.to_dict() if semantics is not None else None
                    self._accepted_count += 1
                    self._records.append(ExportRecord(reading.sequence, line))
                    export_line = line
            else:
                self._rejected_count += 1
                semantics = build_audit_scan_semantics(reading.value, decision)
                semantics_dict = semantics.to_dict()

            reservation = self._reserve_photo_association_locked(
                reading,
                export_line=export_line,
                scan_semantics=semantics_dict,
            )
            enrichment_photo_id = reservation.capture_photo_id
            job_to_enqueue = reservation.job
            if reservation.reserved_inflight:
                with self._pipeline_cond:
                    self._pipeline_inflight += 1
            try:
                self._persist_session_locked()
            except Exception as exc:
                if reservation.capture_photo_id is not None:
                    self._photo_records = [
                        p
                        for p in self._photo_records
                        if p.capture_photo_id != reservation.capture_photo_id
                    ]
                    if reading.event_id:
                        self._event_id_to_photo_id.pop(reading.event_id, None)
                if reservation.reserved_inflight:
                    with self._pipeline_cond:
                        self._pipeline_inflight -= 1
                        self._pipeline_cond.notify_all()
                message = f"{type(exc).__name__}: {exc}"
                self._pipeline_fatal_error = (
                    f"capture_metadata_persistence_failed: {message}"
                )
                self._accepting_records = False
                self._error = self._pipeline_fatal_error
                job_to_enqueue = None
                raise CaptureError(self._pipeline_fatal_error) from exc
            self._enrich_raw_locked(reading, enrichment_photo_id)
            if job_to_enqueue is not None:
                self._enqueue_photo_job_locked(job_to_enqueue)

    def _reserve_photo_association_locked(
        self,
        reading: Reading,
        *,
        export_line: str,
        scan_semantics: dict[str, Any] | None,
    ) -> _PhotoReservation:
        if self._session_store is None or self._capture_session_id is None:
            return _PhotoReservation(None, None, False)
        received_at_monotonic = reading.received_at_monotonic
        frame_utc = (
            datetime.fromtimestamp(reading.received_at, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
            if reading.received_at
            else _utc_now_iso()
        )
        timing_base: dict[str, Any] = {
            "frame_received_at_utc": frame_utc,
            "frame_latency_comparable": received_at_monotonic is not None,
            "timestamp_precision": "measured"
            if received_at_monotonic is not None
            else "estimated",
        }
        if received_at_monotonic is not None:
            timing_base["frame_received_at_monotonic"] = received_at_monotonic
        else:
            timing_base["latency_note"] = "serial_received_at_monotonic_missing"
        capture_photo_id = str(uuid.uuid4())
        sequence_number = self._next_sequence_number
        self._next_sequence_number += 1
        if reading.event_id:
            self._event_id_to_photo_id[reading.event_id] = capture_photo_id

        if self._camera is None:
            self._photo_records.append(
                PhotoCaptureRecord(
                    capture_photo_id=capture_photo_id,
                    sequence_number=sequence_number,
                    scanner_sequence=reading.sequence,
                    export_line=export_line,
                    status="PHOTO_FAILED",
                    captured_at=_utc_now_iso(),
                    file_name=None,
                    error="camera_disabled",
                    scan_semantics=scan_semantics,
                    event_id=reading.event_id,
                    association_state=PHOTO_ASSOCIATION_CAMERA_DISABLED,
                    photo_timing=timing_base,
                )
            )
            return _PhotoReservation(capture_photo_id, None, False)

        file_name = _photo_file_name(capture_photo_id, sequence_number)
        reserved_at = _utc_now_iso()
        self._photo_records.append(
            PhotoCaptureRecord(
                capture_photo_id=capture_photo_id,
                sequence_number=sequence_number,
                scanner_sequence=reading.sequence,
                export_line=export_line,
                status="CAPTURING",
                captured_at=reserved_at,
                file_name=file_name,
                scan_semantics=scan_semantics,
                event_id=reading.event_id,
                association_state=PHOTO_ASSOCIATION_CAPTURING,
                photo_timing={**timing_base, "reserved_at_utc": reserved_at},
            )
        )
        job = _PhotoCaptureJob(
            capture_photo_id=capture_photo_id,
            sequence_number=sequence_number,
            scanner_sequence=reading.sequence,
            export_line=export_line,
            file_name=file_name,
            session_id=self._capture_session_id,
            event_id=reading.event_id,
            frame_received_at_utc=frame_utc,
            frame_received_at_monotonic=received_at_monotonic,
            enqueued_at_monotonic=time.monotonic(),
        )
        return _PhotoReservation(capture_photo_id, job, True)

    def _enqueue_photo_job_locked(self, job: _PhotoCaptureJob) -> None:
        """Enqueue a reserved job; ``record()`` must hold ``self._lock``."""
        assert self._photo_queue is not None
        try:
            self._photo_queue.put(job, block=False)
        except queue.Full:
            self._photo_queue_saturation_count += 1
            self._photo_worker_degradation = "photo_queue_saturated"
            LOGGER.warning(
                "photo queue saturated session=%s photo=%s depth=%s",
                job.session_id,
                job.capture_photo_id,
                self._photo_queue.qsize(),
            )
            self._update_photo_record(
                job.capture_photo_id,
                status="PHOTO_FAILED",
                photo_sha256=None,
                photo_size_bytes=None,
                error="photo_queue_saturated",
                association_state=PHOTO_ASSOCIATION_QUEUE_SATURATED,
                photo_timing_patch={
                    "enqueued_at_monotonic": job.enqueued_at_monotonic,
                    "queue_wait_ms": 0.0,
                },
            )
            with self._pipeline_cond:
                self._pipeline_inflight -= 1
                self._pipeline_cond.notify_all()

    def report_listener_error(self, exc: Exception) -> None:
        with self._lock:
            if self._state == "ACTIVE":
                self._listener_error = f"{type(exc).__name__}: {exc}"
                LOGGER.error(
                    "capture listener failed aisle=%s error=%s",
                    self._aisle_code,
                    self._listener_error,
                )

    def finish(self) -> dict[str, object]:
        with self._lock:
            if self._state not in {"ACTIVE", "EXPORT_FAILED"}:
                raise CaptureError("capture_not_active")
            self._accepting_records = False
        self._wait_for_photo_pipeline_idle(timeout=self._photo_pipeline_finish_timeout)
        self._raise_if_pipeline_fatal()
        with self._lock:
            if self._state not in {"ACTIVE", "EXPORT_FAILED"}:
                raise CaptureError("capture_not_active")
            if any(p.status == "CAPTURING" for p in self._photo_records):
                raise CaptureError("capture_photos_not_terminal")
            if not self._records:
                self._state = "FINISHED"
                self._finished_at = _utc_now_iso()
                self._filename = None
                self._error = None
                self._persist_session_locked()
                self._end_raw_session_locked()
                LOGGER.info(
                    "capture finished without export aisle=%s physical=%s f2_accepted=%s",
                    self._aisle_code,
                    self._physical_count,
                    self._f2_accepted_count,
                )
                snapshot = self._snapshot_locked()
            else:
                assert self._aisle_code is not None
                filename = f"{self._aisle_code}.txt"
                content = "\n".join(record.line for record in self._records) + "\n"
                try:
                    archived_filename = _write_atomic_preserving_existing(
                        self._export_directory,
                        filename,
                        content,
                    )
                except OSError as exc:
                    self._state = "EXPORT_FAILED"
                    self._error = f"export_write_failed: {type(exc).__name__}: {exc}"
                    self._persist_session_locked()
                    LOGGER.exception("capture export failed aisle=%s", self._aisle_code)
                    raise CaptureError(self._error) from exc
                self._state = "FINISHED"
                self._finished_at = _utc_now_iso()
                self._filename = filename
                self._archived_filename = archived_filename
                self._error = None
                self._persist_session_locked()
                self._end_raw_session_locked()
                LOGGER.info(
                    "capture export succeeded aisle=%s filename=%s archived_filename=%s",
                    self._aisle_code,
                    filename,
                    archived_filename,
                )
                snapshot = self._snapshot_locked()
        self._close_camera_session()
        return snapshot

    def mark_export_failed(self, error: str) -> dict[str, object]:
        """Mark capture export failure.

        When TXT export already finished (state FINISHED), only the package/ZIP
        pointer (``filename``) is cleared. ``archived_filename`` and ``finished_at``
        remain so operators can still recover the legacy TXT artifact.
        """
        with self._lock:
            if self._state not in {"ACTIVE", "FINISHED", "EXPORT_FAILED"}:
                raise CaptureError("capture_not_active")
            self._state = "EXPORT_FAILED"
            self._accepting_records = False
            self._error = error
            self._filename = None
            self._persist_session_locked()
            return self._snapshot_locked()

    def wait_for_photo_pipeline_idle(self, timeout: float | None = 5.0) -> None:
        """Block until queued/in-flight photo captures finish (tests and finish())."""
        self._wait_for_photo_pipeline_idle(timeout=timeout)

    def shutdown(self, timeout: float = 5.0) -> None:
        """Stop the photo worker thread (tests and graceful teardown)."""
        if self._photo_queue is None or self._photo_worker is None:
            return
        try:
            self.wait_for_photo_pipeline_idle(timeout=timeout)
        except Exception:
            pass
        try:
            self._photo_queue.put_nowait(None)
        except queue.Full:
            self._photo_queue.put(None, timeout=timeout)
        worker = self._photo_worker
        if worker.is_alive():
            worker.join(timeout=timeout)

    def mark_package_export_succeeded(self) -> dict[str, object]:
        """Clear package export failure and return capture to FINISHED when recoverable."""
        with self._lock:
            if self._state == "FINISHED" and not self._error:
                return self._snapshot_locked()
            if self._state != "EXPORT_FAILED":
                raise CaptureError("capture_export_recovery_not_available")
            if not self._records and not self._photo_records:
                raise CaptureError("capture_export_recovery_empty")
            self._state = "FINISHED"
            self._error = None
            self._persist_session_locked()
            return self._snapshot_locked()

    def photo_pipeline_telemetry(self) -> dict[str, object]:
        with self._lock:
            return self._photo_pipeline_metrics_locked()

    def load_finished_session(self, capture_session_id: str) -> dict[str, object] | None:
        if self._session_store is None:
            return None
        stored = self._session_store.load_session(capture_session_id)
        if stored is None or stored.state != "FINISHED":
            return None
        return _snapshot_from_state(stored)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, object]:
        selection = self._selection or {}
        photos = [_photo_record_snapshot_dict(record) for record in self._photo_records]
        return {
            "state": self._state,
            "aisle_code": self._aisle_code,
            "capture_session_id": self._capture_session_id,
            "client_id": selection.get("client_id"),
            "supplier_id": selection.get("supplier_id"),
            "selection_mode": selection.get("selection_mode"),
            "accepted_count": self._accepted_count,
            "physical_count": self._physical_count,
            "f2_accepted_count": self._f2_accepted_count,
            "rejected_count": self._rejected_count,
            "not_exportable_count": self._not_exportable_count,
            "started_at": self._started_at,
            "finished_at": self._finished_at,
            "filename": self._filename,
            "archived_filename": self._archived_filename,
            "error": self._error,
            "listener_error": self._listener_error,
            "raw_persistence_fatal": is_raw_acquisition_fatal_error(self._error),
            "photos": photos,
            "next_sequence_number": self._next_sequence_number,
            "photo_pipeline": self._photo_pipeline_metrics_locked(),
        }

    def _open_camera_session_async(self, epoch: int) -> None:
        camera = self._camera
        if camera is None:
            return
        with self._lock:
            if epoch != self._camera_session_epoch:
                return
        try:
            if hasattr(camera, "open_capture_session"):
                camera.open_capture_session()  # type: ignore[attr-defined]
        except _CAMERA_OPERATION_ERRORS as exc:
            LOGGER.warning("async camera session open failed (non-fatal): %s", exc)
            return
        with self._lock:
            if epoch == self._camera_session_epoch:
                self._camera_open_epoch = epoch
                return
            owner_epoch = self._camera_open_epoch
        if owner_epoch is not None and owner_epoch != epoch:
            return
        if hasattr(camera, "close_capture_session"):
            with self._camera_io_lock:
                camera.close_capture_session()  # type: ignore[attr-defined]

    def _open_camera_session(self) -> None:
        camera = self._camera
        if camera is not None and hasattr(camera, "open_capture_session"):
            camera.open_capture_session()  # type: ignore[attr-defined]

    def _close_camera_session(self) -> None:
        # Bump epoch under main lock first; never acquire _camera_io_lock while holding _lock.
        with self._lock:
            self._camera_session_epoch += 1
            camera = self._camera
            self._camera_open_epoch = None
        if camera is not None and hasattr(camera, "close_capture_session"):
            with self._camera_io_lock:
                camera.close_capture_session()  # type: ignore[attr-defined]

    def _photo_worker_loop(self) -> None:
        assert self._photo_queue is not None
        while True:
            job = self._photo_queue.get()
            if job is None:
                self._photo_queue.task_done()
                break
            try:
                self._execute_photo_job(job)
            except Exception as exc:
                LOGGER.exception("unexpected photo worker error: %s", exc)
                self._mark_photo_job_interrupted(job, exc)
            finally:
                with self._pipeline_cond:
                    self._pipeline_inflight -= 1
                    self._pipeline_cond.notify_all()
                self._photo_queue.task_done()

    def _execute_photo_job(self, job: _PhotoCaptureJob) -> None:
        assert self._camera is not None
        photos_dir = self._session_photos_dir(job.session_id)
        photos_dir.mkdir(parents=True, exist_ok=True)
        final_path = photos_dir / job.file_name
        work_started = time.monotonic()
        with self._lock:
            self._patch_photo_timing(
                job.capture_photo_id,
                {
                    "enqueued_at_monotonic": job.enqueued_at_monotonic,
                    "work_started_at_monotonic": work_started,
                    "queue_wait_ms": _ms_between(
                        job.enqueued_at_monotonic, work_started
                    ),
                },
            )
        try:
            capture_result = _capture_jpeg_timed(self._camera)
            jpeg = capture_result.jpeg
            if not jpeg:
                raise CameraError("empty_jpeg")
            _write_jpeg_atomic(final_path, jpeg)
            persisted_at = time.monotonic()
            digest = hashlib.sha256(jpeg).hexdigest()
            capture_latency_ms = _ms_between(
                capture_result.capture_started_monotonic,
                capture_result.capture_finished_monotonic,
            )
            frame_latency_comparable = False
            total_latency_ms: float | None = None
            with self._lock:
                frame_latency_comparable = self._photo_frame_latency_comparable_locked(
                    job.capture_photo_id
                )
            if frame_latency_comparable and job.frame_received_at_monotonic is not None:
                total_latency_ms = _ms_between(
                    job.frame_received_at_monotonic, persisted_at
                )
            association_state = PHOTO_ASSOCIATION_COMPLETE
            late_error: str | None = None
            if (
                frame_latency_comparable
                and total_latency_ms is not None
                and self._photo_late_threshold_ms > 0
                and total_latency_ms > self._photo_late_threshold_ms
            ):
                association_state = PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT
                late_error = (
                    f"late_association_ms={total_latency_ms:.2f};"
                    f"threshold_ms={self._photo_late_threshold_ms:.2f}"
                )
            timing_patch: dict[str, Any] = {
                "capture_started_at_monotonic": capture_result.capture_started_monotonic,
                "capture_finished_at_monotonic": capture_result.capture_finished_monotonic,
                "persisted_at_monotonic": persisted_at,
                "capture_latency_ms": capture_latency_ms,
                "timestamp_source": capture_result.timestamp_source,
                "timestamp_precision": capture_result.timestamp_precision,
            }
            if total_latency_ms is not None:
                timing_patch["total_latency_ms"] = total_latency_ms
            else:
                timing_patch["total_latency_ms_unavailable"] = True
            with self._lock:
                if total_latency_ms is not None:
                    self._photo_last_total_latency_ms = total_latency_ms
                    self._photo_total_latency_samples.append(total_latency_ms)
                self._camera_state = "enabled"
                self._update_photo_record(
                    job.capture_photo_id,
                    status="COMPLETE",
                    photo_sha256=digest,
                    photo_size_bytes=len(jpeg),
                    error=late_error,
                    association_state=association_state,
                    photo_timing_patch=timing_patch,
                    persist=False,
                )
            try:
                with self._lock:
                    self._persist_session_locked()
            except OSError as exc:
                with self._lock:
                    self._record_capture_persist_failure_locked(
                        job, digest, len(jpeg), final_path, exc
                    )
        except _CAMERA_OPERATION_ERRORS as exc:
            LOGGER.warning(
                "photo capture failed session=%s photo=%s error=%s",
                job.session_id,
                job.capture_photo_id,
                exc,
            )
            _safe_unlink(final_path)
            failed_at = time.monotonic()
            with self._lock:
                association = (
                    PHOTO_ASSOCIATION_CAMERA_UNAVAILABLE
                    if isinstance(exc, CameraError) and exc.code == "camera_not_found"
                    else PHOTO_ASSOCIATION_FAILED
                )
                if association == PHOTO_ASSOCIATION_CAMERA_UNAVAILABLE:
                    self._camera_state = "unavailable"
                fail_timing: dict[str, Any] = {
                    "capture_finished_at_monotonic": failed_at,
                }
                if (
                    self._photo_frame_latency_comparable_locked(job.capture_photo_id)
                    and job.frame_received_at_monotonic is not None
                ):
                    fail_timing["total_latency_ms"] = _ms_between(
                        job.frame_received_at_monotonic, failed_at
                    )
                else:
                    fail_timing["total_latency_ms_unavailable"] = True
                self._update_photo_record(
                    job.capture_photo_id,
                    status="PHOTO_FAILED",
                    photo_sha256=None,
                    photo_size_bytes=None,
                    error=f"{type(exc).__name__}: {exc}",
                    association_state=association,
                    photo_timing_patch=fail_timing,
                )

    def _photo_frame_latency_comparable_locked(self, capture_photo_id: str) -> bool:
        for record in self._photo_records:
            if record.capture_photo_id == capture_photo_id:
                timing = record.photo_timing or {}
                return bool(timing.get("frame_latency_comparable", False))
        return False

    def _record_capture_persist_failure_locked(
        self,
        job: _PhotoCaptureJob,
        digest: str,
        size_bytes: int,
        final_path: Path,
        exc: OSError,
    ) -> None:
        message = (
            f"metadata_persist_failed: {type(exc).__name__}: {exc};"
            f"path={final_path};sha256={digest}"
        )
        self._update_photo_record(
            job.capture_photo_id,
            status="PHOTO_FAILED",
            photo_sha256=digest,
            photo_size_bytes=size_bytes,
            error=message,
            association_state=PHOTO_ASSOCIATION_PERSIST_FAILED,
            persist=False,
        )
        try:
            self._persist_session_locked()
        except OSError as persist_exc:
            LOGGER.exception(
                "photo metadata persist failure could not be saved session=%s photo=%s",
                job.session_id,
                job.capture_photo_id,
            )
            durable_record: PhotoCaptureRecord | None = None
            for record in self._photo_records:
                if record.capture_photo_id == job.capture_photo_id:
                    durable_record = record
                    break
            if durable_record is not None and self._session_store is not None:
                try:
                    self._session_store.save_photo_record_override(
                        job.session_id, durable_record
                    )
                except OSError:
                    LOGGER.exception(
                        "photo metadata override could not be saved session=%s photo=%s",
                        job.session_id,
                        job.capture_photo_id,
                    )
                    self._photo_worker_degradation = (
                        f"metadata_persist_failed_unrecoverable:"
                        f"{type(persist_exc).__name__}"
                    )
                else:
                    self._photo_worker_degradation = "metadata_persist_failed_with_override"

    def _mark_photo_job_interrupted(
        self, job: _PhotoCaptureJob, exc: BaseException
    ) -> None:
        with self._lock:
            for record in self._photo_records:
                if record.capture_photo_id != job.capture_photo_id:
                    continue
                if record.photo_sha256:
                    return
                if record.association_state in {
                    PHOTO_ASSOCIATION_PERSIST_FAILED,
                    PHOTO_ASSOCIATION_COMPLETE,
                    PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT,
                }:
                    return
                break
            self._photo_worker_degradation = f"worker_error:{type(exc).__name__}"
            self._update_photo_record(
                job.capture_photo_id,
                status="PHOTO_FAILED",
                photo_sha256=None,
                photo_size_bytes=None,
                error=f"{type(exc).__name__}: {exc}",
                association_state=PHOTO_ASSOCIATION_INTERRUPTED,
                photo_timing_patch={"worker_failed_at_monotonic": time.monotonic()},
            )

    def _raise_if_pipeline_fatal(self) -> None:
        if self._pipeline_fatal_error:
            raise CaptureError(f"capture_pipeline_fatal: {self._pipeline_fatal_error}")

    def _wait_for_photo_pipeline_idle(self, timeout: float | None = None) -> None:
        if self._photo_queue is None:
            self._raise_if_pipeline_fatal()
            return
        deadline = None
        if timeout is not None:
            deadline = time.monotonic() + timeout
        with self._pipeline_cond:
            while True:
                self._raise_if_pipeline_fatal()
                if self._pipeline_inflight <= 0 and self._photo_queue.empty():
                    return
                if deadline is None:
                    self._pipeline_cond.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CaptureError("capture_photo_pipeline_timeout")
                self._pipeline_cond.wait(timeout=remaining)

    def _patch_photo_timing(
        self, capture_photo_id: str, patch: dict[str, Any]
    ) -> None:
        updated: list[PhotoCaptureRecord] = []
        for record in self._photo_records:
            if record.capture_photo_id != capture_photo_id:
                updated.append(record)
                continue
            timing = dict(record.photo_timing or {})
            timing.update(patch)
            updated.append(
                PhotoCaptureRecord(
                    capture_photo_id=record.capture_photo_id,
                    sequence_number=record.sequence_number,
                    scanner_sequence=record.scanner_sequence,
                    export_line=record.export_line,
                    status=record.status,
                    captured_at=record.captured_at,
                    file_name=record.file_name,
                    photo_sha256=record.photo_sha256,
                    photo_size_bytes=record.photo_size_bytes,
                    error=record.error,
                    scan_semantics=record.scan_semantics,
                    event_id=record.event_id,
                    association_state=record.association_state,
                    photo_timing=timing,
                )
            )
        self._photo_records = updated

    def _update_photo_record(
        self,
        capture_photo_id: str,
        *,
        status: str,
        photo_sha256: str | None,
        photo_size_bytes: int | None,
        error: str | None,
        association_state: str | None = None,
        photo_timing_patch: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> None:
        updated: list[PhotoCaptureRecord] = []
        for record in self._photo_records:
            if record.capture_photo_id != capture_photo_id:
                updated.append(record)
                continue
            timing = dict(record.photo_timing or {})
            if photo_timing_patch:
                timing.update(photo_timing_patch)
            association = association_state or record.association_state
            if status == "COMPLETE" and association == PHOTO_ASSOCIATION_CAPTURING:
                association = PHOTO_ASSOCIATION_COMPLETE
            updated.append(
                PhotoCaptureRecord(
                    capture_photo_id=record.capture_photo_id,
                    sequence_number=record.sequence_number,
                    scanner_sequence=record.scanner_sequence,
                    export_line=record.export_line,
                    status=status,  # type: ignore[arg-type]
                    captured_at=record.captured_at,
                    file_name=record.file_name,
                    photo_sha256=photo_sha256,
                    photo_size_bytes=photo_size_bytes,
                    error=error,
                    scan_semantics=record.scan_semantics,
                    event_id=record.event_id,
                    association_state=association,
                    photo_timing=timing or None,
                )
            )
        self._photo_records = updated
        if persist:
            self._persist_session_locked()

    def _photo_pipeline_metrics_locked(self) -> dict[str, object]:
        completed = sum(1 for p in self._photo_records if p.status == "COMPLETE")
        failed = sum(1 for p in self._photo_records if p.status == "PHOTO_FAILED")
        pending = sum(1 for p in self._photo_records if p.status == "CAPTURING")
        late = sum(
            1
            for p in self._photo_records
            if p.association_state == PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT
        )
        queue_depth = self._photo_queue.qsize() if self._photo_queue is not None else 0
        samples = list(self._photo_total_latency_samples)
        return {
            "physical_events": self._physical_count,
            "photos_completed": completed,
            "photos_failed": failed,
            "photos_pending": pending,
            "photos_late_association": late,
            "pipeline_inflight": self._pipeline_inflight,
            "queue_depth": queue_depth,
            "queue_max_pending": self._photo_queue_max_pending,
            "queue_saturation_count": self._photo_queue_saturation_count,
            "camera_state": self._camera_state,
            "last_total_latency_ms": self._photo_last_total_latency_ms,
            "latency_ms": {
                "sample_count": len(samples),
                "p50": _percentile(samples, 50),
                "p95": _percentile(samples, 95),
                "p99": _percentile(samples, 99),
            },
            "degradation": self._photo_worker_degradation,
            "late_association_threshold_ms": self._photo_late_threshold_ms,
        }

    def _session_photos_dir(self, session_id: str) -> Path:
        return self._photos_root / session_id

    def _persist_session_locked(self) -> None:
        if self._session_store is None or self._capture_session_id is None:
            return
        if self._state not in {"ACTIVE", "EXPORT_FAILED", "FINISHED"}:
            return
        assert self._aisle_code is not None
        state = CaptureSessionState(
            capture_session_id=self._capture_session_id,
            aisle_code=self._aisle_code,
            state=self._state,
            selection=self._selection or {},
            started_at=self._started_at,
            inventory_id=self._inventory_id,
            aisle_id=self._aisle_id,
            finished_at=self._finished_at,
            next_sequence_number=self._next_sequence_number,
            export_records=[(r.sequence, r.line) for r in self._records],
            photos=list(self._photo_records),
            physical_count=self._physical_count,
            f2_accepted_count=self._f2_accepted_count,
            rejected_count=self._rejected_count,
            not_exportable_count=self._not_exportable_count,
            accepted_count=self._accepted_count,
            filename=self._filename,
            archived_filename=self._archived_filename,
        )
        self._session_store.save(state)

    def _restore_recoverable_session_if_present(self) -> None:
        if self._session_store is None:
            return
        with self._lock:
            if self._state != "IDLE":
                return
        stored = self._session_store.load_recoverable()
        if stored is None:
            return
        with self._lock:
            if self._state != "IDLE":
                return
            self._apply_session_state(stored)
            self._accepting_records = False

    def _restore_active_session_if_present(self) -> None:
        if self._session_store is None:
            return
        stored = self._session_store.load_active()
        if stored is None:
            return
        with self._lock:
            self._apply_session_state(stored)
            photos_dir = self._session_photos_dir(stored.capture_session_id)
            recovered: list[PhotoCaptureRecord] = []
            for photo in self._photo_records:
                if photo.status == "CAPTURING":
                    _cleanup_tmp_artifacts(photos_dir, photo.file_name)
                    if photo.file_name:
                        _safe_unlink(photos_dir / photo.file_name)
                    recovered.append(
                        PhotoCaptureRecord(
                            capture_photo_id=photo.capture_photo_id,
                            sequence_number=photo.sequence_number,
                            scanner_sequence=photo.scanner_sequence,
                            export_line=photo.export_line,
                            status="PHOTO_FAILED",
                            captured_at=photo.captured_at,
                            file_name=photo.file_name,
                            photo_sha256=None,
                            photo_size_bytes=None,
                            error="crash_recovery_incomplete_capture",
                            scan_semantics=photo.scan_semantics,
                            event_id=photo.event_id,
                            association_state=PHOTO_ASSOCIATION_INTERRUPTED,
                            photo_timing=photo.photo_timing,
                        )
                    )
                    continue
                if photo.status == "COMPLETE" and photo.file_name:
                    final_path = photos_dir / photo.file_name
                    if not final_path.is_file():
                        recovered.append(
                            PhotoCaptureRecord(
                                capture_photo_id=photo.capture_photo_id,
                                sequence_number=photo.sequence_number,
                                scanner_sequence=photo.scanner_sequence,
                                export_line=photo.export_line,
                                status="PHOTO_FAILED",
                                captured_at=photo.captured_at,
                                file_name=photo.file_name,
                                photo_sha256=None,
                                photo_size_bytes=None,
                                error="missing_photo_file_after_restart",
                                scan_semantics=photo.scan_semantics,
                                event_id=photo.event_id,
                                association_state=PHOTO_ASSOCIATION_FAILED,
                                photo_timing=photo.photo_timing,
                            )
                        )
                        continue
                recovered.append(photo)
            self._photo_records = recovered
            self._accepting_records = True
            self._resume_raw_session_locked(stored)
            self._persist_session_locked()
        LOGGER.info(
            "restored active capture session=%s aisle=%s photos=%s",
            stored.capture_session_id,
            stored.aisle_code,
            len(self._photo_records),
        )

    def _require_raw_ingest_or_skip_locked(self) -> bool:
        if self._raw_event_store is None or self._capture_session_id is None:
            return False
        if self._state != "ACTIVE":
            raise CaptureError(
                f"{RAW_CAPTURE_NOT_ACTIVE_PREFIX} capture_state={self._state}"
            )
        if not self._accepting_records:
            detail = self._error or "accepting_records_disabled"
            raise CaptureError(f"{RAW_PERSISTENCE_ERROR_PREFIX} {detail}")
        return True

    def _fail_raw_persistence_locked(self, detail: str) -> None:
        self._accepting_records = False
        self._error = f"{RAW_PERSISTENCE_ERROR_PREFIX} {detail}"
        raise CaptureError(self._error)

    def _enrich_raw_locked(
        self,
        reading: Reading,
        capture_photo_id: str | None,
    ) -> None:
        if not reading.event_id or self._raw_event_store is None:
            return
        decision = reading.decision
        recognition_error = None
        if isinstance(decision, dict):
            recognition = decision.get("recognition")
            if isinstance(recognition, dict) and recognition.get("error"):
                recognition_error = str(recognition.get("error"))
        try:
            self._raw_event_store.append_enrichment(
                reading.event_id,
                scanner_sequence=reading.sequence,
                decision=decision if isinstance(decision, dict) else None,
                capture_photo_id=capture_photo_id,
                recognition_error=recognition_error,
            )
        except RawCapturePersistenceError as exc:
            self._fail_raw_persistence_locked(str(exc))

    def _end_raw_session_locked(self) -> None:
        if self._raw_event_store is None or self._capture_session_id is None:
            return
        self._raw_event_store.end_session(self._capture_session_id)

    def _begin_raw_session_locked(self, selection: dict[str, object]) -> None:
        if self._raw_event_store is None or self._capture_session_id is None:
            return
        assert self._aisle_code is not None
        self._raw_event_store.begin_session(
            capture_session_id=self._capture_session_id,
            aisle_code=self._aisle_code,
            started_at=self._started_at,
            inventory_id=self._inventory_id,
            aisle_id=self._aisle_id,
            client_id=(
                str(selection.get("client_id"))
                if selection.get("client_id")
                else None
            ),
            supplier_id=(
                str(selection.get("supplier_id"))
                if selection.get("supplier_id")
                else None
            ),
        )

    def _resume_raw_session_locked(self, stored: CaptureSessionState) -> None:
        if self._raw_event_store is None:
            return
        try:
            self._raw_event_store.resume_session(stored.capture_session_id)
        except RawCapturePersistenceError:
            self._raw_event_store.begin_session(
                capture_session_id=stored.capture_session_id,
                aisle_code=stored.aisle_code,
                started_at=stored.started_at,
                inventory_id=stored.inventory_id,
                aisle_id=stored.aisle_id,
                client_id=(
                    str((stored.selection or {}).get("client_id"))
                    if (stored.selection or {}).get("client_id")
                    else None
                ),
                supplier_id=(
                    str((stored.selection or {}).get("supplier_id"))
                    if (stored.selection or {}).get("supplier_id")
                    else None
                ),
            )

    def _apply_session_state(self, stored: CaptureSessionState) -> None:
        self._state = stored.state
        self._aisle_code = stored.aisle_code
        self._inventory_id = stored.inventory_id
        self._aisle_id = stored.aisle_id
        self._selection = stored.selection
        self._capture_session_id = stored.capture_session_id
        self._next_sequence_number = stored.next_sequence_number
        self._started_at = stored.started_at
        self._finished_at = stored.finished_at
        self._physical_count = stored.physical_count
        self._f2_accepted_count = stored.f2_accepted_count
        self._rejected_count = stored.rejected_count
        self._not_exportable_count = stored.not_exportable_count
        self._accepted_count = stored.accepted_count
        self._filename = stored.filename
        self._archived_filename = stored.archived_filename
        self._records = [
            ExportRecord(seq, line) for seq, line in stored.export_records
        ]
        self._photo_records = list(stored.photos)


def _capture_jpeg_timed(camera: Camera) -> CaptureJpegResult:
    timed = getattr(camera, "capture_jpeg_timed", None)
    if callable(timed):
        return timed()
    started = time.monotonic()
    jpeg = camera.capture_jpeg()
    finished = time.monotonic()
    return CaptureJpegResult(
        jpeg=jpeg,
        capture_started_monotonic=started,
        capture_finished_monotonic=finished,
        timestamp_source="process_interval",
        timestamp_precision="measured",
    )


def _photo_record_snapshot_dict(record: PhotoCaptureRecord) -> dict[str, object]:
    payload: dict[str, object] = {
        "capture_photo_id": record.capture_photo_id,
        "sequence_number": record.sequence_number,
        "scanner_sequence": record.scanner_sequence,
        "status": record.status,
        "captured_at": record.captured_at,
        "file_name": record.file_name,
        "photo_sha256": record.photo_sha256,
        "photo_size_bytes": record.photo_size_bytes,
        "error": record.error,
        "event_id": record.event_id,
        "association_state": record.association_state,
    }
    if record.photo_timing is not None:
        payload["photo_timing"] = record.photo_timing
    return payload


def _snapshot_from_state(stored: CaptureSessionState) -> dict[str, object]:
    photos = [_photo_record_snapshot_dict(record) for record in stored.photos]
    selection = stored.selection or {}
    return {
        "state": stored.state,
        "aisle_code": stored.aisle_code,
        "capture_session_id": stored.capture_session_id,
        "client_id": selection.get("client_id"),
        "supplier_id": selection.get("supplier_id"),
        "selection_mode": selection.get("selection_mode"),
        "accepted_count": stored.accepted_count,
        "physical_count": stored.physical_count,
        "f2_accepted_count": stored.f2_accepted_count,
        "rejected_count": stored.rejected_count,
        "not_exportable_count": stored.not_exportable_count,
        "started_at": stored.started_at,
        "finished_at": stored.finished_at,
        "filename": stored.filename,
        "archived_filename": stored.archived_filename,
        "error": None,
        "listener_error": None,
        "photos": photos,
        "next_sequence_number": stored.next_sequence_number,
    }


def _write_jpeg_atomic(final_path: Path, jpeg: bytes) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=f".{final_path.name}.", dir=final_path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(jpeg)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, final_path)
        try:
            directory_fd = os.open(final_path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    finally:
        _safe_unlink(temp_path)


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _cleanup_tmp_artifacts(photos_dir: Path, file_name: str | None) -> None:
    if not file_name:
        return
    for path in photos_dir.glob(f".{file_name}.*"):
        _safe_unlink(path)


def _photo_file_name(capture_photo_id: str, sequence_number: int) -> str:
    safe_id = capture_photo_id.replace("-", "").replace(" ", "_")
    safe_id = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in safe_id)
    return f"{sequence_number:04d}_{safe_id}.jpg"


def _validate_aisle_code(value: object) -> str:
    if not isinstance(value, str):
        raise CaptureError("aisle_code_required")
    code = value.strip()
    if not code:
        raise CaptureError("aisle_code_required")
    if ".." in code or "/" in code or "\\" in code or code in {".", ".."}:
        raise CaptureError("aisle_code_invalid")
    if any(unicodedata.category(char).startswith("C") for char in code):
        raise CaptureError("aisle_code_invalid")
    return code


def _export_line(raw: str, decision: dict[str, object]) -> str | None:
    classification = decision.get("classification")
    recognition = decision.get("recognition")
    if (
        decision.get("accepted") is True
        and classification == "RAW"
        and isinstance(recognition, dict)
        and recognition.get("selection_mode") == "ALL"
    ):
        return raw
    results = recognition.get("results") if isinstance(recognition, dict) else None
    if not isinstance(results, dict):
        return None
    if classification == "ITEM":
        item = results.get("ITEM")
        if not isinstance(item, dict) or item.get("status") != "VALID":
            return None
        return raw
    if classification == "POSITION":
        position = results.get("POSITION")
        if not isinstance(position, dict) or position.get("status") != "VALID":
            return None
        if position.get("source") == "SUPPLIER":
            return raw
        label_id = position.get("position_id")
        pallet = position.get("pallet")
        side = position.get("side")
        if not all(isinstance(value, str) and value.strip() for value in (label_id, pallet, side)):
            return None
        return f"POSITION|{label_id.strip()}|{pallet.strip()}|{side.strip().upper()}"
    return None


def _write_atomic_preserving_existing(
    directory: Path,
    filename: str,
    content: str,
) -> str | None:
    directory.mkdir(parents=True, exist_ok=True)
    final_path = directory / filename
    fd, temp_name = tempfile.mkstemp(prefix=f".{filename}.", dir=directory)
    temp_path = Path(temp_name)
    archived_filename: str | None = None
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

        if final_path.exists():
            archive_directory = directory / ".archive"
            archive_directory.mkdir(parents=True, exist_ok=True)
            stem = Path(filename).stem
            suffix = Path(filename).suffix
            sequence = 1
            while True:
                archive_name = f"{stem}.{sequence}{suffix}"
                archive_path = archive_directory / archive_name
                try:
                    os.link(final_path, archive_path)
                    archived_filename = str(Path(".archive") / archive_name)
                    break
                except FileExistsError:
                    sequence += 1

        os.replace(temp_path, final_path)
        try:
            directory_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    finally:
        _safe_unlink(temp_path)
    return archived_filename
