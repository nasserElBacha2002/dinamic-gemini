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
    InventoryListFetchResult,
    validate_inventory_list_fetch,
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


def _iso_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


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
    last_outcome: str | None
    last_client_results: list[dict[str, object]]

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
            last_outcome=None,
            last_client_results=[],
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
        raw_client_results = data.get("last_client_results")
        client_results: list[dict[str, object]] = []
        if isinstance(raw_client_results, list):
            for row in raw_client_results:
                if isinstance(row, dict):
                    client_results.append(dict(row))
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
            last_outcome=_optional_str(data.get("last_outcome")),
            last_client_results=client_results,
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
            "last_outcome": self.last_outcome,
            "last_client_results": self.last_client_results,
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


def collect_retirement_exempt_inventory_ids(
    *,
    capture_snapshot: Callable[[], dict[str, object]] | None = None,
    frozen_inventory_id: Callable[[], str | None] | None = None,
) -> frozenset[str]:
    """Inventories that must not be retired from selection during active/frozen capture."""
    protected: set[str] = set()
    if capture_snapshot is not None:
        snap = capture_snapshot()
        state = str(snap.get("state") or "")
        inv = snap.get("inventory_id")
        if state == "ACTIVE" and isinstance(inv, str) and inv.strip():
            protected.add(inv.strip())
    if frozen_inventory_id is not None:
        frozen = frozen_inventory_id()
        if frozen:
            protected.add(frozen.strip())
    return frozenset(protected)


# Backwards-compatible alias for tests and older imports.
collect_protected_inventory_ids = collect_retirement_exempt_inventory_ids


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
        recognition_snapshot_ready_provider: Callable[[], bool] | None = None,
    ) -> None:
        self._catalog_repository = catalog_repository
        self._state_repository = state_repository
        self._client_ids_provider = client_ids_provider
        self._protected_inventory_ids_provider = protected_inventory_ids_provider
        self._credentials_provider = credentials_provider
        self._recognition_snapshot_ready_provider = recognition_snapshot_ready_provider
        self._timeout_seconds = timeout_seconds
        self._sync_lock = threading.Lock()
        self._state_persist_lock = threading.Lock()
        self._reachability_lock = threading.Lock()
        self._last_backoff_skip_logged_at = 0.0
        self._backend_reachable_memory: bool | None = None

    def _recognition_snapshot_ready(self) -> bool:
        if self._recognition_snapshot_ready_provider is None:
            return True
        return self._recognition_snapshot_ready_provider()

    def _mutate_persisted_state(
        self,
        mutator: Callable[[CatalogSyncStateDocument], CatalogSyncStateDocument],
    ) -> CatalogSyncStateDocument:
        with self._state_persist_lock:
            current = self._state_repository.load()
            updated = mutator(current)
            if updated is not current:
                self._state_repository.save(updated)
            return updated

    def _compose_status(self, *, in_flight: bool | None = None) -> dict[str, object]:
        state = self._state_repository.load()
        try:
            catalog = self._catalog_repository.load()
            provisional = _count_provisional(catalog)
        except Exception:
            provisional = state.provisional_pending_count
        sync_in_flight = in_flight if in_flight is not None else self._sync_lock.locked()
        in_backoff = self._in_backoff(state)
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
            "catalog_last_outcome": state.last_outcome,
            "catalog_last_client_results": list(state.last_client_results),
            "catalog_sync_in_flight": sync_in_flight,
            "catalog_sync_in_backoff": in_backoff,
        }

    def status(self) -> dict[str, object]:
        return self._compose_status()

    def sync(self, *, trigger: str = "manual", force: bool = False) -> dict[str, object]:
        attempted_at = _utc_now_iso()
        credentials = self._credentials_provider()
        if credentials is None:
            return self._finalize_attempt(
                attempted_at=attempted_at,
                outcome="failed",
                error_code="INVENTORY_CATALOG_SYNC_NOT_CONFIGURED",
                error_message="DINAMIC_BACKEND_URL and DINAMIC_DEVICE_TOKEN are required",
                trigger=trigger,
            )

        if not force and self._in_backoff():
            now = time.monotonic()
            if now - self._last_backoff_skip_logged_at > 60.0:
                self._last_backoff_skip_logged_at = now
            return {
                **self._compose_status(),
                "catalog_sync_skipped": True,
                "catalog_sync_skip_reason": "backoff",
                "catalog_sync_trigger": trigger,
                "catalog_sync_ok": False,
            }

        if not self._sync_lock.acquire(blocking=False):
            return {
                **self._compose_status(in_flight=True),
                "catalog_sync_skipped": True,
                "catalog_sync_skip_reason": "in_flight",
                "catalog_sync_trigger": trigger,
                "catalog_sync_ok": False,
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
                    outcome="failed",
                    error_code=exc.code or "INVENTORY_CATALOG_BACKEND_UNAVAILABLE",
                    error_message=redact_secret(str(exc)),
                    trigger=trigger,
                    backend_api_reachable=False,
                    backend_api_checked_at=api_checked_at,
                )

            if not self._recognition_snapshot_ready():
                return self._finalize_attempt(
                    attempted_at=attempted_at,
                    outcome="deferred",
                    error_code="INVENTORY_CATALOG_RECOGNITION_SNAPSHOT_PENDING",
                    error_message="recognition snapshot not loaded yet",
                    trigger=trigger,
                    backend_api_reachable=api_reachable,
                    backend_api_checked_at=api_checked_at,
                )

            client_ids = self._client_ids_provider()
            protected = self._protected_inventory_ids_provider()
            remote_by_client: dict[str, InventoryListFetchResult] = {}
            client_results: list[dict[str, object]] = []

            for client_id in client_ids:
                try:
                    fetch = client.fetch_inventories_for_client(client_id=client_id)
                    fetch = validate_inventory_list_fetch(client_id=client_id, fetch=fetch)
                except InventoryContextSyncError as exc:
                    if exc.code in {
                        "INVENTORY_CONTEXT_AUTH_FAILED",
                        "INVENTORY_CONTEXT_FORBIDDEN",
                    }:
                        return self._finalize_attempt(
                            attempted_at=attempted_at,
                            outcome="failed",
                            error_code=exc.code,
                            error_message=redact_secret(str(exc)),
                            trigger=trigger,
                            backend_api_reachable=api_reachable,
                            backend_api_checked_at=api_checked_at,
                            client_results=[
                                {
                                    "client_id": client_id,
                                    "outcome": "auth_failed",
                                    "error_code": exc.code,
                                }
                            ],
                        )
                    client_results.append(
                        {
                            "client_id": client_id,
                            "outcome": "fetch_failed",
                            "error_code": exc.code or "INVENTORY_CONTEXT_SYNC_FAILED",
                        }
                    )
                    continue
                if not fetch.complete:
                    client_results.append(
                        {"client_id": client_id, "outcome": "incomplete_list"}
                    )
                    continue
                remote_by_client[client_id] = fetch
                client_results.append(
                    {
                        "client_id": client_id,
                        "outcome": "reconciled",
                        "inventory_count": len(fetch.items),
                    }
                )

            if client_ids and not remote_by_client:
                return self._finalize_attempt(
                    attempted_at=attempted_at,
                    outcome="failed",
                    error_code="INVENTORY_CATALOG_NO_CLIENT_RECONCILED",
                    error_message="no client inventory list could be reconciled",
                    trigger=trigger,
                    backend_api_reachable=api_reachable,
                    backend_api_checked_at=api_checked_at,
                    client_results=client_results,
                )

            aggregate = CatalogReconcileStats()
            reconciled_clients: list[str] = []
            document = InventoryCatalogDocument.empty()
            with CONFIG_CATALOG_LOCK:
                document = self._catalog_repository.load()
                for client_id, fetch in remote_by_client.items():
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
                if remote_by_client:
                    self._catalog_repository.save(document)

            partial = bool(client_ids) and len(reconciled_clients) < len(client_ids)
            outcome = "partial" if partial else "success"
            return self._finalize_attempt(
                attempted_at=attempted_at,
                outcome=outcome,
                error_code=(
                    "INVENTORY_CATALOG_PARTIAL_SYNC" if partial else None
                ),
                error_message=(
                    "one or more clients could not be reconciled"
                    if partial
                    else None
                ),
                trigger=trigger,
                backend_api_reachable=api_reachable,
                backend_api_checked_at=api_checked_at,
                reconciled_clients=reconciled_clients,
                reconcile_stats=aggregate,
                provisional_pending=_count_provisional(document),
                client_results=client_results,
            )
        except Exception as exc:
            return self._finalize_attempt(
                attempted_at=attempted_at,
                outcome="failed",
                error_code="INVENTORY_CATALOG_SYNC_FAILED",
                error_message=redact_secret(f"{type(exc).__name__}: {exc}"),
                trigger=trigger,
            )
        finally:
            self._sync_lock.release()

    def record_backend_probe(
        self,
        *,
        reachable: bool | None,
        checked_at: str | None = None,
    ) -> bool:
        """Persist reachability; return True when an offline→online transition occurs."""
        probe_at = checked_at or _utc_now_iso()
        applied = False
        transitioned_online = False

        def mutator(state: CatalogSyncStateDocument) -> CatalogSyncStateDocument:
            nonlocal applied
            existing = _iso_timestamp(state.backend_api_checked_at)
            incoming = _iso_timestamp(probe_at)
            if existing and incoming and incoming < existing:
                return state
            applied = True
            return CatalogSyncStateDocument(
                schema_version=state.schema_version,
                last_attempt_at=state.last_attempt_at,
                last_success_at=state.last_success_at,
                last_error_code=state.last_error_code,
                last_error_message=state.last_error_message,
                consecutive_failures=state.consecutive_failures,
                backend_api_reachable=reachable,
                backend_api_checked_at=probe_at,
                provisional_pending_count=state.provisional_pending_count,
                clients_reconciled=list(state.clients_reconciled),
                last_outcome=state.last_outcome,
                last_client_results=list(state.last_client_results),
            )

        self._mutate_persisted_state(mutator)
        if not applied:
            return False
        with self._reachability_lock:
            previous = self._backend_reachable_memory
            self._backend_reachable_memory = reachable
            transitioned_online = reachable is True and previous is False
        return transitioned_online

    def note_backend_reachability_transition(self, *, reachable: bool) -> bool:
        return self.record_backend_probe(reachable=reachable)

    def _in_backoff(self, state: CatalogSyncStateDocument | None = None) -> bool:
        state = state or self._state_repository.load()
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
        outcome: str,
        error_code: str | None,
        error_message: str | None,
        trigger: str,
        backend_api_reachable: bool | None = None,
        backend_api_checked_at: str | None = None,
        reconciled_clients: list[str] | None = None,
        reconcile_stats: CatalogReconcileStats | None = None,
        provisional_pending: int | None = None,
        client_results: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        full_success = outcome == "success"
        deferred = outcome == "deferred"

        def mutator(state: CatalogSyncStateDocument) -> CatalogSyncStateDocument:
            if full_success:
                failures = 0
            elif deferred:
                failures = state.consecutive_failures
            else:
                failures = state.consecutive_failures + 1
            next_backend_reachable = state.backend_api_reachable
            next_backend_checked = state.backend_api_checked_at
            if backend_api_checked_at:
                existing = _iso_timestamp(state.backend_api_checked_at)
                incoming = _iso_timestamp(backend_api_checked_at)
                if incoming is not None and (existing is None or incoming >= existing):
                    next_backend_checked = backend_api_checked_at
                    if backend_api_reachable is not None:
                        next_backend_reachable = backend_api_reachable
            return CatalogSyncStateDocument(
                schema_version=SYNC_STATE_SCHEMA_VERSION,
                last_attempt_at=attempted_at,
                last_success_at=attempted_at if full_success else state.last_success_at,
                last_error_code=None if full_success else error_code,
                last_error_message=None if full_success else error_message,
                consecutive_failures=failures,
                backend_api_reachable=next_backend_reachable,
                backend_api_checked_at=next_backend_checked,
                provisional_pending_count=(
                    provisional_pending
                    if provisional_pending is not None
                    else state.provisional_pending_count
                ),
                clients_reconciled=(
                    reconciled_clients
                    if full_success and reconciled_clients is not None
                    else state.clients_reconciled
                ),
                last_outcome=outcome,
                last_client_results=client_results or state.last_client_results,
            )

        self._mutate_persisted_state(mutator)
        payload: dict[str, object] = {
            **self._compose_status(),
            "catalog_sync_ok": full_success,
            "catalog_sync_partial": outcome == "partial",
            "catalog_sync_deferred": deferred,
            "catalog_sync_outcome": outcome,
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
        if client_results is not None:
            payload["catalog_client_results"] = client_results
        if not full_success and error_code:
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