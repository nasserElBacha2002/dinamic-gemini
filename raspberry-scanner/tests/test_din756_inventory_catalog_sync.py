"""DIN-756 — inventory catalog reconciliation and automatic backend sync."""

from __future__ import annotations

import json
import os
import tempfile
import threading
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