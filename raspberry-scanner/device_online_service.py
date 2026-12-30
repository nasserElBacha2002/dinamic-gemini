"""Heartbeat + remote package transfer polling (DIN-757)."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from capture_session_store import CaptureSessionStore
from device_catalog_publisher import build_device_catalog_payload
from inventory_backend_client import InventoryBackendClientError
from package_upload_store import PackageUploadStore
from raspberry_online_client import (
    RaspberryOnlineClient,
    raspberry_online_client_from_environment,
)
from session_package_upload import (
    ensure_session_package_exported,
    export_context_for_session,
    package_export_directory_from_environment,
)

LOGGER = logging.getLogger(__name__)


def _software_version_from_environment() -> str | None:
    return (os.environ.get("DINAMIC_SOFTWARE_VERSION") or "").strip() or None


def _client_id_from_environment() -> str | None:
    return (os.environ.get("DINAMIC_CLIENT_ID") or "").strip() or None


class DeviceOnlineService:
    def __init__(
        self,
        *,
        session_store: CaptureSessionStore,
        package_upload_store: PackageUploadStore,
        export_directory: Path,
        photos_root: Path,
        client_id_provider: Callable[[], str | None] | None = None,
        online_client_factory: Callable[[], RaspberryOnlineClient] | None = None,
    ) -> None:
        self._session_store = session_store
        self._package_upload_store = package_upload_store
        self._export_directory = export_directory
        self._photos_root = photos_root
        self._package_export_directory = package_export_directory_from_environment(export_directory)
        self._client_id_provider = client_id_provider or _client_id_from_environment
        self._online_client_factory = online_client_factory or (
            lambda: RaspberryOnlineClient(raspberry_online_client_from_environment())
        )
        self._lock = threading.Lock()

    def send_heartbeat(self) -> dict[str, str]:
        client_id = (self._client_id_provider() or "").strip()
        if not client_id:
            return {"outcome": "skipped", "reason": "DINAMIC_CLIENT_ID not configured"}
        try:
            online = self._online_client_factory()
        except InventoryBackendClientError as exc:
            return {"outcome": "skipped", "reason": exc.code}
        def session_client_id(session_id: str) -> str | None:
            session = self._session_store.load_session(session_id)
            if session is None:
                return None
            selection = getattr(session, "selection", None) or {}
            value = selection.get("client_id") if isinstance(selection, dict) else None
            return str(value).strip() if value else None

        catalog = build_device_catalog_payload(
            client_id=client_id,
            package_upload_store=self._package_upload_store,
            capture_session_client_id=session_client_id,
        )
        try:
            online.post_heartbeat(
                software_version=_software_version_from_environment(),
                catalog=catalog,
            )
        except InventoryBackendClientError as exc:
            LOGGER.warning("device heartbeat failed: %s", exc)
            return {"outcome": "failed", "reason": exc.code}
        return {"outcome": "success"}

    def process_pending_remote_transfers(self) -> dict[str, int]:
        try:
            online = self._online_client_factory()
        except InventoryBackendClientError:
            return {"processed": 0, "failed": 0, "skipped": 1}
        try:
            pending = online.list_pending_transfers()
        except InventoryBackendClientError as exc:
            LOGGER.warning("remote transfer poll failed: %s", exc)
            return {"processed": 0, "failed": 1, "skipped": 0}
        processed = 0
        failed = 0
        for item in pending:
            transfer_id = str(item.get("transfer_id") or "").strip()
            session_id = str(item.get("source_capture_session_id") or "").strip()
            export_id = str(item.get("source_export_id") or "").strip()
            if not transfer_id or not session_id or not export_id:
                failed += 1
                continue
            if self._execute_transfer(
                online,
                transfer_id=transfer_id,
                session_id=session_id,
                expected_export_id=export_id,
                expected_source_inventory_id=str(item.get("source_inventory_id") or "").strip()
                or None,
                transfer_item=item,
            ):
                processed += 1
            else:
                failed += 1
        return {"processed": processed, "failed": failed, "skipped": 0}

    def _execute_transfer(
        self,
        online: RaspberryOnlineClient,
        *,
        transfer_id: str,
        session_id: str,
        expected_export_id: str,
        expected_source_inventory_id: str | None,
        transfer_item: dict,
    ) -> bool:
        with self._lock:
            session = self._session_store.load_session(session_id)
            if session is None:
                LOGGER.warning("remote transfer %s: session %s missing", transfer_id, session_id)
                return False
            context = export_context_for_session(session)
            try:
                export_outcome = ensure_session_package_exported(
                    session_store=self._session_store,
                    photos_root=self._photos_root,
                    output_directory=self._package_export_directory,
                    capture_session_id=session_id,
                    context=context,
                    upload_store=self._package_upload_store,
                )
            except Exception as exc:
                LOGGER.warning("remote transfer %s export failed: %s", transfer_id, exc)
                return False
            if export_outcome.export_id != expected_export_id:
                LOGGER.warning(
                    "remote transfer %s: export id mismatch (expected %s got %s)",
                    transfer_id,
                    expected_export_id,
                    export_outcome.export_id,
                )
                return False
            if expected_source_inventory_id:
                context_inv = str(context.inventory_id or "").strip()
                if context_inv and context_inv != expected_source_inventory_id:
                    LOGGER.warning(
                        "remote transfer %s: inventory id mismatch (expected %s got %s)",
                        transfer_id,
                        expected_source_inventory_id,
                        context_inv,
                    )
                    return False
            if not self._validate_transfer_zip_identity(
                zip_path=export_outcome.zip_path,
                session_id=session_id,
                expected_export_id=expected_export_id,
                expected_source_inventory_id=expected_source_inventory_id,
                transfer_item=transfer_item,
            ):
                return False
            file_name = export_outcome.zip_path.name
            try:
                online.preview_remote_transfer(
                    transfer_id=transfer_id,
                    zip_path=export_outcome.zip_path,
                    file_name=file_name,
                )
            except InventoryBackendClientError as exc:
                LOGGER.warning("remote transfer %s upload failed: %s", transfer_id, exc)
                return False
            return True

    def _validate_transfer_zip_identity(
        self,
        *,
        zip_path: Path,
        session_id: str,
        expected_export_id: str,
        expected_source_inventory_id: str | None,
        transfer_item: dict,
    ) -> bool:
        record = self._package_upload_store.load(session_id)
        try:
            from src.application.services.local_inventory_package_parser import (
                LocalInventoryPackageError,
                LocalInventoryPackageTransferExpectations,
                validate_local_inventory_package_zip_identity,
            )
        except ImportError:
            LOGGER.warning("remote transfer zip validation unavailable (backend parser missing)")
            return False
        expected_pkg = transfer_item.get("expected_package_checksum_sha256")
        if expected_pkg is None and record is not None:
            expected_pkg = record.package_checksum_sha256
        expected_csv = transfer_item.get("expected_csv_checksum_sha256")
        if expected_csv is None and record is not None:
            expected_csv = record.csv_checksum_sha256
        expectations = LocalInventoryPackageTransferExpectations(
            export_id=expected_export_id,
            inventory_id=expected_source_inventory_id,
            capture_session_id=session_id,
            package_checksum_sha256=(
                str(expected_pkg).strip().lower() if expected_pkg else None
            ),
            csv_checksum_sha256=(
                str(expected_csv).strip().lower() if expected_csv else None
            ),
        )
        try:
            with zip_path.open("rb") as handle:
                validate_local_inventory_package_zip_identity(handle, expectations=expectations)
        except LocalInventoryPackageError as exc:
            LOGGER.warning("remote transfer zip identity rejected: %s", exc)
            return False
        except OSError as exc:
            LOGGER.warning("remote transfer zip read failed: %s", exc)
            return False
        return True


def _run_heartbeat_loop(
    stop_event: threading.Event,
    service: DeviceOnlineService,
    *,
    interval_seconds: int,
    initial_delay_seconds: int,
) -> None:
    heartbeat_interval = max(
        30,
        int(os.environ.get("DINAMIC_RASPBERRY_HEARTBEAT_INTERVAL_SECONDS", str(interval_seconds))),
    )
    backoff = 1.0
    if initial_delay_seconds > 0:
        stop_event.wait(initial_delay_seconds)
    next_tick = 0.0
    while not stop_event.is_set():
        now = time.monotonic()
        if now >= next_tick:
            try:
                outcome = service.send_heartbeat()
            except Exception:
                LOGGER.exception("device online heartbeat loop failed unexpectedly")
                outcome = {"outcome": "failed"}
            if outcome.get("outcome") == "success":
                backoff = 1.0
            else:
                backoff = min(backoff * 2, float(heartbeat_interval))
            next_tick = now + backoff if outcome.get("outcome") != "success" else now + heartbeat_interval
        stop_event.wait(1)


def _run_transfer_loop(
    stop_event: threading.Event,
    service: DeviceOnlineService,
    *,
    initial_delay_seconds: int,
) -> None:
    transfer_interval = max(
        15,
        int(os.environ.get("DINAMIC_RASPBERRY_REMOTE_TRANSFER_POLL_SECONDS", "30")),
    )
    backoff = 1.0
    if initial_delay_seconds > 0:
        stop_event.wait(initial_delay_seconds)
    next_tick = 0.0
    while not stop_event.is_set():
        now = time.monotonic()
        if now >= next_tick:
            try:
                stats = service.process_pending_remote_transfers()
            except Exception:
                LOGGER.exception("device online transfer loop failed unexpectedly")
                stats = {"processed": 0, "failed": 1, "skipped": 0}
            if stats.get("failed", 0) and not stats.get("processed", 0):
                backoff = min(backoff * 2, float(transfer_interval))
            else:
                backoff = 1.0
            next_tick = now + (backoff if stats.get("failed", 0) else transfer_interval)
        stop_event.wait(1)


def run_device_online_worker(
    stop_event: threading.Event,
    service: DeviceOnlineService,
    *,
    interval_seconds: int,
    initial_delay_seconds: int = 5,
) -> None:
    workers_started = getattr(run_device_online_worker, "_workers_started", False)
    if workers_started:
        LOGGER.warning("device online worker already running; skip duplicate start")
        return
    run_device_online_worker._workers_started = True  # type: ignore[attr-defined]
    heartbeat_thread = threading.Thread(
        target=_run_heartbeat_loop,
        args=(stop_event, service),
        kwargs={"interval_seconds": interval_seconds, "initial_delay_seconds": initial_delay_seconds},
        name="raspberry-online-heartbeat",
        daemon=True,
    )
    transfer_thread = threading.Thread(
        target=_run_transfer_loop,
        args=(stop_event, service),
        kwargs={"initial_delay_seconds": initial_delay_seconds},
        name="raspberry-online-transfers",
        daemon=True,
    )
    heartbeat_thread.start()
    transfer_thread.start()
    stop_event.wait()