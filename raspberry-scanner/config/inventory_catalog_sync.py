"""Automatic reconciliation of the local inventory catalog against Dinamic Gemini."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from config.coordination import CONFIG_CATALOG_LOCK
from config.inventory_catalog import (
    CatalogReconcileStats,
    InventoryCatalogDocument,
    InventoryCatalogRepository,
    catalog_entry_as_list_row,
    default_catalog_path,
    reconcile_client_inventories,
)
from config.inventory_context_sync import (
    InventoryContextBackendClient,
    InventoryContextSyncError,
)
from durable_io import fsync_directory
from panel_security import redact_secret


SYNC_STATE_SCHEMA_VERSION = 1


class InventoryCatalogSyncError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def default_catalog_sync_state_path() -> Path:
    raw = (os.environ.get("DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH") or "").strip()
    if raw:
        return Path(raw)
    return default_catalog_path().parent / "inventory-catalog-sync-state.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class CatalogSyncStateDocument:
    schema_version: int
    last_attempt_at: str | None
    last_success_at: str | None
    last_error_code: str | None
    last_error_message: str | None
    consecutive_failures: int
    backend_api_reachable: bool | None
    backend_api_checked_at: str | None
    provisional_pending_count: int
    clients_reconciled: list[str]

    @classmethod
    def empty(cls) -> CatalogSyncStateDocument:
        return cls(
            schema_version=SYNC_STATE_SCHEMA_VERSION,
            last_attempt_at=None,
            last_success_at=None,
            last_error_code=None,
            last_error_message=None,
            consecutive_failures=0,
            backend_api_reachable=None,
            backend_api_checked_at=None,
            provisional_pending_count=0,
            clients_reconciled=[],
        )

    @classmethod
    def from_dict(cls, data: Any) -> CatalogSyncStateDocument:
        if not isinstance(data, dict):
            return cls.empty()
        version = data.get("schema_version")
        if version not in {None, SYNC_STATE_SCHEMA_VERSION}:
            return cls.empty()
        clients_raw = data.get("clients_reconciled")
        clients = (
            [str(value).strip() for value in clients_raw if str(value).strip()]
            if isinstance(clients_raw, list)
            else []
        )
        return cls(
            schema_version=SYNC_STATE_SCHEMA_VERSION,
            last_attempt_at=_optional_str(data.get("last_attempt_at")),
            last_success_at=_optional_str(data.get("last_success_at")),
            last_error_code=_optional_str(data.get("last_error_code")),
            last_error_message=_optional_str(data.get("last_error_message")),
            consecutive_failures=int(data.get("consecutive_failures") or 0),
            backend_api_reachable=(
                bool(data["backend_api_reachable"])
                if "backend_api_reachable" in data
                else None
            ),
            backend_api_checked_at=_optional_str(data.get("backend_api_checked_at")),
            provisional_pending_count=int(data.get("provisional_pending_count") or 0),
            clients_reconciled=clients,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "last_attempt_at": self.last_attempt_at,
            "last_success_at": self.last_success_at,
            "last_error_code": self.last_error_code,
            "last_error_message": self.last_error_message,
            "consecutive_failures": self.consecutive_failures,
            "backend_api_reachable": self.backend_api_reachable,
            "backend_api_checked_at": self.backend_api_checked_at,
            "provisional_pending_count": self.provisional_pending_count,
            "clients_reconciled": sorted(set(self.clients_reconciled)),
        }


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class CatalogSyncStateRepository:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> CatalogSyncStateDocument:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return CatalogSyncStateDocument.empty()
        try:
            return CatalogSyncStateDocument.from_dict(json.loads(raw))
        except (OSError, json.JSONDecodeError):
            return CatalogSyncStateDocument.empty()

    def save(self, document: CatalogSyncStateDocument) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            document.as_dict(),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            dir=self._path.parent,
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self._path)
            fsync_directory(self._path.parent)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def _count_provisional(document: InventoryCatalogDocument) -> int:
    return sum(
        1
        for entry in document.inventories.values()
        if entry.status == "local_provisional" and entry.selectable
    )


def collect_protected_inventory_ids(
    *,
    capture_snapshot: Callable[[], dict[str, object]] | None = None,
    frozen_inventory_id: Callable[[], str | None] | None = None,
    session_store_root: Path | None = None,
    selection_inventory_id: Callable[[], str | None] | None = None,
) -> frozenset[str]:
    protected: set[str] = set()
    if capture_snapshot is not None:
        snap = capture_snapshot()
        inv = snap.get("inventory_id")
        if isinstance(inv, str) and inv.strip():
            protected.add(inv.strip())
        state = str(snap.get("state") or "")
        if state == "ACTIVE" and isinstance(inv, str) and inv.strip():
            protected.add(inv.strip())
    if frozen_inventory_id is not None:
        frozen = frozen_inventory_id()
        if frozen:
            protected.add(frozen.strip())
    if selection_inventory_id is not None:
        selected = selection_inventory_id()
        if selected:
            protected.add(selected.strip())
    if session_store_root is not None and session_store_root.is_dir():
        for path in session_store_root.glob("*.json"):
            if path.name in {"_active.json", "recoverable-session.json"}:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            inv = data.get("inventory_id")
            if isinstance(inv, str) and inv.strip():
                protected.add(inv.strip())
    return frozenset(protected)


class InventoryCatalogSyncService:
    def __init__(
        self,
        *,
        catalog_repository: InventoryCatalogRepository,
        state_repository: CatalogSyncStateRepository,
        client_ids_provider: Callable[[], tuple[str, ...]],
        protected_inventory_ids_provider: Callable[[], frozenset[str]],
        credentials_provider: Callable[[], tuple[str, str] | None],
        timeout_seconds: float | None = None,
    ) -> None:
        self._catalog_repository = catalog_repository
        self._state_repository = state_repository
        self._client_ids_provider = client_ids_provider
        self._protected_inventory_ids_provider = protected_inventory_ids_provider
        self._credentials_provider = credentials_provider
        self._timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._last_backoff_skip_logged_at = 0.0
        self._previous_backend_reachable: bool | None = None

    def status(self) -> dict[str, object]:
        with self._lock:
            state = self._state_repository.load()
            try:
                catalog = self._catalog_repository.load()
                provisional = _count_provisional(catalog)
            except Exception:
                provisional = state.provisional_pending_count
            return {
                "catalog_sync_configured": self._credentials_provider() is not None,
                "catalog_last_attempt_at": state.last_attempt_at,
                "catalog_last_success_at": state.last_success_at,
                "catalog_last_error_code": state.last_error_code,
                "catalog_last_error_message": state.last_error_message,
                "catalog_consecutive_failures": state.consecutive_failures,
                "catalog_backend_api_reachable": state.backend_api_reachable,
                "catalog_backend_api_checked_at": state.backend_api_checked_at,
                "catalog_provisional_pending_count": provisional,
                "catalog_clients_reconciled": list(state.clients_reconciled),
            }

    def sync(self, *, trigger: str = "manual", force: bool = False) -> dict[str, object]:
        attempted_at = _utc_now_iso()
        credentials = self._credentials_provider()
        if credentials is None:
            return self._finalize_attempt(
                attempted_at=attempted_at,
                success=False,
                error_code="INVENTORY_CATALOG_SYNC_NOT_CONFIGURED",
                error_message="DINAMIC_BACKEND_URL and DINAMIC_DEVICE_TOKEN are required",
                trigger=trigger,
            )

        if not force and self._in_backoff():
            now = time.monotonic()
            if now - self._last_backoff_skip_logged_at > 60.0:
                self._last_backoff_skip_logged_at = now
            with self._lock:
                return {
                    **self.status(),
                    "catalog_sync_skipped": True,
                    "catalog_sync_skip_reason": "backoff",
                    "catalog_sync_trigger": trigger,
                }

        if not self._sync_lock.acquire(blocking=False):
            with self._lock:
                return {
                    **self.status(),
                    "catalog_sync_skipped": True,
                    "catalog_sync_skip_reason": "in_flight",
                    "catalog_sync_trigger": trigger,
                }

        try:
            base_url, device_token = credentials
            timeout = self._timeout_seconds
            if timeout is None:
                timeout = float(os.environ.get("DINAMIC_INVENTORY_CATALOG_SYNC_TIMEOUT_SEC", "30"))
            client = InventoryContextBackendClient(
                base_url,
                device_token,
                timeout_seconds=max(1.0, timeout),
            )
            api_reachable = False
            api_checked_at = _utc_now_iso()
            try:
                client.probe_backend_api()
                api_reachable = True
            except InventoryContextSyncError as exc:
                return self._finalize_attempt(
                    attempted_at=attempted_at,
                    success=False,
                    error_code=exc.code or "INVENTORY_CATALOG_BACKEND_UNAVAILABLE",
                    error_message=redact_secret(str(exc)),
                    trigger=trigger,
                    backend_api_reachable=False,
                    backend_api_checked_at=api_checked_at,
                )

            client_ids = self._client_ids_provider()
            protected = self._protected_inventory_ids_provider()
            remote_by_client: dict[str, InventoryListFetchResult] = {}

            for client_id in client_ids:
                try:
                    fetch = client.fetch_inventories_for_client(client_id=client_id)
                except InventoryContextSyncError as exc:
                    if exc.code in {
                        "INVENTORY_CONTEXT_AUTH_FAILED",
                        "INVENTORY_CONTEXT_FORBIDDEN",
                    }:
                        return self._finalize_attempt(
                            attempted_at=attempted_at,
                            success=False,
                            error_code=exc.code,
                            error_message=redact_secret(str(exc)),
                            trigger=trigger,
                            backend_api_reachable=api_reachable,
                            backend_api_checked_at=api_checked_at,
                        )
                    continue
                remote_by_client[client_id] = fetch

            aggregate = CatalogReconcileStats()
            reconciled_clients: list[str] = []
            with CONFIG_CATALOG_LOCK:
                document = self._catalog_repository.load()
                for client_id, fetch in remote_by_client.items():
                    if not fetch.complete:
                        continue
                    document, stats = reconcile_client_inventories(
                        document,
                        client_id=client_id,
                        remote_items=fetch.items,
                        protected_inventory_ids=protected,
                    )
                    aggregate = CatalogReconcileStats(
                        inventories_added=aggregate.inventories_added + stats.inventories_added,
                        inventories_updated=aggregate.inventories_updated + stats.inventories_updated,
                        inventories_retired_from_selection=(
                            aggregate.inventories_retired_from_selection
                            + stats.inventories_retired_from_selection
                        ),
                        inventories_reactivated=aggregate.inventories_reactivated
                        + stats.inventories_reactivated,
                    )
                    reconciled_clients.append(client_id)
                self._catalog_repository.save(document)

            return self._finalize_attempt(
                attempted_at=attempted_at,
                success=True,
                error_code=None,
                error_message=None,
                trigger=trigger,
                backend_api_reachable=api_reachable,
                backend_api_checked_at=api_checked_at,
                reconciled_clients=reconciled_clients,
                reconcile_stats=aggregate,
                provisional_pending=_count_provisional(document),
            )
        except Exception as exc:
            return self._finalize_attempt(
                attempted_at=attempted_at,
                success=False,
                error_code="INVENTORY_CATALOG_SYNC_FAILED",
                error_message=redact_secret(f"{type(exc).__name__}: {exc}"),
                trigger=trigger,
            )
        finally:
            self._sync_lock.release()

    def note_backend_reachability_transition(self, *, reachable: bool) -> bool:
        """Return True when connectivity just recovered and a sync should run."""
        previous = self._previous_backend_reachable
        self._previous_backend_reachable = reachable
        return reachable and previous is False

    def _in_backoff(self) -> bool:
        state = self._state_repository.load()
        failures = max(0, state.consecutive_failures)
        if failures < 1:
            return False
        if state.last_attempt_at is None:
            return False
        try:
            last = datetime.fromisoformat(state.last_attempt_at.replace("Z", "+00:00"))
        except ValueError:
            return False
        base = max(30, int(os.environ.get("DINAMIC_INVENTORY_CATALOG_SYNC_BACKOFF_BASE_SEC", "60")))
        max_wait = max(base, int(os.environ.get("DINAMIC_INVENTORY_CATALOG_SYNC_BACKOFF_MAX_SEC", "1800")))
        delay = min(max_wait, base * (2 ** min(failures - 1, 6)))
        elapsed = (datetime.now(timezone.utc) - last).total_seconds()
        return elapsed < delay

    def _finalize_attempt(
        self,
        *,
        attempted_at: str,
        success: bool,
        error_code: str | None,
        error_message: str | None,
        trigger: str,
        backend_api_reachable: bool | None = None,
        backend_api_checked_at: str | None = None,
        reconciled_clients: list[str] | None = None,
        reconcile_stats: CatalogReconcileStats | None = None,
        provisional_pending: int | None = None,
    ) -> dict[str, object]:
        state = self._state_repository.load()
        failures = 0 if success else state.consecutive_failures + 1
        updated = CatalogSyncStateDocument(
            schema_version=SYNC_STATE_SCHEMA_VERSION,
            last_attempt_at=attempted_at,
            last_success_at=attempted_at if success else state.last_success_at,
            last_error_code=None if success else error_code,
            last_error_message=None if success else error_message,
            consecutive_failures=failures,
            backend_api_reachable=(
                backend_api_reachable
                if backend_api_reachable is not None
                else state.backend_api_reachable
            ),
            backend_api_checked_at=backend_api_checked_at or state.backend_api_checked_at,
            provisional_pending_count=(
                provisional_pending
                if provisional_pending is not None
                else state.provisional_pending_count
            ),
            clients_reconciled=reconciled_clients or ([] if not success else state.clients_reconciled),
        )
        self._state_repository.save(updated)
        payload: dict[str, object] = {
            **self.status(),
            "catalog_sync_ok": success,
            "catalog_sync_trigger": trigger,
        }
        if reconcile_stats is not None:
            payload["catalog_reconcile_stats"] = {
                "inventories_added": reconcile_stats.inventories_added,
                "inventories_updated": reconcile_stats.inventories_updated,
                "inventories_retired_from_selection": (
                    reconcile_stats.inventories_retired_from_selection
                ),
                "inventories_reactivated": reconcile_stats.inventories_reactivated,
            }
        if not success and error_code:
            payload["catalog_sync_error"] = error_code
        return payload


def catalog_inventory_list_rows(
    client_id: str,
    repository: InventoryCatalogRepository,
    *,
    include_retired: bool = True,
) -> list[dict[str, str | None]]:
    document = repository.load()
    wanted = (client_id or "").strip()
    rows = [
        catalog_entry_as_list_row(entry)
        for entry in document.inventories.values()
        if entry.client_id == wanted
        and (include_retired or entry.selectable)
    ]
    return sorted(rows, key=lambda row: (row.get("name") or row.get("id") or "").casefold())