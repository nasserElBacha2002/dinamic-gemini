"""DIN-737 — frozen capture config, offline sync, and inventory listing."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.inventory_catalog import (
    InventoryCatalogDocument,
    InventoryCatalogEntry,
    InventoryCatalogRepository,
    default_catalog_path,
    merge_inventory_list_items,
)
from config.inventory_context_repository import InventoryContextRepository
from config.models import RecognitionSnapshot
from config.offline_package import OfflinePackageImporter
from config.repository import SnapshotRepository
from config.service import ConfigService
from config.sync import BackendSnapshotClient
from inventory_context import (
    InventoryContextError,
    InventoryOperationalConfig,
    auto_sync_inventory_context_targets,
    begin_frozen_operational_context,
    clear_frozen_operational_context,
    inventory_context_path,
    peek_frozen_operational_context,
    sync_inventory_context_from_backend,
)
from recognition import RecognitionService, SelectionError


def _revision_a_snapshot() -> RecognitionSnapshot:
    configuration = {
        "deterministic": {
            "payload_structure": "SIMPLE",
            "expected_prefix": "SKU-A-",
            "character_set": "ALPHANUMERIC_WITH_HYPHEN",
        },
        "required_fields": ["label_id"],
    }
    return RecognitionSnapshot.from_dict(
        {
            "bundle_schema_version": 1,
            "generated_at": "2026-01-01T00:00:00Z",
            "bundle_revision": "revision-a",
            "clients": [
                {
                    "client_id": "c",
                    "name": "C",
                    "bundle_revision": "revision-a",
                    "suppliers": [
                        {
                            "client_supplier_id": "s",
                            "name": "S",
                            "item_source": "SUPPLIER",
                            "position_source": "DINAMIC",
                        }
                    ],
                    "profiles": [
                        {
                            "client_supplier_id": "s",
                            "label_kind": "ITEM",
                            "source": "SUPPLIER",
                            "profile_id": "item-profile-a",
                            "profile_version": 1,
                            "configuration_schema_version": 2,
                            "recognition_mode": "MINIMAL",
                            "semantic_type": "LPN",
                            "configuration": configuration,
                        }
                    ],
                }
            ],
        }
    )


def _revision_b_snapshot() -> RecognitionSnapshot:
    configuration = {
        "deterministic": {
            "payload_structure": "SIMPLE",
            "expected_prefix": "SKU-B-",
            "character_set": "ALPHANUMERIC_WITH_HYPHEN",
        },
        "required_fields": ["label_id"],
    }
    return RecognitionSnapshot.from_dict(
        {
            "bundle_schema_version": 1,
            "generated_at": "2026-01-02T00:00:00Z",
            "bundle_revision": "revision-b",
            "clients": [
                {
                    "client_id": "c",
                    "name": "C",
                    "bundle_revision": "revision-b",
                    "suppliers": [
                        {
                            "client_supplier_id": "s",
                            "name": "S",
                            "item_source": "SUPPLIER",
                            "position_source": "DINAMIC",
                        }
                    ],
                    "profiles": [
                        {
                            "client_supplier_id": "s",
                            "label_kind": "ITEM",
                            "source": "SUPPLIER",
                            "profile_id": "item-profile-b",
                            "profile_version": 2,
                            "configuration_schema_version": 2,
                            "recognition_mode": "MINIMAL",
                            "semantic_type": "LPN",
                            "configuration": configuration,
                        }
                    ],
                }
            ],
        }
    )


class Din737FrozenRecognitionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.repo = SnapshotRepository(self.root / "snapshot.json")
        self.config = ConfigService(self.repo, None)
        self.config._snapshot = _revision_a_snapshot()
        self.config.remember_snapshot_revision(_revision_a_snapshot())
        self.recognition = RecognitionService(self.config)
        self.recognition.select("c", "s", scanning=False)

    def test_profile_a_remains_during_capture_after_profile_b_available(self) -> None:
        self.recognition.begin_capture_freeze(inventory_id="inv-1")
        first = self.recognition.process("SKU-A-123")
        self.assertTrue(first["accepted"])

        self.config._snapshot = _revision_b_snapshot()
        second = self.recognition.process("SKU-B-123")
        self.assertFalse(second["accepted"])

        third = self.recognition.process("SKU-A-456")
        self.assertTrue(third["accepted"])

        self.recognition.end_capture_freeze()
        self.recognition.begin_capture_freeze(inventory_id="inv-1")
        fourth = self.recognition.process("SKU-B-999")
        self.assertTrue(fourth["accepted"])

    def test_raw_mode_preserved_when_frozen_revision_missing(self) -> None:
        self.recognition.begin_capture_freeze(inventory_id="inv-1")
        self.recognition.end_capture_freeze()
        self.recognition.restore_capture_freeze_from_session(
            {
                "client_id": "c",
                "supplier_id": "s",
                "capture_bundle_revision": "revision-missing",
                "capture_inventory_id": "inv-1",
            }
        )
        outcome = self.recognition.process("physical-read-1")
        self.assertTrue(outcome["accepted"])
        self.assertEqual(outcome["classification"], "RAW")

    def test_cross_client_selection_rejected(self) -> None:
        with self.assertRaises(SelectionError):
            self.recognition.select("b", "supplier-b", scanning=False)


class Din737InventoryContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_EXPORT_DIRECTORY"] = str(self.root / "exports")
        os.environ.pop("DINAMIC_INVENTORY_CONTEXT_PATH", None)
        os.environ["DINAMIC_INVENTORY_ID"] = "inv-1"
        os.environ["DINAMIC_BACKEND_URL"] = "https://inventory.example.com"
        os.environ["DINAMIC_DEVICE_TOKEN"] = "device-token"

    def tearDown(self) -> None:
        clear_frozen_operational_context()
        for key in (
            "DINAMIC_EXPORT_DIRECTORY",
            "DINAMIC_INVENTORY_ID",
            "DINAMIC_BACKEND_URL",
            "DINAMIC_DEVICE_TOKEN",
        ):
            os.environ.pop(key, None)

    def test_auto_sync_uses_correct_client_id(self) -> None:
        seen: dict[str, str] = {}

        class FakeClient:
            def fetch_operational_config(self, inventory_id: str, *, client_id: str | None):
                seen["inventory_id"] = inventory_id
                seen["client_id"] = client_id or ""
                return InventoryOperationalConfig.from_dict(
                    {
                        "inventory_id": inventory_id,
                        "client_id": client_id,
                        "aisles": [{"aisle_id": "a1", "aisle_code": "A1"}],
                    }
                )

        InventoryContextRepository(inventory_context_path()).save(
            InventoryOperationalConfig.from_dict(
                {
                    "inventory_id": "inv-1",
                    "client_id": "client-a",
                    "aisles": [{"aisle_id": "a1", "aisle_code": "A1"}],
                }
            )
        )
        recognition_repo = SnapshotRepository(self.root / "snap.json")
        recognition_service = RecognitionService(ConfigService(recognition_repo, None))
        recognition_service.select("client-a", None, scanning=False)
        inventory_id, _context_client = auto_sync_inventory_context_targets()
        client_id = recognition_service.operational_client_id_for_auto_sync()
        self.assertEqual(inventory_id, "inv-1")
        self.assertEqual(client_id, "client-a")
        with patch(
            "config.inventory_context_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            sync_inventory_context_from_backend(
                inventory_id=inventory_id,
                expected_client_id=client_id,
            )
        self.assertEqual(seen["inventory_id"], "inv-1")
        self.assertEqual(seen["client_id"], "client-a")

    def test_sync_failure_preserves_last_snapshot(self) -> None:
        existing = InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "inv-1",
                "client_id": "client-a",
                "aisles": [{"aisle_id": "keep", "aisle_code": "A1"}],
            }
        )
        InventoryContextRepository(inventory_context_path()).save(existing)

        class FakeClient:
            def fetch_operational_config(self, *_args, **_kwargs):
                from config.inventory_context_sync import InventoryContextSyncError

                raise InventoryContextSyncError(
                    "offline",
                    code="INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
                )

        with patch(
            "config.inventory_context_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            restored = sync_inventory_context_from_backend(
                inventory_id="inv-1",
                expected_client_id="client-a",
            )
        self.assertEqual(restored.aisles[0][1], "keep")

    def test_auth_errors_do_not_fallback_to_cache(self) -> None:
        class FakeClient:
            def fetch_operational_config(self, *_args, **_kwargs):
                from config.inventory_context_sync import InventoryContextSyncError

                raise InventoryContextSyncError(
                    "forbidden",
                    code="INVENTORY_CONTEXT_FORBIDDEN",
                    http_status=403,
                )

        with patch(
            "config.inventory_context_sync.InventoryContextBackendClient",
            return_value=FakeClient(),
        ):
            with self.assertRaises(InventoryContextError) as ctx:
                sync_inventory_context_from_backend(
                    inventory_id="inv-1",
                    expected_client_id="client-a",
                )
        self.assertEqual(ctx.exception.code, "INVENTORY_CONTEXT_FORBIDDEN")

    def test_frozen_operational_context_used_for_capture(self) -> None:
        config = InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "inv-frozen",
                "client_id": "client-a",
                "aisles": [{"aisle_id": "aisle-frozen", "aisle_code": "Z9"}],
            }
        )
        begin_frozen_operational_context(config)
        from inventory_context import resolve_or_provision_aisle_for_capture

        resolved = resolve_or_provision_aisle_for_capture("Z9")
        self.assertEqual(resolved.aisle_id, "aisle-frozen")
        clear_frozen_operational_context()
        self.assertIsNone(peek_frozen_operational_context())


class Din737CatalogMergeTests(unittest.TestCase):
    def test_provisional_inventories_survive_remote_listing(self) -> None:
        local_id = "provisional-uuid"
        merged = merge_inventory_list_items(
            catalog_items=[
                {
                    "id": local_id,
                    "name": "Local provisional",
                    "client_id": "client-a",
                    "status": "local_provisional",
                }
            ],
            remote_items=[
                {
                    "id": "remote-1",
                    "name": "Remote",
                    "client_id": "client-a",
                    "status": "draft",
                }
            ],
        )
        by_id = {row["id"]: row for row in merged}
        self.assertEqual(by_id[local_id]["status"], "local_provisional")
        self.assertIn("remote-1", by_id)

    def test_catalog_merge_keeps_provisional_status(self) -> None:
        from config.inventory_catalog import merge_catalog_documents

        base = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "id-1": InventoryCatalogEntry(
                    inventory_id="id-1",
                    name="Local name",
                    client_id="client-a",
                    status="local_provisional",
                )
            },
            contexts={},
        )
        incoming = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "id-1": InventoryCatalogEntry(
                    inventory_id="id-1",
                    name="Remote rename",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={},
        )
        merged, _stats = merge_catalog_documents(base, incoming)
        self.assertEqual(merged.inventories["id-1"].status, "local_provisional")
        self.assertEqual(merged.inventories["id-1"].name, "Local name")


class Din737OfflineImportConcurrencyTests(unittest.TestCase):
    def test_import_updates_future_sessions_without_touching_active_freeze(self) -> None:
        root = Path(tempfile.mkdtemp())
        snap_repo = SnapshotRepository(root / "snapshot.json")
        cat_repo = InventoryCatalogRepository(root / "catalog.json")
        config = ConfigService(snap_repo, None)
        config._snapshot = _revision_a_snapshot()
        recognition = RecognitionService(config)
        recognition.select("c", "s", scanning=False)
        recognition.begin_capture_freeze(inventory_id="inv-1")
        importer = OfflinePackageImporter(snap_repo, cat_repo)
        package = {
            "package_schema_version": 1,
            "generated_at": "2026-01-03T00:00:00Z",
            "recognition": _revision_b_snapshot().as_dict(),
            "inventories": [],
            "inventory_recognition_configs": [],
        }
        importer.import_json_bytes(json.dumps(package).encode("utf-8"))
        config.reload_from_repository()
        during = recognition.process("SKU-A-777")
        self.assertTrue(during["accepted"])
        recognition.end_capture_freeze()
        recognition.begin_capture_freeze(inventory_id="inv-1")
        after = recognition.process("SKU-B-777")
        self.assertTrue(after["accepted"])


if __name__ == "__main__":
    unittest.main()