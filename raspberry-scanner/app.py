#!/usr/bin/env python3
"""Local, dependency-free HTTP server for a Raspberry Pi serial scanner."""

from __future__ import annotations

import argparse
import email
import json
import logging
import os
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, unquote, urlparse

from config.inventory_context_sync import (
    InventoryContextBackendClient,
    InventoryContextSyncError,
    InventoryListFetchResult,
    validate_inventory_list_fetch,
)
from config.repository import SnapshotRepository
from config.service import ConfigService
from config.sync import BackendSnapshotClient
from camera import CameraConfigurationError, build_camera_from_environment
from capture import CaptureError, CaptureService
from capture_session_store import CaptureSessionStore
from inventory_backend_client import InventoryBackendClientError
from config.inventory_catalog import (
    InventoryCatalogError,
    InventoryCatalogRepository,
    catalog_inventory_selectable,
    default_catalog_path,
    merge_inventory_list_items,
)
from config.inventory_catalog_sync import (
    CatalogSyncStateRepository,
    InventoryCatalogSyncService,
    catalog_inventory_list_rows,
    collect_retirement_exempt_inventory_ids,
    default_catalog_sync_state_path,
)
from config.capture_binding import release_capture_freeze_if_terminal
from config.coordination import CONFIG_CATALOG_LOCK
from config.offline_package import OfflinePackageError, OfflinePackageImporter
from inventory_context import (
    InventoryContextError,
    begin_frozen_operational_context,
    clear_frozen_operational_context,
    inventory_context_status,
    operational_config_for_capture_start,
    peek_frozen_operational_context,
    peek_inventory_operational_config,
    restore_frozen_operational_context_from_selection,
    sync_or_load_inventory_context,
)
from package_upload_store import PackageUploadStore
from recognition import RecognitionService, SelectionError
from raw_capture_store import RawCaptureEventStore
from scanner_service import Reading, ScannerSession, SerialLineReader
from session_package_upload import (
    PackageUploadError,
    build_backend_client_from_environment,
    ensure_session_package_exported,
    export_context_for_session,
    upload_session_package,
)
from camera_session import wrap_camera_for_session
from diagnostics_service import collect_diagnostics
from panel_security import (
    PanelSecurityError,
    authorize_panel_request,
    clamp_pagination,
    panel_token_from_environment,
    redact_secret,
    resolve_photo_file,
    safe_static_filename,
    validate_capture_session_id,
)
from panel_service import PanelDeps, ScannerPanelService


ROOT = Path(__file__).resolve().parent
LOGGER = logging.getLogger(__name__)


def _inventory_backend_credentials() -> tuple[str, str] | None:
    base_url = (os.environ.get("DINAMIC_BACKEND_URL") or "").strip()
    device_token = (os.environ.get("DINAMIC_DEVICE_TOKEN") or "").strip()
    if base_url and device_token:
        return base_url, device_token
    return None


def _fetch_inventories_for_list(
    client: InventoryContextBackendClient,
    *,
    client_id: str,
) -> InventoryListFetchResult:
    fetch_method = getattr(client, "fetch_inventories_for_client", None)
    if callable(fetch_method):
        return fetch_method(client_id=client_id)
    items = client.list_inventories(client_id=client_id)
    return InventoryListFetchResult(items=items, complete=True)


def _catalog_inventory_entries(
    client_id: str,
    *,
    include_retired: bool = False,
) -> list[dict[str, str | None]]:
    try:
        rows = catalog_inventory_list_rows(
            client_id,
            InventoryCatalogRepository(default_catalog_path()),
            include_retired=include_retired,
        )
        if include_retired:
            return rows
        return merge_inventory_list_items(catalog_items=rows, remote_items=None)
    except InventoryCatalogError as exc:
        LOGGER.warning("inventory catalog unavailable: %s", exc)
        return []
    except OSError as exc:
        LOGGER.warning("inventory catalog unreadable: %s", exc)
        return []


def _extract_multipart_file(body: bytes, content_type: str) -> bytes:
    message = email.message_from_bytes(
        b"Content-Type: " + content_type.encode("utf-8") + b"\r\n\r\n" + body
    )
    for part in message.walk():
        if part.get_content_disposition() != "form-data":
            continue
        filename = part.get_filename()
        if filename is None:
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes) and payload:
            return payload
    raise ValueError("multipart upload missing file")


def settings_from_environment() -> tuple[str | None, int, int]:
    device = os.environ.get("SCANNER_DEVICE") or None
    baud_rate = int(os.environ.get("SCANNER_BAUD_RATE", "9600"))
    max_readings = int(os.environ.get("SCANNER_MAX_READINGS", "100"))
    return device, baud_rate, max_readings


def make_handler(
    session: ScannerSession,
    config_service: ConfigService,
    recognition_service: RecognitionService,
    capture_service: CaptureService,
    export_directory: Path | None = None,
    package_session_store: CaptureSessionStore | None = None,
    package_photos_root: Path | None = None,
    package_export_directory: Path | None = None,
    package_upload_store: PackageUploadStore | None = None,
    offline_package_importer: OfflinePackageImporter | None = None,
    raw_event_store: RawCaptureEventStore | None = None,
    panel_storage_root: Path | None = None,
    server_started_at_monotonic: float | None = None,
    catalog_sync_service: InventoryCatalogSyncService | None = None,
) -> type[BaseHTTPRequestHandler]:
    selection_operation_lock = threading.Lock()
    started_mono = server_started_at_monotonic or time.monotonic()
    storage_root = panel_storage_root or export_directory or ROOT
    photos_root = package_photos_root
    def _utc_now_iso_panel() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def _panel_config_status() -> dict[str, object]:
        payload: dict[str, object] = {
            "backend_configured": bool(
                (os.environ.get("DINAMIC_BACKEND_URL") or "").strip()
                and (os.environ.get("DINAMIC_DEVICE_TOKEN") or "").strip()
            ),
            "panel_auth_required": panel_token_from_environment() is not None,
            **config_service.status(),
        }
        if catalog_sync_service is not None:
            catalog_status = catalog_sync_service.status()
            payload.update(catalog_status)
            payload["backend_reachable"] = catalog_status.get(
                "catalog_backend_api_reachable"
            )
            payload["backend_checked_at"] = catalog_status.get(
                "catalog_backend_api_checked_at"
            )
        else:
            payload["backend_reachable"] = None
            payload["backend_checked_at"] = None
        return payload

    panel_service = ScannerPanelService(
        PanelDeps(
            capture_snapshot=capture_service.snapshot,
            session_snapshot=session.snapshot,
            inventory_context=inventory_context_status,
            config_status=_panel_config_status,
            session_store=package_session_store,
            raw_event_store=raw_event_store,
            photos_root=photos_root,
            package_upload_store=package_upload_store,
            storage_root=storage_root,
        )
    )

    def _release_capture_freeze_if_terminal() -> None:
        release_capture_freeze_if_terminal(
            str(capture_service.snapshot().get("state") or ""),
            end_recognition_freeze=recognition_service.end_capture_freeze,
            clear_inventory_freeze=clear_frozen_operational_context,
        )

    def _conflict_capture_body(extra: dict[str, object]) -> dict[str, object]:
        body = dict(extra)
        snapshot = capture_service.snapshot()
        body["capture"] = dict(snapshot) if "capture" not in body else body["capture"]
        if recognition_service.capture_binding_status().get("capture_active"):
            body["capture_binding"] = recognition_service.capture_binding_status()
        return body

    class RequestHandler(BaseHTTPRequestHandler):
        def _panel_authorized(self) -> bool:
            headers = getattr(self, "headers", {})
            if authorize_panel_request(headers):
                return True
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "panel_unauthorized"},
            )
            return False

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            path = self.path.split("?", 1)[0]

            if path == "/":
                self._send_file(
                    ROOT / "static" / "index.html",
                    "text/html; charset=utf-8",
                )
                return

            if path.startswith("/static/"):
                static_name = safe_static_filename(path.removeprefix("/static/"))
                if static_name is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                content_types = {
                    "panel.css": "text/css; charset=utf-8",
                    "panel.js": "application/javascript; charset=utf-8",
                    "index.html": "text/html; charset=utf-8",
                }
                self._send_file(
                    ROOT / "static" / static_name,
                    content_types.get(static_name, "application/octet-stream"),
                )
                return

            if path.startswith("/api/") and not self._panel_authorized():
                return

            if path == "/api/panel/home":
                self._send_json(HTTPStatus.OK, panel_service.home_payload())
                return

            if path == "/api/panel/raw-export":
                query = parse_qs(urlparse(self.path).query)
                session_param = self._query_param(query, "session_id") or ""
                if raw_event_store is None:
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "raw_store_unavailable"},
                    )
                    return
                try:
                    session_id = validate_capture_session_id(session_param)
                except PanelSecurityError:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_capture_session_id"},
                    )
                    return
                payload = raw_event_store.export_jsonl_bytes(session_id)
                filename = f"raw-{session_id}.jsonl"
                self._send_capture_file(
                    None,
                    filename,
                    "application/x-ndjson",
                    content=payload,
                )
                return

            if path == "/api/panel/raw-events":
                query = parse_qs(urlparse(self.path).query)
                offset, limit = clamp_pagination(
                    self._query_param(query, "offset") or "0",
                    self._query_param(query, "limit") or "18",
                    max_limit=100,
                )
                self._send_json(
                    HTTPStatus.OK,
                    panel_service.raw_events_page(
                        session_id=self._query_param(query, "session_id") or None,
                        offset=offset,
                        limit=limit,
                        query=self._query_param(query, "q") or "",
                        classification_filter=self._query_param(query, "classification")
                        or "",
                        photo_filter=self._query_param(query, "photo") or "",
                    ),
                )
                return

            if path.startswith("/api/panel/raw-events/"):
                event_id = unquote(path.removeprefix("/api/panel/raw-events/")).strip()
                query = parse_qs(urlparse(self.path).query)
                try:
                    detail = panel_service.raw_event_detail(
                        event_id,
                        session_id=self._query_param(query, "session_id") or None,
                    )
                except PanelSecurityError as exc:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": str(exc)},
                    )
                    return
                self._send_json(HTTPStatus.OK, detail)
                return

            if path == "/api/panel/photos":
                query = parse_qs(urlparse(self.path).query)
                offset, limit = clamp_pagination(
                    self._query_param(query, "offset") or "0",
                    self._query_param(query, "limit") or "9",
                    max_limit=60,
                )
                self._send_json(
                    HTTPStatus.OK,
                    panel_service.photos_page(
                        session_id=self._query_param(query, "session_id") or None,
                        offset=offset,
                        limit=limit,
                        photo_filter=self._query_param(query, "photo") or "",
                    ),
                )
                return

            if path == "/api/panel/sessions":
                self._send_json(HTTPStatus.OK, panel_service.list_sessions())
                return

            if path == "/api/panel/diagnostics":
                capture = capture_service.snapshot()
                session_snap = session.snapshot()
                metrics = collect_diagnostics(
                    storage_path=storage_root,
                    started_at_monotonic=started_mono,
                )
                pipeline = capture.get("photo_pipeline")
                pipeline_dict = pipeline if isinstance(pipeline, dict) else {}
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "metrics": metrics,
                        "components": {
                            "scanner_state": session_snap.get("scanner_state"),
                            "scanning": session_snap.get("scanning"),
                            "acquisition_halted": session_snap.get("acquisition_halted"),
                            "camera_state": pipeline_dict.get("camera_state"),
                            "camera_available": pipeline_dict.get("camera_state")
                            not in {None, "disabled", "unavailable"},
                            "raw_persistence_fatal": capture.get("raw_persistence_fatal"),
                            "capture_state": capture.get("state"),
                            "photo_queue_depth": pipeline_dict.get("queue_depth"),
                            "photo_queue_saturated": pipeline_dict.get("queue_saturated"),
                            "photo_queue_saturation_count": pipeline_dict.get(
                                "queue_saturation_count"
                            ),
                        },
                        "backend": _panel_config_status(),
                        "recent_errors": [
                            entry
                            for entry in (
                                capture.get("error"),
                                capture.get("listener_error"),
                                session_snap.get("error"),
                            )
                            if entry
                        ],
                    },
                )
                return

            if path.startswith("/api/media/photos/"):
                self._send_photo_media(path)
                return

            if path == "/api/state":
                state = session.snapshot()
                state["config"] = config_service.status()
                recognition_payload = recognition_service.selection()
                recognition_payload["capture_binding"] = (
                    recognition_service.capture_binding_status()
                )
                state["recognition"] = recognition_payload
                state["capture"] = self._public_capture_snapshot()
                state["inventory_context"] = inventory_context_status()
                self._send_json(
                    HTTPStatus.OK,
                    state,
                )
                return

            if path == "/api/config":
                config_payload: dict[str, object] = dict(config_service.status())
                if catalog_sync_service is not None:
                    config_payload.update(catalog_sync_service.status())
                self._send_json(
                    HTTPStatus.OK,
                    config_payload,
                )
                return

            if path == "/api/selection":
                self._send_json(HTTPStatus.OK, recognition_service.selection())
                return

            if path == "/api/capture":
                self._send_json(HTTPStatus.OK, self._public_capture_snapshot())
                return

            if path == "/api/capture/download":
                self._send_capture_download()
                return

            if path in {"/api/capture/export", "/api/capture/upload"}:
                self._send_json(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    {"error": "method_not_allowed", "message": "use POST"},
                )
                return

            if path == "/api/config/clients":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "items": config_service.clients(),
                    },
                )
                return

            client_prefix = "/api/config/clients/"

            if path.startswith(client_prefix):
                remainder = path.removeprefix(client_prefix)
                parts = [
                    unquote(part).strip()
                    for part in remainder.split("/")
                    if part.strip()
                ]

                if len(parts) == 1:
                    client_id = parts[0]
                    client = config_service.client_config(client_id)

                    if client is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"error": "client_not_found"},
                        )
                    else:
                        self._send_json(
                            HTTPStatus.OK,
                            client,
                        )
                    return

                if (
                    len(parts) == 2
                    and parts[1] == "suppliers"
                ):
                    client_id = parts[0]
                    client = config_service.client_config(client_id)

                    if client is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"error": "client_not_found"},
                        )
                    else:
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "items": config_service.suppliers(
                                    client_id
                                )
                            },
                        )
                    return

                if (
                    len(parts) == 3
                    and parts[1] == "suppliers"
                ):
                    client_id = parts[0]
                    supplier_id = parts[2]

                    client = config_service.client_config(client_id)

                    if client is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"error": "client_not_found"},
                        )
                        return

                    supplier = config_service.supplier_config(
                        client_id,
                        supplier_id,
                    )

                    if supplier is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"error": "supplier_not_found"},
                        )
                    else:
                        self._send_json(
                            HTTPStatus.OK,
                            supplier,
                        )
                    return

            if path == "/api/inventories":
                self._send_inventory_list()
                return

            if path == "/api/inventory-context":
                self._send_json(HTTPStatus.OK, inventory_context_status())
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "not_found"},
            )

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            path = self.path.split("?", 1)[0]

            if path.startswith("/api/") and not self._panel_authorized():
                return

            if path == "/api/scanning/start":
                # Serialize start against selection updates so one session never
                # begins with a selection concurrently being replaced.
                with selection_operation_lock:
                    if capture_service.snapshot()["state"] == "ACTIVE":
                        self._send_json(HTTPStatus.CONFLICT, {"error": "capture_controls_scanner"})
                        return
                    state = session.start()
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/scanning/stop":
                with selection_operation_lock:
                    if capture_service.snapshot()["state"] == "ACTIVE":
                        self._send_json(HTTPStatus.CONFLICT, {"error": "capture_controls_scanner"})
                        return
                    state = session.stop()
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/config/sync":
                self._send_json(
                    HTTPStatus.OK,
                    config_service.sync(),
                )
                return

            if path == "/api/catalog/sync":
                if catalog_sync_service is None:
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "catalog_sync_unavailable"},
                    )
                    return
                self._send_json(
                    HTTPStatus.OK,
                    catalog_sync_service.sync(trigger="manual", force=True),
                )
                return

            if path == "/api/config/import":
                self._handle_config_import()
                return

            if path == "/api/selection":
                try:
                    payload = self._read_json_body()
                    with selection_operation_lock:
                        if capture_service.snapshot()["state"] == "ACTIVE":
                            raise SelectionError("selection_locked_while_capture_active")
                        selection = recognition_service.select(
                            payload.get("client_id"),
                            payload.get("supplier_id"),
                            scanning=bool(session.snapshot()["scanning"]),
                        )
                except SelectionError as exc:
                    self._send_json(HTTPStatus.CONFLICT if str(exc) in {"selection_locked_while_scanning", "selection_locked_while_capture_active"} else HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return
                self._send_json(HTTPStatus.OK, selection)
                return

            if path == "/api/inventories/local":
                try:
                    payload = self._read_json_body()
                    selection = recognition_service.selection()
                    client_id = str(
                        payload.get("client_id") or selection.get("client_id") or ""
                    ).strip()
                    name = str(payload.get("name") or "").strip()
                    if not client_id:
                        raise InventoryCatalogError(
                            "INVENTORY_CLIENT_REQUIRED",
                            "seleccioná un cliente antes de crear un inventario local",
                        )
                    with selection_operation_lock:
                        if capture_service.snapshot()["state"] == "ACTIVE":
                            self._send_json(
                                HTTPStatus.CONFLICT,
                                {"error": "selection_locked_while_capture_active"},
                            )
                            return
                        with CONFIG_CATALOG_LOCK:
                            entry = InventoryCatalogRepository(
                                default_catalog_path()
                            ).register_local_inventory(client_id=client_id, name=name)
                except InventoryCatalogError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": exc.code, "message": str(exc)},
                    )
                    return
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "inventory_id": entry.inventory_id,
                        "name": entry.name,
                        "client_id": entry.client_id,
                        "status": entry.status,
                    },
                )
                return

            if path == "/api/inventory-context":
                try:
                    payload = self._read_json_body()
                    inventory_id = payload.get("inventory_id")
                    if not isinstance(inventory_id, str) or not inventory_id.strip():
                        raise InventoryContextError(
                            "INVENTORY_SELECTION_REQUIRED",
                            "seleccioná un inventario para sincronizar el contexto local",
                        )
                    selection = recognition_service.selection()
                    with selection_operation_lock:
                        if capture_service.snapshot()["state"] == "ACTIVE":
                            self._send_json(
                                HTTPStatus.CONFLICT,
                                {"error": "selection_locked_while_capture_active"},
                            )
                            return
                        config = sync_or_load_inventory_context(
                            inventory_id=inventory_id.strip(),
                            expected_client_id=str(selection.get("client_id") or "") or None,
                        )
                except InventoryContextError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": exc.code, "message": str(exc)},
                    )
                    return
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "inventory_id": config.inventory_id,
                        "client_id": config.client_id,
                        "aisle_count": len(config.aisles),
                    },
                )
                return

            if path == "/api/capture/start":
                frozen_started = False
                try:
                    payload = self._read_json_body()
                    with selection_operation_lock:
                        session_before = session.snapshot()
                        if session_before["scanner_state"] == "not_configured":
                            raise CaptureError("scanner_not_configured")
                        if session_before["scanning"]:
                            raise CaptureError("scanner_already_active")
                        selection = recognition_service.selection()
                        client_id = str(selection.get("client_id") or "").strip() or None
                        requested_inventory = payload.get("inventory_id")
                        inventory_arg = (
                            requested_inventory.strip()
                            if isinstance(requested_inventory, str)
                            else None
                        )
                        try:
                            operational = operational_config_for_capture_start(
                                inventory_id=inventory_arg,
                                client_id=client_id,
                            )
                            effective_client = (
                                str(operational.client_id or client_id or "").strip() or None
                            )
                            if not catalog_inventory_selectable(
                                InventoryCatalogRepository(default_catalog_path()),
                                inventory_id=operational.inventory_id,
                                client_id=effective_client,
                            ):
                                raise CaptureError("inventory_retired_from_selection")
                            begin_frozen_operational_context(operational)
                            recognition_service.begin_capture_freeze(
                                inventory_id=operational.inventory_id,
                            )
                            frozen_started = True
                        except SelectionError as exc:
                            raise CaptureError(str(exc)) from exc
                        except InventoryContextError as exc:
                            raise CaptureError(exc.code) from exc
                        capture = capture_service.start(
                            payload.get("aisle_code"),
                            inventory_id=payload.get("inventory_id"),
                        )
                        scanner_state = session.start()
                        if not scanner_state["scanning"]:
                            capture_service.abort_start("scanner_not_started")
                            recognition_service.end_capture_freeze()
                            clear_frozen_operational_context()
                            frozen_started = False
                            LOGGER.error("scanner start failed during capture start")
                            raise CaptureError("scanner_not_started")
                except CaptureError as exc:
                    if frozen_started:
                        recognition_service.end_capture_freeze()
                        clear_frozen_operational_context()
                    body: dict[str, object] = {"error": str(exc)}
                    cause = exc.__cause__
                    if isinstance(cause, InventoryContextError):
                        body["message"] = str(cause)
                    self._send_json(HTTPStatus.BAD_REQUEST, body)
                    return
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return
                self._send_json(HTTPStatus.OK, capture)
                return

            if path == "/api/capture/finish":
                capture: dict[str, object] | None = None
                try:
                    with selection_operation_lock:
                        session.stop()
                        capture_service.finish()
                        capture = self._export_package_after_finish()
                except CaptureError as exc:
                    _release_capture_freeze_if_terminal()
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        _conflict_capture_body(
                            {
                                "error": str(exc),
                                "capture": self._public_capture_snapshot(),
                            }
                        ),
                    )
                    return
                except PackageUploadError as exc:
                    capture_service.mark_export_failed(f"{exc.code}: {exc}")
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        _conflict_capture_body(
                            {
                                "error": exc.code,
                                "message": str(exc),
                                "capture": self._public_capture_snapshot(),
                            }
                        ),
                    )
                    _release_capture_freeze_if_terminal()
                    return
                except Exception as exc:
                    capture_service.mark_export_failed(
                        f"{type(exc).__name__}: {exc}"
                    )
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        _conflict_capture_body(
                            {
                                "error": "package_export_failed",
                                "message": str(exc),
                                "capture": self._public_capture_snapshot(),
                            }
                        ),
                    )
                    _release_capture_freeze_if_terminal()
                    return
                _release_capture_freeze_if_terminal()
                assert capture is not None
                self._send_json(HTTPStatus.OK, capture)
                return

            if path == "/api/capture/export":
                self._handle_capture_export()
                return

            if path == "/api/capture/upload":
                self._handle_capture_upload()
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "not_found"},
            )

        def _package_export_configured(self) -> bool:
            return (
                package_session_store is not None
                and package_photos_root is not None
                and package_export_directory is not None
                and package_upload_store is not None
            )

        def _exported_zip_path(self, snapshot: dict[str, object]) -> Path | None:
            if package_upload_store is None or package_export_directory is None:
                return None
            session_id = snapshot.get("capture_session_id")
            if not isinstance(session_id, str) or not session_id.strip():
                return None
            record = package_upload_store.load(session_id.strip())
            if record is None:
                return None
            zip_path = Path(record.zip_path)
            try:
                resolved = zip_path.resolve()
                resolved.relative_to(package_export_directory.resolve())
            except (OSError, ValueError):
                return None
            if resolved.suffix.lower() != ".zip" or not resolved.is_file():
                return None
            return resolved

        def _public_capture_snapshot(self) -> dict[str, object]:
            snapshot = dict(capture_service.snapshot())
            zip_path = self._exported_zip_path(snapshot)
            if zip_path is not None:
                snapshot["filename"] = zip_path.name
                snapshot["package_filename"] = zip_path.name
                snapshot["archived_filename"] = None
            elif self._package_export_configured() and snapshot.get("state") == "FINISHED":
                filename = snapshot.get("filename")
                if isinstance(filename, str) and filename.endswith(".txt"):
                    snapshot["filename"] = None
                snapshot["archived_filename"] = None
            return snapshot

        def _export_finished_session_package(self):
            assert package_session_store is not None
            assert package_photos_root is not None
            assert package_export_directory is not None
            assert package_upload_store is not None
            snapshot = capture_service.snapshot()
            session_id = snapshot.get("capture_session_id")
            if not isinstance(session_id, str) or not session_id.strip():
                raise PackageUploadError(
                    "capture_session_unavailable",
                    "capture session is unavailable",
                )
            stored = package_session_store.load_session(session_id.strip())
            if stored is None:
                raise PackageUploadError(
                    "capture_session_not_found",
                    "capture session was not persisted",
                )
            context = export_context_for_session(stored)
            return ensure_session_package_exported(
                session_store=package_session_store,
                photos_root=package_photos_root,
                output_directory=package_export_directory,
                capture_session_id=session_id.strip(),
                context=context,
                upload_store=package_upload_store,
            )

        def _export_package_after_finish(self) -> dict[str, object]:
            snapshot = capture_service.snapshot()
            if snapshot.get("state") not in {"FINISHED", "EXPORT_FAILED"}:
                return self._public_capture_snapshot()
            if not self._package_export_configured():
                if snapshot.get("accepted_count"):
                    raise PackageUploadError(
                        "package_export_unavailable",
                        "session package export is not configured",
                    )
                return snapshot
            if not snapshot.get("physical_count"):
                return self._public_capture_snapshot()
            outcome = self._export_finished_session_package()
            if not outcome.zip_path.is_file():
                raise PackageUploadError(
                    "PACKAGE_ZIP_MISSING",
                    "session package export did not produce a ZIP file",
                )
            capture_service.mark_package_export_succeeded()
            return self._public_capture_snapshot()

        def _handle_capture_export(self) -> None:
            if not self._package_export_configured():
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "package_export_unavailable"},
                )
                return
            session_id = self._require_finished_capture_session_id()
            if session_id is None:
                return
            try:
                outcome = self._export_finished_session_package()
                if not outcome.zip_path.is_file():
                    raise PackageUploadError(
                        "PACKAGE_ZIP_MISSING",
                        "session package export did not produce a ZIP file",
                    )
                capture_service.mark_package_export_succeeded()
            except PackageUploadError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": exc.code, "message": str(exc)},
                )
                return
            except CaptureError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": str(exc)},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "capture_session_id": outcome.capture_session_id,
                    "export_id": outcome.export_id,
                    "zip_path": str(outcome.zip_path),
                    "reused_existing_zip": outcome.reused_existing_zip,
                    "upload_state": outcome.upload_state,
                },
            )

        def _handle_capture_upload(self) -> None:
            if package_upload_store is None:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "package_upload_unavailable"},
                )
                return
            session_id = self._require_finished_capture_session_id()
            if session_id is None:
                return
            try:
                stored = package_session_store.load_session(session_id)
                if stored is None:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {"error": "capture_session_not_found"},
                    )
                    return
                context = export_context_for_session(stored)
                backend_client = build_backend_client_from_environment()
                outcome = upload_session_package(
                    capture_session_id=session_id,
                    inventory_id=context.inventory_id,
                    upload_store=package_upload_store,
                    backend_client=backend_client,
                    client_supplier_id=context.client_supplier_id,
                )
            except PackageUploadError as exc:
                status = HTTPStatus.BAD_REQUEST
                self._send_json(
                    status,
                    {"error": exc.code, "message": str(exc)},
                )
                return
            except InventoryBackendClientError as exc:
                status = HTTPStatus.BAD_GATEWAY
                if exc.http_status in {401, 403}:
                    status = HTTPStatus(exc.http_status)
                self._send_json(
                    status,
                    {
                        "error": exc.code,
                        "message": str(exc),
                        "http_status": exc.http_status,
                    },
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "capture_session_id": outcome.capture_session_id,
                    "export_id": outcome.export_id,
                    "package_id": outcome.package_id,
                    "inventory_id": outcome.inventory_id,
                    "status": outcome.status,
                    "preview_skipped": outcome.preview_skipped,
                    "confirm_duplicate": outcome.confirm_duplicate,
                    "upload_state": outcome.upload_state,
                },
            )

        def _require_finished_capture_session_id(self) -> str | None:
            snapshot = capture_service.snapshot()
            if snapshot.get("state") not in {"FINISHED", "EXPORT_FAILED"}:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "capture_not_finished"},
                )
                return None
            session_id = snapshot.get("capture_session_id")
            if not isinstance(session_id, str) or not session_id.strip():
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "capture_session_unavailable"},
                )
                return None
            return session_id.strip()

        def _query_param(self, query: dict[str, list[str]], name: str) -> str:
            raw = query.get(name, [""])[0]
            return raw.strip() if isinstance(raw, str) else ""

        def _send_photo_media(self, path: str) -> None:
            if photos_root is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "photos_unavailable"},
                )
                return
            remainder = path.removeprefix("/api/media/photos/").strip("/")
            parts = remainder.split("/", 1)
            if len(parts) != 2:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_photo_path"})
                return
            session_part, file_part = parts
            try:
                session_id = validate_capture_session_id(unquote(session_part))
                file_path = resolve_photo_file(
                    photos_root,
                    session_id,
                    unquote(file_part),
                )
            except PanelSecurityError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not file_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "photo_not_found"})
                return
            self._send_capture_file(
                file_path,
                file_path.name,
                "image/jpeg",
            )

        def _send_file(
            self,
            path: Path,
            content_type: str,
        ) -> None:
            try:
                content = path.read_bytes()
            except OSError:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "page_unavailable"},
                )
                return

            self.send_response(HTTPStatus.OK)
            self.send_header(
                "Content-Type",
                content_type,
            )
            self.send_header(
                "Content-Length",
                str(len(content)),
            )
            self.end_headers()
            self.wfile.write(content)

        def _send_capture_download(self) -> None:
            snapshot = capture_service.snapshot()
            if snapshot.get("state") != "FINISHED":
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "capture_download_unavailable"},
                )
                return

            zip_path = self._exported_zip_path(snapshot)
            if zip_path is not None:
                self._send_capture_file(
                    zip_path,
                    zip_path.name,
                    "application/zip",
                )
                return

            filename = snapshot.get("filename")
            if (
                self._package_export_configured()
                or not isinstance(filename, str)
                or export_directory is None
            ):
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "capture_download_unavailable"},
                )
                return

            try:
                directory = export_directory.resolve()
                file_path = (directory / filename).resolve()
                if Path(filename).name != filename or not filename.endswith(".txt"):
                    raise ValueError("invalid capture filename")
                file_path.relative_to(directory)
                if not file_path.is_file():
                    raise FileNotFoundError(file_path)
            except (OSError, ValueError) as exc:
                LOGGER.warning(
                    "capture download unavailable filename=%r reason=%s: %s",
                    filename,
                    type(exc).__name__,
                    exc,
                )
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "capture_download_unavailable"},
                )
                return
            self._send_capture_file(
                file_path,
                filename,
                "text/plain; charset=utf-8",
            )

        def _send_capture_file(
            self,
            file_path: Path | None,
            filename: str,
            content_type: str,
            *,
            content: bytes | None = None,
        ) -> None:
            if content is None:
                if file_path is None:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "download_unavailable"},
                    )
                    return
                try:
                    content = file_path.read_bytes()
                except OSError as exc:
                    LOGGER.warning(
                        "capture download unavailable filename=%r reason=%s: %s",
                        filename,
                        type(exc).__name__,
                        exc,
                    )
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "capture_download_unavailable"},
                    )
                    return
            assert content is not None
            escaped_filename = filename.replace("\\", "\\\\").replace('"', '\\"')
            disposition = (
                f'attachment; filename="{escaped_filename}"; '
                f"filename*=UTF-8''{quote(filename)}"
            )
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", disposition)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _send_inventory_list(self) -> None:
            query = parse_qs(urlparse(self.path).query)
            raw_client = query.get("client_id", [""])[0]
            client_id = raw_client.strip() if isinstance(raw_client, str) else ""
            if not client_id:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "source": "unavailable",
                        "items": [],
                        "error": "INVENTORY_CLIENT_REQUIRED",
                        "message": "seleccioná un cliente para listar inventarios",
                    },
                )
                return
            credentials = _inventory_backend_credentials()
            backend_url = (os.environ.get("DINAMIC_BACKEND_URL") or "").strip()
            catalog_entries = _catalog_inventory_entries(
                client_id,
                include_retired=True,
            )
            if credentials is None and backend_url:
                if catalog_entries:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "source": "catalog",
                            "items": merge_inventory_list_items(
                                catalog_items=catalog_entries,
                                remote_items=None,
                            ),
                        },
                    )
                    return
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {
                        "source": "unavailable",
                        "items": [],
                        "error": "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
                        "message": "DINAMIC_BACKEND_URL and DINAMIC_DEVICE_TOKEN are required",
                    },
                )
                return
            if credentials is not None:
                base_url, device_token = credentials
                try:
                    fetch = _fetch_inventories_for_list(
                        InventoryContextBackendClient(base_url, device_token),
                        client_id=client_id,
                    )
                    fetch = validate_inventory_list_fetch(client_id=client_id, fetch=fetch)
                    if not fetch.complete:
                        raise InventoryContextSyncError(
                            "inventory list pagination incomplete",
                            code="INVENTORY_LIST_INCOMPLETE",
                        )
                    remote_items = [
                        {
                            "id": entry.inventory_id,
                            "name": entry.name,
                            "client_id": entry.client_id,
                            "status": entry.status,
                        }
                        for entry in fetch.items
                    ]
                    merged_items = merge_inventory_list_items(
                        catalog_items=catalog_entries,
                        remote_items=remote_items,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "source": "merged",
                            "items": merged_items,
                        },
                    )
                    return
                except InventoryContextSyncError as exc:
                    LOGGER.warning("inventory list unavailable from backend: %s", exc)
                    if exc.code in {
                        "INVENTORY_CONTEXT_AUTH_FAILED",
                        "INVENTORY_CONTEXT_FORBIDDEN",
                    }:
                        status = (
                            HTTPStatus.UNAUTHORIZED
                            if exc.code == "INVENTORY_CONTEXT_AUTH_FAILED"
                            else HTTPStatus.FORBIDDEN
                        )
                        self._send_json(
                            status,
                            {
                                "source": "unavailable",
                                "items": [],
                                "error": exc.code,
                                "message": str(exc),
                            },
                        )
                        return
                    if exc.code in {"INVENTORY_NOT_FOUND", "CLIENT_NOT_FOUND"} or exc.http_status == 404:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {
                                "source": "unavailable",
                                "items": [],
                                "error": exc.code or "INVENTORY_NOT_FOUND",
                                "message": str(exc),
                            },
                        )
                        return
                    if exc.code != "INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE":
                        if catalog_entries:
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "source": "catalog",
                                    "items": merge_inventory_list_items(
                                        catalog_items=catalog_entries,
                                        remote_items=None,
                                    ),
                                },
                            )
                            return
                        self._send_json(
                            HTTPStatus.BAD_GATEWAY,
                            {
                                "source": "unavailable",
                                "items": [],
                                "error": exc.code or "INVENTORY_CONTEXT_SYNC_FAILED",
                                "message": str(exc),
                            },
                        )
                        return
            if catalog_entries:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "source": "catalog",
                        "items": merge_inventory_list_items(
                            catalog_items=catalog_entries,
                            remote_items=None,
                        ),
                    },
                )
                return
            try:
                cached = peek_inventory_operational_config()
            except InventoryContextError:
                cached = None
            if cached is not None and (
                not cached.client_id or cached.client_id == client_id
            ):
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "source": "cache",
                        "items": [
                            {
                                "id": cached.inventory_id,
                                "name": cached.inventory_id,
                                "client_id": cached.client_id,
                                "status": "cached",
                            }
                        ],
                    },
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "source": "unavailable",
                    "items": [],
                    "error": "INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
                    "message": (
                        "no hay contexto de inventario disponible offline; "
                        "sincronizá un inventario estando en línea antes de operar sin conexión"
                    ),
                },
            )

        def _handle_config_import(self) -> None:
            if offline_package_importer is None:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "config_import_unavailable"},
                )
                return
            try:
                payload = self._read_package_upload()
                outcome = offline_package_importer.import_json_bytes(payload)
                config_service.reload_from_repository()
            except OfflinePackageError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": exc.code, "message": str(exc)},
                )
                return
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "PACKAGE_INVALID", "message": str(exc)},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "imported",
                    "clients_added": outcome.clients_added,
                    "clients_updated": outcome.clients_updated,
                    "inventories_added": outcome.inventories_added,
                    "inventories_updated": outcome.inventories_updated,
                    "contexts_added": outcome.contexts_added,
                    "contexts_updated": outcome.contexts_updated,
                },
            )

        def _read_package_upload(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0"))
            max_bytes = 20 * 1024 * 1024
            if length < 1 or length > max_bytes:
                raise ValueError("invalid upload size")
            body = self.rfile.read(length)
            content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type == "application/json":
                return body
            if content_type == "multipart/form-data":
                return _extract_multipart_file(body, self.headers.get("Content-Type") or "")
            raise ValueError("unsupported content type")

        def _read_json_body(self) -> dict[str, object]:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 4096:
                raise ValueError("invalid request body")
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("request body must be an object")
            return value

        def _send_json(
            self,
            status: HTTPStatus,
            data: dict[str, object],
        ) -> None:
            content = json.dumps(data).encode("utf-8")

            self.send_response(status)
            self.send_header(
                "Content-Type",
                "application/json; charset=utf-8",
            )
            self.send_header(
                "Content-Length",
                str(len(content)),
            )
            self.end_headers()
            self.wfile.write(content)

        def log_message(
            self,
            format: str,
            *args: object,
        ) -> None:
            # Keep the service log concise;
            # scanner errors are exposed in /api/state.
            return

    return RequestHandler


def build_session(
    device: str | None,
    baud_rate: int,
    max_readings: int,
    reading_policy: Callable[[str], dict[str, object]] | None = None,
    raw_capture_handler: Callable[..., str] | None = None,
    raw_transport_handler: Callable[..., None] | None = None,
    reading_listener: Callable[[Reading], None] | None = None,
    listener_error_handler: Callable[[Exception], None] | None = None,
    capture_telemetry_provider: Callable[[], dict[str, object]] | None = None,
) -> ScannerSession:
    factory: Callable[[], SerialLineReader] | None = None

    if device:
        def create_reader() -> SerialLineReader:
            return SerialLineReader(
                device,
                baud_rate,
            )
        factory = create_reader

    return ScannerSession(
        factory,
        max_readings=max_readings,
        reading_policy=reading_policy,
        raw_capture_handler=raw_capture_handler,
        raw_transport_handler=raw_transport_handler,
        reading_listener=reading_listener,
        listener_error_handler=listener_error_handler,
        capture_telemetry_provider=capture_telemetry_provider,
    )


def run_backend_connectivity_monitor(
    stop_event: threading.Event,
    catalog_sync_service: InventoryCatalogSyncService,
    *,
    interval_seconds: int,
) -> None:
    probe_interval = max(
        15,
        interval_seconds,
    )
    reconnect_sync_lock = threading.Lock()

    while not stop_event.is_set():
        if stop_event.wait(probe_interval):
            return
        credentials = _inventory_backend_credentials()
        if credentials is None:
            catalog_sync_service.record_backend_probe(reachable=None)
            continue
        base_url, device_token = credentials
        reachable = False
        try:
            timeout = float(
                os.environ.get("DINAMIC_INVENTORY_CATALOG_PROBE_TIMEOUT_SEC", "5")
            )
            InventoryContextBackendClient(
                base_url,
                device_token,
                timeout_seconds=max(1.0, timeout),
            ).probe_backend_api()
            reachable = True
        except InventoryContextSyncError:
            reachable = False
        if catalog_sync_service.record_backend_probe(reachable=reachable):
            if reconnect_sync_lock.acquire(blocking=False):
                try:
                    catalog_sync_service.sync(trigger="reconnect", force=True)
                finally:
                    reconnect_sync_lock.release()


def run_catalog_sync_scheduler(
    stop_event: threading.Event,
    catalog_sync_service: InventoryCatalogSyncService,
    *,
    interval_seconds: int,
    initial_delay_seconds: int,
) -> None:
    """Periodically reconcile the inventory catalog on its own schedule."""

    if stop_event.wait(initial_delay_seconds):
        return
    catalog_interval = max(1, interval_seconds)
    deferred_retry = max(
        5,
        int(
            os.environ.get(
                "DINAMIC_INVENTORY_CATALOG_SYNC_DEFERRED_RETRY_SECONDS",
                "15",
            )
        ),
    )
    first_sync = True
    while not stop_event.is_set():
        trigger = "startup" if first_sync else "interval"
        first_sync = False
        wait_seconds = catalog_interval
        try:
            result = catalog_sync_service.sync(trigger=trigger)
            if result.get("catalog_sync_deferred"):
                wait_seconds = min(catalog_interval, deferred_retry)
        except Exception as exc:
            print(f"Inventory catalog auto-sync failed: {exc}")
        if stop_event.wait(wait_seconds):
            return


def run_config_auto_sync(
    config_service: ConfigService,
    recognition_service: RecognitionService,
    stop_event: threading.Event,
    interval_seconds: int,
    initial_delay_seconds: int,
) -> None:
    """Periodically refresh the local recognition snapshot without blocking the server."""

    if stop_event.wait(initial_delay_seconds):
        return

    while not stop_event.is_set():
        try:
            config_service.sync()
        except Exception as exc:
            # Auto-sync must never terminate the local scanner service.
            print(f"Config auto-sync failed: {exc}")
        try:
            from inventory_context import (
                InventoryContextError,
                auto_sync_inventory_context_targets,
                sync_inventory_context_from_backend,
            )

            inventory_id, context_client_id = auto_sync_inventory_context_targets()
            client_id = (
                recognition_service.operational_client_id_for_auto_sync()
                or context_client_id
            )
            if inventory_id and client_id:
                sync_inventory_context_from_backend(
                    inventory_id=inventory_id,
                    expected_client_id=client_id,
                )
        except InventoryContextError as exc:
            if exc.code not in {
                "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
                "INVENTORY_CLIENT_REQUIRED",
                "INVENTORY_SELECTION_REQUIRED",
            }:
                print(f"Inventory context auto-sync failed: {exc}")
        except Exception as exc:
            print(f"Inventory context auto-sync failed: {exc}")

        if stop_event.wait(interval_seconds):
            return


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    default_device, default_baud_rate, default_max_readings = (
        settings_from_environment()
    )

    parser = argparse.ArgumentParser(
        description="Dinamic local Raspberry scanner"
    )
    parser.add_argument(
        "--host",
        default=os.environ.get(
            "SCANNER_HOST",
            "0.0.0.0",
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(
            os.environ.get(
                "SCANNER_PORT",
                "8080",
            )
        ),
    )
    parser.add_argument(
        "--device",
        default=default_device,
    )
    parser.add_argument(
        "--baud-rate",
        type=int,
        default=default_baud_rate,
    )
    parser.add_argument(
        "--max-readings",
        type=int,
        default=default_max_readings,
    )

    args = parser.parse_args()

    config_path = Path(
        os.environ.get(
            "DINAMIC_CONFIG_PATH",
            "/var/lib/dinamic-raspberry-scanner/recognition-config.json",
        )
    )

    backend_url = (
        os.environ.get("DINAMIC_BACKEND_URL") or ""
    ).strip()

    device_token = (
        os.environ.get("DINAMIC_DEVICE_TOKEN") or ""
    ).strip() or None

    sync_interval_seconds = max(
        60,
        int(
            os.environ.get(
                "DINAMIC_CONFIG_SYNC_INTERVAL_SECONDS",
                "900",
            )
        ),
    )

    sync_initial_delay_seconds = max(
        0,
        int(
            os.environ.get(
                "DINAMIC_CONFIG_SYNC_INITIAL_DELAY_SECONDS",
                "3",
            )
        ),
    )

    backend_client = (
        BackendSnapshotClient(
            backend_url,
            device_token,
        )
        if backend_url
        else None
    )

    snapshot_repository = SnapshotRepository(config_path)
    config_service = ConfigService(
        snapshot_repository,
        backend_client,
    )
    catalog_repository = InventoryCatalogRepository(default_catalog_path())
    offline_package_importer = OfflinePackageImporter(
        snapshot_repository,
        catalog_repository,
    )
    recognition_service = RecognitionService(config_service)
    export_directory = Path(
        os.environ.get(
            "DINAMIC_EXPORT_DIRECTORY",
            "/var/lib/dinamic-raspberry-scanner/exports",
        )
    )
    sessions_directory = Path(
        os.environ.get(
            "DINAMIC_CAPTURE_SESSIONS_DIRECTORY",
            str(export_directory.parent / "capture-sessions"),
        )
    )
    photos_root = Path(
        os.environ.get(
            "DINAMIC_PHOTOS_DIRECTORY",
            str(export_directory / "photos"),
        )
    )
    try:
        camera = wrap_camera_for_session(build_camera_from_environment())
    except CameraConfigurationError as exc:
        raise SystemExit(f"Camera configuration error: {exc}") from exc
    session_store = CaptureSessionStore(sessions_directory)
    raw_events_directory = Path(
        os.environ.get(
            "DINAMIC_RAW_CAPTURE_DIRECTORY",
            str(export_directory.parent / "raw-capture-events"),
        )
    )
    device_id = (
        os.environ.get("DINAMIC_DEVICE_ID") or "raspberry-scanner"
    ).strip()
    raw_event_store = RawCaptureEventStore(raw_events_directory, device_id)
    capture_service = CaptureService(
        recognition_service,
        export_directory,
        camera=camera,
        session_store=session_store,
        raw_event_store=raw_event_store,
        photos_root=photos_root,
    )

    def _recognition_snapshot_ready() -> bool:
        return config_service.snapshot() is not None

    def _catalog_client_ids() -> tuple[str, ...]:
        snapshot = config_service.snapshot()
        if snapshot is None:
            return ()
        return tuple(client.client_id for client in snapshot.clients)

    def _protected_inventory_ids() -> frozenset[str]:
        frozen = peek_frozen_operational_context()
        return collect_retirement_exempt_inventory_ids(
            capture_snapshot=capture_service.snapshot,
            frozen_inventory_id=lambda: frozen.inventory_id if frozen else None,
        )

    catalog_sync_service = InventoryCatalogSyncService(
        catalog_repository=catalog_repository,
        state_repository=CatalogSyncStateRepository(default_catalog_sync_state_path()),
        client_ids_provider=_catalog_client_ids,
        protected_inventory_ids_provider=_protected_inventory_ids,
        credentials_provider=_inventory_backend_credentials,
        recognition_snapshot_ready_provider=_recognition_snapshot_ready,
    )

    restored = capture_service.snapshot()
    selection_payload = restored.get("selection")
    if restored.get("state") in {"ACTIVE", "FINISHED", "EXPORT_FAILED"} and isinstance(
        selection_payload, dict
    ):
        recognition_service.restore_capture_freeze_from_session(selection_payload)
        inventory_restore = restore_frozen_operational_context_from_selection(
            selection_payload
        )
        if not inventory_restore.get("inventory_context_restored"):
            LOGGER.warning(
                "inventory context freeze restore incomplete: %s",
                inventory_restore.get("reason"),
            )
    from session_package_upload import (
        package_export_directory_from_environment,
        package_upload_store_from_environment,
    )

    package_export_directory = package_export_directory_from_environment(export_directory)
    package_upload_store = package_upload_store_from_environment(export_directory)
    session = build_session(
        args.device,
        args.baud_rate,
        args.max_readings,
        recognition_service.process,
        capture_service.ingest_serial_line,
        capture_service.report_serial_transport_error,
        capture_service.record,
        capture_service.report_listener_error,
        capture_service.photo_pipeline_telemetry,
    )

    if capture_service.snapshot().get("state") == "ACTIVE":
        resumed = session.start()
        if not resumed.get("scanning"):
            LOGGER.error(
                "scanner resume failed for restored active capture: %s",
                resumed.get("error"),
            )

    sync_stop_event = threading.Event()

    backend_probe_interval_seconds = max(
        15,
        int(os.environ.get("DINAMIC_INVENTORY_CATALOG_PROBE_INTERVAL_SECONDS", "60")),
    )

    catalog_sync_interval_seconds = max(
        60,
        int(
            os.environ.get(
                "DINAMIC_INVENTORY_CATALOG_SYNC_INTERVAL_SECONDS",
                str(sync_interval_seconds),
            )
        ),
    )

    from device_online_service import DeviceOnlineService, run_device_online_worker

    device_online_service = DeviceOnlineService(
        session_store=session_store,
        package_upload_store=package_upload_store,
        export_directory=export_directory,
        photos_root=photos_root,
    )
    device_online_interval = max(
        60,
        int(os.environ.get("DINAMIC_RASPBERRY_HEARTBEAT_INTERVAL_SECONDS", "120")),
    )

    connectivity_thread = threading.Thread(
        target=run_backend_connectivity_monitor,
        args=(sync_stop_event, catalog_sync_service),
        kwargs={"interval_seconds": backend_probe_interval_seconds},
        name="backend-connectivity-monitor",
        daemon=True,
    )

    device_online_thread = threading.Thread(
        target=run_device_online_worker,
        args=(sync_stop_event, device_online_service),
        kwargs={
            "interval_seconds": device_online_interval,
            "initial_delay_seconds": sync_initial_delay_seconds,
        },
        name="raspberry-device-online",
        daemon=True,
    )

    recognition_sync_thread = threading.Thread(
        target=run_config_auto_sync,
        args=(
            config_service,
            recognition_service,
            sync_stop_event,
            sync_interval_seconds,
            sync_initial_delay_seconds,
        ),
        name="recognition-config-auto-sync",
        daemon=True,
    )

    catalog_sync_thread = threading.Thread(
        target=run_catalog_sync_scheduler,
        args=(sync_stop_event, catalog_sync_service),
        kwargs={
            "interval_seconds": catalog_sync_interval_seconds,
            "initial_delay_seconds": sync_initial_delay_seconds,
        },
        name="inventory-catalog-auto-sync",
        daemon=True,
    )

    server_started = time.monotonic()
    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(
            session,
            config_service,
            recognition_service,
            capture_service,
            export_directory,
            package_session_store=session_store,
            package_photos_root=photos_root,
            package_export_directory=package_export_directory,
            package_upload_store=package_upload_store,
            offline_package_importer=offline_package_importer,
            raw_event_store=raw_event_store,
            panel_storage_root=export_directory.parent,
            server_started_at_monotonic=server_started,
            catalog_sync_service=catalog_sync_service,
        ),
    )

    connectivity_thread.start()
    recognition_sync_thread.start()
    catalog_sync_thread.start()
    device_online_thread.start()

    print(
        f"Scanner local available at "
        f"http://{args.host}:{args.port}"
    )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        sync_stop_event.set()
        session.stop()
        server.server_close()
        connectivity_thread.join(timeout=2)
        recognition_sync_thread.join(timeout=2)
        catalog_sync_thread.join(timeout=2)


if __name__ == "__main__":
    main()
