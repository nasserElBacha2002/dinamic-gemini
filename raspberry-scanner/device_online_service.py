"""Heartbeat + remote package transfer polling (DIN-757)."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

from capture_session_store import CaptureSessionStore
from device_catalog_publisher import build_device_catalog_payload
from inventory_backend_client import InventoryBackendClientError
from package_upload_store import PackageUploadStore
from raspberry_online_client import RaspberryOnlineClient, raspberry_online_client_from_environment
from session_package_upload import (
    device_id_from_environment,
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
        catalog = build_device_catalog_payload(
            client_id=client_id,
            package_upload_store=self._package_upload_store,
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
            if not transfer_id or not session_id:
                failed += 1
                continue
            if self._execute_transfer(online, transfer_id=transfer_id, session_id=session_id):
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
            zip_bytes = export_outcome.zip_path.read_bytes()
            file_name = export_outcome.zip_path.name
            try:
                online.preview_remote_transfer(
                    transfer_id=transfer_id,
                    zip_bytes=zip_bytes,
                    file_name=file_name,
                )
            except InventoryBackendClientError as exc:
                LOGGER.warning("remote transfer %s upload failed: %s", transfer_id, exc)
                return False
            return True


def run_device_online_worker(
    stop_event: threading.Event,
    service: DeviceOnlineService,
    *,
    interval_seconds: int,
    initial_delay_seconds: int = 5,
) -> None:
    heartbeat_interval = max(
        30,
        int(os.environ.get("DINAMIC_RASPBERRY_HEARTBEAT_INTERVAL_SECONDS", str(interval_seconds))),
    )
    transfer_interval = max(
        15,
        int(os.environ.get("DINAMIC_RASPBERRY_REMOTE_TRANSFER_POLL_SECONDS", "30")),
    )
    if initial_delay_seconds > 0:
        stop_event.wait(initial_delay_seconds)
    last_heartbeat = 0.0
    last_transfer = 0.0
    while not stop_event.is_set():
        now = time.monotonic()
        if now - last_heartbeat >= heartbeat_interval:
            service.send_heartbeat()
            last_heartbeat = now
        if now - last_transfer >= transfer_interval:
            service.process_pending_remote_transfers()
            last_transfer = now
        stop_event.wait(1)