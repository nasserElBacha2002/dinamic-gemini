"""DIN-756 — inventory catalog reconciliation and automatic backend sync."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.inventory_catalog import (
    InventoryCatalogDocument,
    InventoryCatalogEntry,
    InventoryCatalogRepository,
    merge_inventory_list_items,
    reconcile_client_inventories,
)
from config.coordination import CONFIG_CATALOG_LOCK
from config.inventory_catalog_sync import (
    CatalogSyncStateRepository,
    InventoryCatalogSyncService,
    _count_provisional,
    collect_retirement_exempt_inventory_ids,
    default_catalog_sync_state_path,
)
from config.inventory_context_sync import (
    InventoryContextSyncError,
    InventoryListEntry,
    InventoryListFetchResult,
)


class Din756ReconcileTests(unittest.TestCase):
    def test_adds_remote_inventory(self) -> None:
        document = InventoryCatalogDocument.empty()
        remote = (
            InventoryListEntry("inv-new", "Nuevo", "client-a", "draft"),
        )
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=remote,
            protected_inventory_ids=frozenset(),
        )
        self.assertEqual(stats.inventories_added, 1)
        self.assertIn("inv-new", merged.inventories)
        self.assertTrue(merged.inventories["inv-new"].selectable)

    def test_updates_existing_metadata(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "inv-1": InventoryCatalogEntry(
                    inventory_id="inv-1",
                    name="Old",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={},
        )
        remote = (InventoryListEntry("inv-1", "Renamed", "client-a", "in_progress"),)
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=remote,
            protected_inventory_ids=frozenset(),
        )
        self.assertEqual(stats.inventories_updated, 1)
        self.assertEqual(merged.inventories["inv-1"].name, "Renamed")
        self.assertEqual(merged.inventories["inv-1"].status, "in_progress")

    def test_retires_missing_non_provisional(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "gone": InventoryCatalogEntry(
                    inventory_id="gone",
                    name="Gone",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={"gone": None},  # type: ignore[arg-type]
        )
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories=document.inventories,
            contexts={},
        )
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=(),
            protected_inventory_ids=frozenset(),
        )
        self.assertEqual(stats.inventories_retired_from_selection, 1)
        self.assertIn("gone", merged.inventories)
        self.assertFalse(merged.inventories["gone"].selectable)

    def test_keeps_provisional_not_on_server(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "prov": InventoryCatalogEntry(
                    inventory_id="prov",
                    name="Local",
                    client_id="client-a",
                    status="local_provisional",
                )
            },
            contexts={},
        )
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=(),
            protected_inventory_ids=frozenset(),
        )
        self.assertEqual(stats.inventories_retired_from_selection, 0)
        self.assertTrue(merged.inventories["prov"].selectable)

    def test_protected_inventory_not_retired(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "active": InventoryCatalogEntry(
                    inventory_id="active",
                    name="Active",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={},
        )
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=(),
            protected_inventory_ids=frozenset({"active"}),
        )
        self.assertEqual(stats.inventories_retired_from_selection, 0)
        self.assertTrue(merged.inventories["active"].selectable)

    def test_client_isolation(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "b-only": InventoryCatalogEntry(
                    inventory_id="b-only",
                    name="B",
                    client_id="client-b",
                    status="imported",
                )
            },
            contexts={},
        )
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=(InventoryListEntry("a-1", "A", "client-a", "draft"),),
            protected_inventory_ids=frozenset(),
        )
        self.assertEqual(stats.inventories_added, 1)
        self.assertFalse(merged.inventories["b-only"].selectable is False)
        self.assertIn("a-1", merged.inventories)

    def test_merge_remote_authoritative_hides_retired_catalog_rows(self) -> None:
        merged = merge_inventory_list_items(
            catalog_items=[
                {
                    "id": "retired",
                    "name": "Retired",
                    "client_id": "client-a",
                    "status": "imported",
                    "selectable": False,
                },
                {
                    "id": "prov",
                    "name": "Prov",
                    "client_id": "client-a",
                    "status": "local_provisional",
                },
            ],
            remote_items=[
                {
                    "id": "remote",
                    "name": "Remote",
                    "client_id": "client-a",
                    "status": "draft",
                }
            ],
        )
        ids = {row["id"] for row in merged}
        self.assertIn("remote", ids)
        self.assertIn("prov", ids)
        self.assertNotIn("retired", ids)

    def test_merge_without_duplicates_for_same_id(self) -> None:
        merged = merge_inventory_list_items(
            catalog_items=[
                {
                    "id": "same",
                    "name": "Local name",
                    "client_id": "client-a",
                    "status": "local_provisional",
                }
            ],
            remote_items=[
                {
                    "id": "same",
                    "name": "Remote",
                    "client_id": "client-a",
                    "status": "draft",
                }
            ],
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["status"], "local_provisional")


    def test_provisional_graduates_when_backend_returns_same_id(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "prov-id": InventoryCatalogEntry(
                    inventory_id="prov-id",
                    name="Local label",
                    client_id="client-a",
                    status="local_provisional",
                )
            },
            contexts={},
        )
        remote = (
            InventoryListEntry("prov-id", "Server label", "client-a", "imported"),
        )
        merged, _stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=remote,
            protected_inventory_ids=frozenset(),
        )
        entry = merged.inventories["prov-id"]
        self.assertEqual(entry.status, "imported")
        self.assertEqual(entry.name, "Server label")
        self.assertEqual(_count_provisional(merged), 0)

    def test_same_name_different_ids_remain_distinct(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "local": InventoryCatalogEntry(
                    inventory_id="local",
                    name="Shared",
                    client_id="client-a",
                    status="local_provisional",
                )
            },
            contexts={},
        )
        remote = (InventoryListEntry("server", "Shared", "client-a", "draft"),)
        merged, _ = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=remote,
            protected_inventory_ids=frozenset(),
        )
        self.assertIn("local", merged.inventories)
        self.assertIn("server", merged.inventories)


class Din756CatalogSyncServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_INVENTORY_CATALOG_PATH"] = str(self.root / "catalog.json")
        os.environ["DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH"] = str(
            self.root / "sync-state.json"
        )
        self.catalog_repo = InventoryCatalogRepository(self.root / "catalog.json")
        self.state_repo = CatalogSyncStateRepository(default_catalog_sync_state_path())

    def tearDown(self) -> None:
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_PATH", None)
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH", None)

    def _service(self) -> InventoryCatalogSyncService:
        return InventoryCatalogSyncService(
            catalog_repository=self.catalog_repo,
            state_repository=self.state_repo,
            client_ids_provider=lambda: ("client-a",),
            protected_inventory_ids_provider=lambda: frozenset(),
            credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
            timeout_seconds=2.0,
        )

    def test_all_clients_failed_is_not_success(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                raise InventoryContextSyncError(
                    "offline",
                    code="INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
                )

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = self._service().sync(trigger="manual", force=True)

        self.assertFalse(result["catalog_sync_ok"])
        state = self.state_repo.load()
        self.assertIsNone(state.last_success_at)

    def test_concurrent_sync_returns_without_deadlock(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        results: list[dict[str, object]] = []

        class SlowClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                entered.set()
                release.wait(timeout=2)
                return InventoryListFetchResult(items=(), complete=True)

        fake = SlowClient()
        service = self._service()

        def run_sync() -> None:
            with patch(
                "config.inventory_catalog_sync.InventoryContextBackendClient",
                return_value=fake,
            ):
                results.append(service.sync(trigger="manual", force=True))

        first = threading.Thread(target=run_sync)
        first.start()
        self.assertTrue(entered.wait(timeout=2))
        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=fake,
        ):
            results.append(service.sync(trigger="manual", force=True))
        release.set()
        first.join(timeout=3)
        self.assertFalse(first.is_alive())
        self.assertEqual(len(results), 2)
        self.assertTrue(any(row.get("catalog_sync_skip_reason") == "in_flight" for row in results))

    def test_status_during_sync_is_available(self) -> None:
        service = self._service()
        hold = threading.Event()
        done = threading.Event()

        class BlockingClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                hold.set()
                done.wait(timeout=2)
                return InventoryListFetchResult(items=(), complete=True)

        def sync_worker() -> None:
            with patch(
                "config.inventory_catalog_sync.InventoryContextBackendClient",
                return_value=BlockingClient(),
            ):
                service.sync(trigger="manual", force=True)

        thread = threading.Thread(target=sync_worker)
        thread.start()
        self.assertTrue(hold.wait(timeout=2))
        status = service.status()
        self.assertTrue(status.get("catalog_sync_in_flight"))
        done.set()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())

    def test_auth_failure_does_not_purge_catalog(self) -> None:
        self.catalog_repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "keep": InventoryCatalogEntry(
                        inventory_id="keep",
                        name="Keep",
                        client_id="client-a",
                        status="imported",
                    )
                },
                contexts={},
            )
        )

        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                raise InventoryContextSyncError(
                    "forbidden",
                    code="INVENTORY_CONTEXT_FORBIDDEN",
                    http_status=403,
                )

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = self._service().sync(trigger="manual", force=True)

        self.assertFalse(result["catalog_sync_ok"])
        after = self.catalog_repo.load()
        self.assertIn("keep", after.inventories)
        self.assertTrue(after.inventories["keep"].selectable)

    def test_successful_sync_persists_retirement(self) -> None:
        self.catalog_repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "gone": InventoryCatalogEntry(
                        inventory_id="gone",
                        name="Gone",
                        client_id="client-a",
                        status="imported",
                    )
                },
                contexts={},
            )
        )

        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(items=(), complete=True)

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = self._service().sync(trigger="manual", force=True)

        self.assertTrue(result["catalog_sync_ok"])
        after = self.catalog_repo.load()
        self.assertFalse(after.inventories["gone"].selectable)

    def test_incomplete_pagination_skips_client_retirement(self) -> None:
        self.catalog_repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "stay": InventoryCatalogEntry(
                        inventory_id="stay",
                        name="Stay",
                        client_id="client-a",
                        status="imported",
                    )
                },
                contexts={},
            )
        )

        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(
                    items=(InventoryListEntry("remote", "R", "client-a", "draft"),),
                    complete=False,
                )

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            self._service().sync(trigger="manual", force=True)

        after = self.catalog_repo.load()
        self.assertTrue(after.inventories["stay"].selectable)

    def test_atomic_state_after_failed_save_does_not_corrupt_catalog(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "x": InventoryCatalogEntry(
                    inventory_id="x",
                    name="X",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={},
        )
        self.catalog_repo.save(document)
        before_bytes = self.catalog_repo.path.read_bytes()

        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(items=(), complete=True)

        original_save = InventoryCatalogRepository.save

        def boom_save(self, doc):  # type: ignore[no-untyped-def]
            raise OSError("simulated write failure")

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            with patch.object(InventoryCatalogRepository, "save", boom_save):
                result = self._service().sync(trigger="manual", force=True)

        self.assertFalse(result["catalog_sync_ok"])
        self.assertEqual(self.catalog_repo.path.read_bytes(), before_bytes)

    def test_concurrent_local_register_with_sync_lock(self) -> None:
        errors: list[Exception] = []

        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(items=(), complete=True)

        def register() -> None:
            try:
                with CONFIG_CATALOG_LOCK:
                    self.catalog_repo.register_local_inventory(
                        client_id="client-a",
                        name="Concurrent",
                    )
            except Exception as exc:
                errors.append(exc)

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            threads = [
                threading.Thread(target=register),
                threading.Thread(
                    target=lambda: self._service().sync(trigger="manual", force=True)
                ),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)

        self.assertFalse(errors)
        doc = self.catalog_repo.load()
        provisional = [
            entry
            for entry in doc.inventories.values()
            if entry.status == "local_provisional"
        ]
        self.assertGreaterEqual(len(provisional), 1)


class Din756ProtectedIdsTests(unittest.TestCase):
    def test_only_active_capture_is_retirement_exempt(self) -> None:
        protected = collect_retirement_exempt_inventory_ids(
            capture_snapshot=lambda: {"inventory_id": "inv-live", "state": "ACTIVE"},
        )
        self.assertEqual(protected, frozenset({"inv-live"}))

    def test_historical_sessions_do_not_block_retirement(self) -> None:
        document = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "gone": InventoryCatalogEntry(
                    inventory_id="gone",
                    name="Gone",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={},
        )
        merged, stats = reconcile_client_inventories(
            document,
            client_id="client-a",
            remote_items=(),
            protected_inventory_ids=frozenset(),
        )
        self.assertEqual(stats.inventories_retired_from_selection, 1)
        self.assertFalse(merged.inventories["gone"].selectable)


class Din756OfflineListTests(unittest.TestCase):
    def test_retired_hidden_from_operational_catalog_list(self) -> None:
        root = Path(tempfile.mkdtemp())
        repo = InventoryCatalogRepository(root / "catalog.json")
        repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "retired": InventoryCatalogEntry(
                        inventory_id="retired",
                        name="Retired",
                        client_id="client-a",
                        status="imported",
                        selectable=False,
                    ),
                    "active": InventoryCatalogEntry(
                        inventory_id="active",
                        name="Active",
                        client_id="client-a",
                        status="imported",
                        selectable=True,
                    ),
                },
                contexts={},
            )
        )
        from config.inventory_catalog_sync import catalog_inventory_list_rows

        rows = catalog_inventory_list_rows("client-a", repo, include_retired=False)
        ids = {row["id"] for row in rows}
        self.assertIn("active", ids)
        self.assertNotIn("retired", ids)


class Din756StrictListSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_INVENTORY_CATALOG_PATH"] = str(self.root / "catalog.json")
        os.environ["DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH"] = str(
            self.root / "sync-state.json"
        )
        self.catalog_repo = InventoryCatalogRepository(self.root / "catalog.json")
        self.catalog_repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "keep": InventoryCatalogEntry(
                        inventory_id="keep",
                        name="Keep",
                        client_id="client-a",
                        status="imported",
                        selectable=True,
                    )
                },
                contexts={},
            )
        )
        self.state_repo = CatalogSyncStateRepository(default_catalog_sync_state_path())

    def tearDown(self) -> None:
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_PATH", None)
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH", None)

    def _service(self) -> InventoryCatalogSyncService:
        return InventoryCatalogSyncService(
            catalog_repository=self.catalog_repo,
            state_repository=self.state_repo,
            client_ids_provider=lambda: ("client-a",),
            protected_inventory_ids_provider=lambda: frozenset(),
            credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
            timeout_seconds=2.0,
        )

    def test_malformed_remote_list_does_not_retire_catalog(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                raise InventoryContextSyncError(
                    "bad row",
                    code="INVENTORY_LIST_MALFORMED",
                )

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = self._service().sync(trigger="manual", force=True)

        self.assertFalse(result["catalog_sync_ok"])
        entry = self.catalog_repo.load().inventories["keep"]
        self.assertTrue(entry.selectable)

    def test_empty_authoritative_list_still_retires_missing(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(items=(), complete=True)

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = self._service().sync(trigger="manual", force=True)

        self.assertTrue(result["catalog_sync_ok"])
        self.assertFalse(self.catalog_repo.load().inventories["keep"].selectable)


class Din756StateConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_INVENTORY_CATALOG_PATH"] = str(self.root / "catalog.json")
        os.environ["DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH"] = str(
            self.root / "sync-state.json"
        )
        self.catalog_repo = InventoryCatalogRepository(self.root / "catalog.json")
        self.state_repo = CatalogSyncStateRepository(default_catalog_sync_state_path())

    def tearDown(self) -> None:
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_PATH", None)
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH", None)

    def _service(self) -> InventoryCatalogSyncService:
        return InventoryCatalogSyncService(
            catalog_repository=self.catalog_repo,
            state_repository=self.state_repo,
            client_ids_provider=lambda: ("client-a",),
            protected_inventory_ids_provider=lambda: frozenset(),
            credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
            timeout_seconds=2.0,
        )

    def test_stale_probe_does_not_overwrite_newer_connectivity(self) -> None:
        service = self._service()
        service.record_backend_probe(
            reachable=True,
            checked_at="2026-01-02T12:00:00Z",
        )
        service.record_backend_probe(
            reachable=False,
            checked_at="2026-01-01T12:00:00Z",
        )
        state = self.state_repo.load()
        self.assertTrue(state.backend_api_reachable)
        self.assertEqual(state.backend_api_checked_at, "2026-01-02T12:00:00Z")

    def test_stale_sync_finalization_does_not_overwrite_recent_probe(self) -> None:
        service = self._service()
        service.record_backend_probe(
            reachable=False,
            checked_at="2026-01-03T12:00:00Z",
        )
        service._finalize_attempt(
            attempted_at="2026-01-03T11:00:00Z",
            outcome="failed",
            error_code="INVENTORY_CATALOG_SYNC_FAILED",
            error_message="stale sync",
            trigger="interval",
            backend_api_reachable=True,
            backend_api_checked_at="2026-01-03T11:30:00Z",
        )
        state = self.state_repo.load()
        self.assertFalse(state.backend_api_reachable)
        self.assertEqual(state.backend_api_checked_at, "2026-01-03T12:00:00Z")

    def test_concurrent_probe_and_sync_preserves_both_domains(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(items=(), complete=True)

        service = self._service()
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def run_probe() -> None:
            try:
                barrier.wait(timeout=5)
                service.record_backend_probe(reachable=True)
            except BaseException as exc:
                errors.append(exc)

        def run_sync() -> None:
            try:
                barrier.wait(timeout=5)
                with patch(
                    "config.inventory_catalog_sync.InventoryContextBackendClient",
                    return_value=FakeClient(),
                ):
                    service.sync(trigger="manual", force=True)
            except BaseException as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=run_probe),
            threading.Thread(target=run_sync),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(errors)
        state = self.state_repo.load()
        self.assertIsNotNone(state.last_attempt_at)
        self.assertTrue(state.backend_api_reachable)


class Din756DeferredStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_INVENTORY_CATALOG_PATH"] = str(self.root / "catalog.json")
        os.environ["DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH"] = str(
            self.root / "sync-state.json"
        )
        self.catalog_repo = InventoryCatalogRepository(self.root / "catalog.json")
        self.state_repo = CatalogSyncStateRepository(default_catalog_sync_state_path())

    def tearDown(self) -> None:
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_PATH", None)
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH", None)

    def test_snapshot_not_ready_defers_without_success(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

        service = InventoryCatalogSyncService(
            catalog_repository=self.catalog_repo,
            state_repository=self.state_repo,
            client_ids_provider=lambda: (),
            protected_inventory_ids_provider=lambda: frozenset(),
            credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
            timeout_seconds=2.0,
            recognition_snapshot_ready_provider=lambda: False,
        )
        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = service.sync(trigger="startup", force=True)
        self.assertTrue(result["catalog_sync_deferred"])
        self.assertIsNone(self.state_repo.load().last_success_at)

    def test_zero_clients_with_ready_snapshot_is_success(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                raise AssertionError("no client fetch expected")

        service = InventoryCatalogSyncService(
            catalog_repository=self.catalog_repo,
            state_repository=self.state_repo,
            client_ids_provider=lambda: (),
            protected_inventory_ids_provider=lambda: frozenset(),
            credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
            timeout_seconds=2.0,
            recognition_snapshot_ready_provider=lambda: True,
        )
        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = service.sync(trigger="startup", force=True)
        self.assertTrue(result["catalog_sync_ok"])
        self.assertIsNotNone(self.state_repo.load().last_success_at)

    def test_snapshot_becomes_ready_after_deferred_retry(self) -> None:
        ready = {"value": False}

        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                return InventoryListFetchResult(items=(), complete=True)

        def service_factory() -> InventoryCatalogSyncService:
            return InventoryCatalogSyncService(
                catalog_repository=self.catalog_repo,
                state_repository=self.state_repo,
                client_ids_provider=lambda: ("client-a",),
                protected_inventory_ids_provider=lambda: frozenset(),
                credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
                timeout_seconds=2.0,
                recognition_snapshot_ready_provider=lambda: ready["value"],
            )

        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            service = service_factory()
            deferred = service.sync(trigger="startup", force=True)
            self.assertTrue(deferred["catalog_sync_deferred"])
            ready["value"] = True
            success = service.sync(trigger="interval", force=True)
        self.assertTrue(success["catalog_sync_ok"])


class Din756StrictListMalformedSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_INVENTORY_CATALOG_PATH"] = str(self.root / "catalog.json")
        os.environ["DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH"] = str(
            self.root / "sync-state.json"
        )
        self.catalog_repo = InventoryCatalogRepository(self.root / "catalog.json")
        self.catalog_repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "keep": InventoryCatalogEntry(
                        inventory_id="keep",
                        name="Keep",
                        client_id="client-a",
                        status="imported",
                        selectable=True,
                    )
                },
                contexts={},
            )
        )
        self.state_repo = CatalogSyncStateRepository(default_catalog_sync_state_path())

    def tearDown(self) -> None:
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_PATH", None)
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_SYNC_STATE_PATH", None)

    def test_boolean_id_does_not_retire_catalog(self) -> None:
        class FakeClient:
            def probe_backend_api(self) -> None:
                pass

            def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
                raise InventoryContextSyncError(
                    "bad id type",
                    code="INVENTORY_LIST_MALFORMED",
                )

        service = InventoryCatalogSyncService(
            catalog_repository=self.catalog_repo,
            state_repository=self.state_repo,
            client_ids_provider=lambda: ("client-a",),
            protected_inventory_ids_provider=lambda: frozenset(),
            credentials_provider=lambda: ("https://inventory.example.com", "device-secret"),
            timeout_seconds=2.0,
        )
        with patch(
            "config.inventory_catalog_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            result = service.sync(trigger="manual", force=True)
        self.assertFalse(result["catalog_sync_ok"])
        self.assertTrue(self.catalog_repo.load().inventories["keep"].selectable)


class Din756WorkerSchedulingTests(unittest.TestCase):
    def test_catalog_and_recognition_workers_run_independently(self) -> None:
        from app import run_catalog_sync_scheduler, run_config_auto_sync

        stop = threading.Event()
        catalog_times: list[float] = []
        config_times: list[float] = []

        class FakeCatalogService:
            def sync(self, *, trigger: str, force: bool = False) -> dict[str, object]:
                catalog_times.append(time.monotonic())
                return {"catalog_sync_ok": True}

        class FakeConfigService:
            def sync(self) -> None:
                config_times.append(time.monotonic())
                time.sleep(0.4)

        class FakeRecognition:
            def operational_client_id_for_auto_sync(self) -> str | None:
                return None

        recognition_thread = threading.Thread(
            target=run_config_auto_sync,
            args=(FakeConfigService(), FakeRecognition(), stop, 1, 0),
            daemon=True,
        )
        catalog_thread = threading.Thread(
            target=run_catalog_sync_scheduler,
            args=(stop, FakeCatalogService()),
            kwargs={"interval_seconds": 1, "initial_delay_seconds": 0},
            daemon=True,
        )
        recognition_thread.start()
        catalog_thread.start()
        time.sleep(3.5)
        stop.set()
        recognition_thread.join(timeout=5)
        catalog_thread.join(timeout=5)
        self.assertGreaterEqual(len(catalog_times), 2)
        self.assertGreaterEqual(len(config_times), 2)


class Din756CaptureStartRetiredTests(unittest.TestCase):
    InventoryOperationalConfig: type

    def setUp(self) -> None:
        from app import make_handler
        from camera import FakeCamera
        from capture import CaptureService
        from capture_session_store import CaptureSessionStore
        from config.service import ConfigService
        from inventory_context import InventoryOperationalConfig
        from recognition import RecognitionService
        from test_din737_frozen_capture_config import _revision_a_snapshot

        Din756CaptureStartRetiredTests.InventoryOperationalConfig = InventoryOperationalConfig
        tests_dir = Path(__file__).resolve().parent
        if str(tests_dir) not in sys.path:
            sys.path.insert(0, str(tests_dir))
        from config.inventory_context_repository import InventoryContextRepository
        from scanner_test_isolation import register_scanner_test_stack
        from test_din737_frozen_capture_config import _StoppedScannerSession
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_EXPORT_DIRECTORY"] = str(self.root / "exports")
        os.environ["DINAMIC_INVENTORY_CATALOG_PATH"] = str(self.root / "catalog.json")
        os.environ.pop("DINAMIC_BACKEND_URL", None)
        os.environ.pop("DINAMIC_DEVICE_TOKEN", None)
        from config.repository import SnapshotRepository

        config = ConfigService(SnapshotRepository(self.root / "snapshot.json"), None)
        config._snapshot = _revision_a_snapshot()
        recognition = RecognitionService(config)
        recognition.select("c", "s", scanning=False)
        retired_ctx = InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "retired-inv",
                "client_id": "c",
                "aisles": [{"aisle_id": "aisle-1", "aisle_code": "A1"}],
            }
        )
        catalog = InventoryCatalogRepository(self.root / "catalog.json")
        catalog.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={
                    "retired-inv": InventoryCatalogEntry(
                        inventory_id="retired-inv",
                        name="Retired",
                        client_id="c",
                        status="imported",
                        selectable=False,
                    ),
                    "active-inv": InventoryCatalogEntry(
                        inventory_id="active-inv",
                        name="Active",
                        client_id="c",
                        status="imported",
                        selectable=True,
                    ),
                },
                contexts={
                    "retired-inv": retired_ctx,
                    "active-inv": InventoryOperationalConfig.from_dict(
                        {
                            "inventory_id": "active-inv",
                            "client_id": "c",
                            "aisles": [{"aisle_id": "aisle-1", "aisle_code": "A1"}],
                        }
                    ),
                },
            )
        )
        self.store = CaptureSessionStore(self.root / "sessions")
        self.capture = CaptureService(
            recognition,
            self.root / "exports",
            camera=FakeCamera(),
            session_store=self.store,
            photos_root=self.root / "photos",
        )
        self.session = _StoppedScannerSession()
        self.handler_class = make_handler(
            self.session,
            config,
            recognition,
            self.capture,
            self.root / "exports",
            package_session_store=self.store,
            package_photos_root=self.root / "photos",
        )
        register_scanner_test_stack(self.capture, self.session)
        self.context_repo = InventoryContextRepository(self.root / "inventory-context.json")
        os.environ["DINAMIC_INVENTORY_CONTEXT_PATH"] = str(self.root / "inventory-context.json")

    def tearDown(self) -> None:
        from scanner_test_isolation import cleanup_all_registered_scanner_stacks

        cleanup_all_registered_scanner_stacks()
        os.environ.pop("DINAMIC_EXPORT_DIRECTORY", None)
        os.environ.pop("DINAMIC_INVENTORY_CATALOG_PATH", None)
        os.environ.pop("DINAMIC_INVENTORY_CONTEXT_PATH", None)

    def _post(self, path: str, payload: dict[str, object] | None) -> tuple[int, dict[str, object]]:
        handler = object.__new__(self.handler_class)
        status: list[int] = []
        body = io.BytesIO()
        handler.path = path
        handler.wfile = body
        encoded = json.dumps(payload or {}).encode("utf-8")
        handler.headers = {"Content-Length": str(len(encoded))}
        handler.rfile = io.BytesIO(encoded)
        handler.send_response = lambda value: status.append(int(value))
        handler.send_header = lambda key, value: None
        handler.end_headers = lambda: None
        handler.do_POST()
        raw = body.getvalue()
        return status[0], json.loads(raw.decode("utf-8")) if raw else {}

    def test_blocks_explicit_retired_inventory(self) -> None:
        code, payload = self._post(
            "/api/capture/start",
            {"aisle_code": "A1", "inventory_id": "retired-inv"},
        )
        self.assertEqual(code, 400)
        self.assertEqual(payload.get("error"), "inventory_retired_from_selection")

    def test_blocks_retired_default_operational_context(self) -> None:
        retired_ctx = self.InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "retired-inv",
                "client_id": "c",
                "aisles": [{"aisle_id": "aisle-1", "aisle_code": "A1"}],
            }
        )
        self.context_repo.save(retired_ctx)
        code, payload = self._post("/api/capture/start", {"aisle_code": "A1"})
        self.assertEqual(code, 400)
        self.assertEqual(payload.get("error"), "inventory_retired_from_selection")

    def test_allows_active_inventory(self) -> None:
        active_ctx = self.InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "active-inv",
                "client_id": "c",
                "aisles": [{"aisle_id": "aisle-1", "aisle_code": "A1"}],
            }
        )
        self.context_repo.save(active_ctx)
        code, _payload = self._post(
            "/api/capture/start",
            {"aisle_code": "A1", "inventory_id": "active-inv"},
        )
        self.assertEqual(code, 200)