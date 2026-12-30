"""View models and queries for the scanner operator panel (DIN-741–746)."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from capture_session_store import (
    PHOTO_ASSOCIATION_COMPLETE,
    PHOTO_ASSOCIATION_FAILED,
    PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT,
    PHOTO_ASSOCIATION_PENDING,
    CaptureSessionState,
    CaptureSessionStore,
    PhotoCaptureRecord,
)
from package_upload_store import PackageUploadStore
from panel_security import PanelSecurityError, validate_capture_session_id
from raw_capture_store import MergedRawEvent, RawCaptureEventStore
from scan_semantics import ScanSemantics, position_from_snapshot

_CLASS_RECOGNIZED = "Reconocida"
_CLASS_REJECTED = "Rechazada"
_CLASS_PENDING = "Pendiente"
_PHOTO_COMPLETE = "Completa"
_PHOTO_PENDING = "Pendiente"
_PHOTO_FAILED = "Fallida"
_PHOTO_DOUBTFUL = "Asociación dudosa"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _payload_display(event: MergedRawEvent) -> dict[str, object]:
    payload = event.payload_bytes
    try:
        text = payload.decode("utf-8")
        utf8_valid = True
    except UnicodeDecodeError:
        text = None
        utf8_valid = False
    return {
        "payload_text": text,
        "payload_bytes_b64": base64.b64encode(payload).decode("ascii"),
        "payload_utf8_valid": utf8_valid,
        "payload_byte_length": len(payload),
    }


def _classification_from_enrichment(enrichment: dict[str, Any] | None) -> tuple[str, str]:
    if not enrichment:
        return _CLASS_PENDING, ""
    if enrichment.get("recognition_error"):
        return _CLASS_REJECTED, str(enrichment["recognition_error"])
    accepted = enrichment.get("accepted")
    classification = str(enrichment.get("classification") or "").upper()
    if accepted is True and classification in {"ITEM", "POSITION", "RAW"}:
        return _CLASS_RECOGNIZED, ""
    if accepted is False:
        reason = ""
        recognition = enrichment.get("recognition")
        if isinstance(recognition, dict):
            reason = str(recognition.get("reason") or recognition.get("status") or "")
        return _CLASS_REJECTED, reason or "rechazada por reconocimiento"
    return _CLASS_PENDING, "sin enriquecimiento"


def _photo_ui_state(photo: PhotoCaptureRecord | None) -> str:
    if photo is None:
        return _PHOTO_PENDING
    if photo.association_state == PHOTO_ASSOCIATION_LATE_POTENTIALLY_INCORRECT:
        return _PHOTO_DOUBTFUL
    if photo.status == "PHOTO_FAILED" or photo.association_state in {
        PHOTO_ASSOCIATION_FAILED,
        "FAILED",
    }:
        return _PHOTO_FAILED
    if photo.status == "COMPLETE" and photo.association_state in {
        PHOTO_ASSOCIATION_COMPLETE,
        "COMPLETE",
    }:
        return _PHOTO_COMPLETE
    if photo.association_state == PHOTO_ASSOCIATION_PENDING:
        return _PHOTO_PENDING
    if photo.status == "COMPLETE":
        return _PHOTO_COMPLETE
    return _PHOTO_PENDING


def _scanner_operational_summary(session: dict[str, object]) -> dict[str, object]:
    state = str(session.get("scanner_state") or "unknown")
    halted = bool(session.get("acquisition_halted"))
    scanning = bool(session.get("scanning"))
    ok = (
        not halted
        and state == "connected"
        and scanning
        and not session.get("error")
        and not session.get("listener_error")
    )
    label = "Escáner OK"
    severity = "green"
    if state == "not_configured":
        label = "Sin dispositivo configurado"
        severity = "amber"
    elif halted:
        label = "Adquisición detenida"
        severity = "red"
    elif state == "error":
        label = "Error de adquisición"
        severity = "red"
    elif state == "waiting_for_scanner":
        label = "Esperando escáner"
        severity = "amber"
    elif state == "stopped":
        label = "Servicio detenido"
        severity = "amber"
    elif state == "connected" and not scanning:
        label = "Conectado (captura inactiva)"
        severity = "blue"
    return {"state": state, "label": label, "severity": severity, "ok": ok}


def _position_label(event: MergedRawEvent, enrichment: dict[str, Any] | None) -> str:
    if enrichment and isinstance(enrichment.get("recognition"), dict):
        snap = enrichment["recognition"]
        if isinstance(snap, dict):
            item = snap.get("results") if "results" in snap else snap
            if isinstance(item, dict) and "POSITION" in item:
                pos = item["POSITION"]
                if isinstance(pos, dict):
                    return str(pos.get("position_code") or pos.get("label_id") or "—")
    payload_text = _payload_display(event).get("payload_text")
    if isinstance(payload_text, str):
        semantics = ScanSemantics(
            classification="RAW",
            selection_mode="ALL",
            raw_payload=payload_text,
            export_line=payload_text,
            client_id=None,
            supplier_id=None,
            item_source=None,
            position_source=None,
            recognition_snapshot_json=None,
        )
        supplier = position_from_snapshot(None, raw_payload=payload_text)
        if supplier:
            return str(supplier.get("position_code") or "—")
    return "—"


def _product_fields(
    event: MergedRawEvent,
    enrichment: dict[str, Any] | None,
) -> dict[str, object]:
    out: dict[str, object] = {
        "product_internal_code": None,
        "product_label_id": None,
        "quantity": None,
        "quantity_status": None,
        "supplier_id": None,
    }
    if not enrichment or not isinstance(enrichment.get("recognition"), dict):
        return out
    recognition = enrichment["recognition"]
    results = recognition.get("results") if isinstance(recognition, dict) else None
    if isinstance(results, dict) and isinstance(results.get("ITEM"), dict):
        item = results["ITEM"]
        out["product_internal_code"] = item.get("internal_code")
        out["product_label_id"] = item.get("label_id")
        out["quantity"] = item.get("quantity")
        out["quantity_status"] = item.get("quantity_status")
    return out


@dataclass(frozen=True)
class PanelDeps:
    capture_snapshot: Callable[[], dict[str, object]]
    session_snapshot: Callable[[], dict[str, object]]
    inventory_context: Callable[[], dict[str, object]]
    config_status: Callable[[], dict[str, object]]
    session_store: CaptureSessionStore | None
    raw_event_store: RawCaptureEventStore | None
    photos_root: Path | None
    package_upload_store: PackageUploadStore | None
    storage_root: Path


class ScannerPanelService:
    def __init__(self, deps: PanelDeps) -> None:
        self._deps = deps

    def _photos_by_event(self, photos: list[PhotoCaptureRecord]) -> dict[str, PhotoCaptureRecord]:
        index: dict[str, PhotoCaptureRecord] = {}
        for photo in photos:
            if photo.event_id:
                index[photo.event_id] = photo
        return index

    def _session_photos(
        self,
        capture_session_id: str,
        *,
        active_snapshot: dict[str, object] | None = None,
    ) -> list[PhotoCaptureRecord]:
        if self._deps.session_store is not None:
            stored = self._deps.session_store.load_session(capture_session_id)
            if stored is not None:
                return list(stored.photos)
        if active_snapshot and active_snapshot.get("capture_session_id") == capture_session_id:
            raw_photos = active_snapshot.get("photos")
            if isinstance(raw_photos, list):
                return [
                    PhotoCaptureRecord.from_dict(item)
                    for item in raw_photos
                    if isinstance(item, dict)
                ]
        return []

    def _resolve_session_id(self, requested: str | None) -> str | None:
        snap = self._deps.capture_snapshot()
        if requested:
            return validate_capture_session_id(requested)
        session_id = snap.get("capture_session_id")
        if isinstance(session_id, str) and session_id.strip():
            return session_id.strip()
        if self._deps.session_store is not None:
            active = self._deps.session_store.load_active()
            if active is not None:
                return active.capture_session_id
        return None

    def home_payload(self) -> dict[str, object]:
        capture = self._deps.capture_snapshot()
        session = self._deps.session_snapshot()
        inv_ctx = self._deps.inventory_context()
        alerts: list[dict[str, object]] = []
        if capture.get("raw_persistence_fatal"):
            alerts.append(
                {
                    "level": "critical",
                    "code": "raw_acquisition_stopped",
                    "message": str(capture.get("error") or "Adquisición RAW detenida"),
                }
            )
        if capture.get("listener_error"):
            alerts.append(
                {
                    "level": "critical",
                    "code": "scanner_listener_error",
                    "message": str(capture["listener_error"]),
                }
            )
        if session.get("acquisition_halted"):
            alerts.append(
                {
                    "level": "critical",
                    "code": "acquisition_halted",
                    "message": str(
                        session.get("listener_error")
                        or session.get("error")
                        or "Adquisición detenida"
                    ),
                }
            )
        if session.get("error") and session.get("scanner_state") == "waiting_for_scanner":
            alerts.append(
                {
                    "level": "warning",
                    "code": "scanner_reconnecting",
                    "message": str(session.get("error")),
                }
            )
        pipeline = capture.get("photo_pipeline")
        if isinstance(pipeline, dict):
            saturation = pipeline.get("queue_saturation_count")
            if isinstance(saturation, int) and saturation > 0:
                depth = pipeline.get("queue_depth")
                alerts.append(
                    {
                        "level": "warning",
                        "code": "photo_queue_saturated",
                        "message": (
                            f"Cola fotográfica saturada ({saturation} eventos"
                            + (f", profundidad {depth}" if depth is not None else "")
                            + ")"
                        ),
                    }
                )
        session_id = capture.get("capture_session_id")
        raw_physical = 0
        transport_count = 0
        memory_physical = int(capture.get("physical_count") or 0)
        if (
            self._deps.raw_event_store is not None
            and isinstance(session_id, str)
            and session_id
        ):
            store = self._deps.raw_event_store
            counters = store.counters_snapshot(session_id)
            raw_physical = int(counters.get("physical_count") or 0)
            transport_count = int(counters.get("transport_count") or 0)
            if counters.get("incomplete_tail"):
                alerts.append(
                    {
                        "level": "warning",
                        "code": "raw_incomplete_tail",
                        "message": "Última línea del JSONL incompleta (posible interrupción)",
                    }
                )
            parse_errors = int(counters.get("parse_error_count") or 0)
            if parse_errors > 0:
                alerts.append(
                    {
                        "level": "warning",
                        "code": "raw_parse_errors",
                        "message": f"Errores de parseo en JSONL: {parse_errors}",
                    }
                )
            if memory_physical != raw_physical:
                alerts.append(
                    {
                        "level": "critical",
                        "code": "raw_counter_drift",
                        "message": (
                            f"Inconsistencia: memoria={memory_physical} "
                            f"durable físico={raw_physical}"
                        ),
                    }
                )
        photos = self._session_photos(
            str(session_id) if session_id else "",
            active_snapshot=capture,
        )
        photo_by_event = self._photos_by_event(photos)
        recognized = int(capture.get("f2_accepted_count") or 0)
        rejected = int(capture.get("rejected_count") or 0)
        pending = max(0, raw_physical - recognized - rejected)
        photo_complete = photo_pending = photo_failed = 0
        for photo in photos:
            state = _photo_ui_state(photo)
            if state == _PHOTO_COMPLETE:
                photo_complete += 1
            elif state == _PHOTO_FAILED:
                photo_failed += 1
            else:
                photo_pending += 1
        recent_events: list[dict[str, object]] = []
        if self._deps.raw_event_store and session_id:
            for event in reversed(
                self._deps.raw_event_store.recent_merged_physical(str(session_id), limit=5)
            ):
                label, _r = _classification_from_enrichment(event.enrichment)
                display = _payload_display(event)
                code = display.get("payload_text") or event.event_id[:8]
                recent_events.append(
                    {
                        "event_id": event.event_id,
                        "sequence": event.sequence,
                        "code": code,
                        "received_at": event.received_at_utc,
                        "classification": label,
                    }
                )
        latest_photo: dict[str, object] | None = None
        latest_success: PhotoCaptureRecord | None = None
        photos_root = self._deps.photos_root
        for photo in sorted(photos, key=lambda p: p.sequence_number, reverse=True):
            if photo.status != "COMPLETE" or not photo.file_name:
                continue
            if (
                photos_root is not None
                and session_id
                and not (photos_root / str(session_id) / photo.file_name).is_file()
            ):
                continue
            latest_success = photo
            break
        most_recent_scan = recent_events[0] if recent_events else None
        if latest_success:
            timing = latest_success.photo_timing or {}
            latency = timing.get("total_latency_ms") or timing.get("capture_latency_ms")
            semantics = ScanSemantics.from_dict(latest_success.scan_semantics)
            code = semantics.raw_payload if semantics else latest_success.export_line
            photo_state = _photo_ui_state(latest_success)
            latest_photo = {
                "capture_photo_id": latest_success.capture_photo_id,
                "event_id": latest_success.event_id,
                "code": code,
                "captured_at": latest_success.captured_at,
                "latency_ms": latency,
                "association_state": latest_success.association_state,
                "photo_state": photo_state,
                "image_url": (
                    f"/api/media/photos/{session_id}/{latest_success.file_name}"
                    if session_id and latest_success.file_name
                    else None
                ),
            }
        photo_warning: str | None = None
        if most_recent_scan and latest_success:
            if most_recent_scan.get("event_id") != latest_success.event_id:
                st = _photo_ui_state(
                    photo_by_event.get(str(most_recent_scan.get("event_id") or ""))
                )
                if st != _PHOTO_COMPLETE:
                    photo_warning = (
                        f"Último evento #{most_recent_scan.get('sequence')} · "
                        f"foto {st.lower()}. Se conserva la última fotografía exitosa."
                    )
        client_name = inv_ctx.get("client_id") or capture.get("client_id")
        inventory_name = inv_ctx.get("inventory_id") or capture.get("inventory_id")
        scanner_summary = _scanner_operational_summary(session)
        pipeline = capture.get("photo_pipeline") if isinstance(capture.get("photo_pipeline"), dict) else {}
        config_status = self._deps.config_status()
        return {
            "server_time": _utc_now_iso(),
            "connectivity": {
                "local_server": True,
                "backend_configured": bool(
                    config_status.get("backend_configured")
                ),
                "backend_reachable": config_status.get("backend_reachable"),
                "backend_checked_at": config_status.get("backend_checked_at"),
                "catalog_backend_api_checked_at": config_status.get(
                    "catalog_backend_api_checked_at"
                ),
                "catalog_sync_configured": config_status.get("catalog_sync_configured"),
                "catalog_last_success_at": config_status.get("catalog_last_success_at"),
                "catalog_last_attempt_at": config_status.get("catalog_last_attempt_at"),
                "catalog_last_error_code": config_status.get("catalog_last_error_code"),
                "catalog_last_error_message": config_status.get("catalog_last_error_message"),
                "catalog_provisional_pending_count": config_status.get(
                    "catalog_provisional_pending_count"
                ),
                "catalog_backend_api_reachable": config_status.get(
                    "catalog_backend_api_reachable"
                ),
                "catalog_sync_in_flight": config_status.get("catalog_sync_in_flight"),
                "catalog_sync_in_backoff": config_status.get("catalog_sync_in_backoff"),
                "catalog_last_outcome": config_status.get("catalog_last_outcome"),
                "catalog_last_client_results": config_status.get(
                    "catalog_last_client_results"
                ),
                "scanner": session.get("scanner_state"),
                "scanner_summary": scanner_summary,
                "scanning": session.get("scanning"),
                "acquisition_halted": session.get("acquisition_halted"),
                "camera_state": pipeline.get("camera_state"),
                "photo_pipeline": pipeline,
            },
            "context": {
                "client": client_name,
                "inventory": inventory_name,
                "aisle": capture.get("aisle_code"),
                "session_state": capture.get("state"),
                "started_at": capture.get("started_at"),
                "finished_at": capture.get("finished_at"),
            },
            "counters": {
                "raw_physical_total": raw_physical,
                "transport_diagnostics": transport_count,
                "recognized": recognized,
                "rejected": rejected,
                "pending_classification": pending,
                "photos_complete": photo_complete,
                "photos_pending": photo_pending,
                "photos_failed": photo_failed,
            },
            "alerts": alerts,
            "recent_events": recent_events,
            "latest_photo": latest_photo,
            "photo_warning": photo_warning,
            "capture_session_id": session_id,
        }

    def raw_events_page(
        self,
        *,
        session_id: str | None,
        offset: int,
        limit: int,
        query: str,
        classification_filter: str,
        photo_filter: str,
    ) -> dict[str, object]:
        sid = self._resolve_session_id(session_id)
        if not sid or self._deps.raw_event_store is None:
            return {"total": 0, "items": [], "capture_session_id": sid}
        limit = max(1, min(limit, 100))
        offset = max(0, offset)
        capture = self._deps.capture_snapshot()
        photos = self._photos_by_event(
            self._session_photos(sid, active_snapshot=capture)
        )
        store = self._deps.raw_event_store
        q = (query or "").strip().lower()
        cf = (classification_filter or "").strip()
        pf = (photo_filter or "").strip()
        counters = store.counters_snapshot(sid)
        total_physical = int(counters.get("physical_count") or 0)
        use_window = not q and not cf and not pf
        if use_window:
            _, window_events = store.merged_physical_page(
                sid, offset=offset, limit=limit
            )
            items = []
            for event in window_events:
                label, reason = _classification_from_enrichment(event.enrichment)
                photo = photos.get(event.event_id)
                photo_state = _photo_ui_state(photo)
                display = _payload_display(event)
                position = _position_label(event, event.enrichment)
                products = _product_fields(event, event.enrichment)
                items.append(
                    {
                        "event_id": event.event_id,
                        "sequence": event.sequence,
                        "received_at": event.received_at_utc,
                        "classification": label,
                        "rejection_reason": reason,
                        "position": position,
                        "photo_state": photo_state,
                        "capture_photo_id": photo.capture_photo_id if photo else None,
                        "latency_ms": (
                            (photo.photo_timing or {}).get("total_latency_ms")
                            if photo and photo.photo_timing
                            else None
                        ),
                        **display,
                        **products,
                    }
                )
            return {
                "capture_session_id": sid,
                "total": total_physical,
                "total_physical": total_physical,
                "total_transport": int(counters.get("transport_count") or 0),
                "total_raw": total_physical,
                "offset": offset,
                "limit": limit,
                "items": items,
            }
        physical_merged = [
            event for event in store.merged_events(sid) if event.transport_kind == "LINE"
        ]
        physical_merged.reverse()
        filtered: list[dict[str, object]] = []
        for event in physical_merged:
            label, reason = _classification_from_enrichment(event.enrichment)
            photo = photos.get(event.event_id)
            photo_state = _photo_ui_state(photo)
            if cf and label != cf:
                continue
            if pf and photo_state != pf:
                continue
            display = _payload_display(event)
            code = str(display.get("payload_text") or "")
            position = _position_label(event, event.enrichment)
            if q and not any(
                q in str(part).lower()
                for part in (event.event_id, code, position, event.sequence)
            ):
                continue
            products = _product_fields(event, event.enrichment)
            filtered.append(
                {
                    "event_id": event.event_id,
                    "sequence": event.sequence,
                    "received_at": event.received_at_utc,
                    "classification": label,
                    "rejection_reason": reason,
                    "position": position,
                    "photo_state": photo_state,
                    "capture_photo_id": photo.capture_photo_id if photo else None,
                    "latency_ms": (
                        (photo.photo_timing or {}).get("total_latency_ms")
                        if photo and photo.photo_timing
                        else None
                    ),
                    **display,
                    **products,
                }
            )
        page = filtered[offset : offset + limit]
        return {
            "capture_session_id": sid,
            "total": len(filtered),
            "total_physical": total_physical,
            "total_transport": int(counters.get("transport_count") or 0),
            "total_raw": total_physical,
            "offset": offset,
            "limit": limit,
            "items": page,
        }

    def raw_event_detail(self, event_id: str, *, session_id: str | None) -> dict[str, object]:
        sid = self._resolve_session_id(session_id)
        if not sid or self._deps.raw_event_store is None:
            raise PanelSecurityError("session_unavailable")
        event = self._deps.raw_event_store.lookup_merged_event(sid, event_id)
        if event is None:
            raise PanelSecurityError("event_not_found")
        capture = self._deps.capture_snapshot()
        photos = self._photos_by_event(
            self._session_photos(sid, active_snapshot=capture)
        )
        photo = photos.get(event_id)
        label, reason = _classification_from_enrichment(event.enrichment)
        return {
            "event_id": event.event_id,
            "sequence": event.sequence,
            "scanner_sequence": event.scanner_sequence,
            "received_at": event.received_at_utc,
            "transport_kind": event.transport_kind,
            "transport_detail": event.transport_detail,
            "classification": label,
            "rejection_reason": reason,
            "enrichment": event.enrichment,
            "photo": photo.to_dict() if photo else None,
            **_payload_display(event),
            "position": _position_label(event, event.enrichment),
            **_product_fields(event, event.enrichment),
        }

    def photos_page(
        self,
        *,
        session_id: str | None,
        offset: int,
        limit: int,
        photo_filter: str,
    ) -> dict[str, object]:
        sid = self._resolve_session_id(session_id)
        if not sid:
            return {"total": 0, "items": [], "capture_session_id": sid}
        capture = self._deps.capture_snapshot()
        photos = sorted(
            self._session_photos(sid, active_snapshot=capture),
            key=lambda p: p.sequence_number,
            reverse=True,
        )
        pf = (photo_filter or "").strip()
        items: list[dict[str, object]] = []
        for photo in photos:
            state = _photo_ui_state(photo)
            if pf and state != pf:
                continue
            semantics = ScanSemantics.from_dict(photo.scan_semantics)
            code = semantics.raw_payload if semantics else photo.export_line
            items.append(
                {
                    "capture_photo_id": photo.capture_photo_id,
                    "event_id": photo.event_id,
                    "sequence": photo.sequence_number,
                    "code": code,
                    "captured_at": photo.captured_at,
                    "photo_state": state,
                    "association_state": photo.association_state,
                    "image_url": (
                        f"/api/media/photos/{sid}/{photo.file_name}"
                        if photo.file_name
                        and state in {_PHOTO_COMPLETE, _PHOTO_DOUBTFUL}
                        else None
                    ),
                }
            )
        limit = max(1, min(limit, 60))
        offset = max(0, offset)
        return {
            "capture_session_id": sid,
            "total": len(items),
            "offset": offset,
            "limit": limit,
            "items": items[offset : offset + limit],
        }

    def list_sessions(self) -> dict[str, object]:
        store = self._deps.session_store
        if store is None:
            return {"items": []}
        root = store.root
        items: list[dict[str, object]] = []
        for path in sorted(root.glob("*.json"), reverse=True):
            if path.name in {"_active.json", "recoverable-session.json"}:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            session = CaptureSessionState.from_dict(data)
            upload_state = None
            upload_error = None
            if self._deps.package_upload_store is not None:
                record = self._deps.package_upload_store.load(session.capture_session_id)
                if record is not None:
                    upload_state = record.state
                    upload_error = record.error
            raw_count = session.physical_count
            if self._deps.raw_event_store is not None:
                raw_count = self._deps.raw_event_store.count_physical_events(
                    session.capture_session_id
                )
            size_bytes = 0
            if self._deps.photos_root is not None:
                photo_dir = self._deps.photos_root / session.capture_session_id
                if photo_dir.is_dir():
                    for file in photo_dir.glob("*.jpg"):
                        try:
                            size_bytes += file.stat().st_size
                        except OSError:
                            pass
            items.append(
                {
                    "capture_session_id": session.capture_session_id,
                    "inventory_id": session.inventory_id,
                    "aisle_code": session.aisle_code,
                    "state": session.state,
                    "started_at": session.started_at,
                    "finished_at": session.finished_at,
                    "physical_count": raw_count,
                    "photo_count": len(session.photos),
                    "export_filename": session.filename,
                    "upload_state": upload_state,
                    "upload_error": upload_error,
                    "storage_bytes": size_bytes,
                }
            )
        return {"items": items}