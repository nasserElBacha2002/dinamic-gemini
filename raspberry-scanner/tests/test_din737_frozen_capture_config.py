"""DIN-737 — frozen capture config, offline sync, and inventory listing."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import zipfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from app import make_handler
from camera import FakeCamera
from capture import CaptureError, CaptureService
from capture_session_store import CaptureSessionStore
from package_upload_store import PackageUploadStore

from config.capture_binding import release_capture_freeze_if_terminal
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
from config.snapshot_revision_archive import (
    SnapshotRevisionArchive,
    SnapshotRevisionArchiveConflict,
)
from test_session_package_export import item_reading, position_reading

from src.domain.product_labels.format import build_product_label_payload
from inventory_context import (
    InventoryContextError,
    InventoryOperationalConfig,
    auto_sync_inventory_context_targets,
    archive_frozen_operational_context,
    begin_frozen_operational_context,
    clear_frozen_operational_context,
    inventory_context_path,
    load_archived_operational_context,
    operational_config_for_capture_start,
    peek_frozen_operational_context,
    restore_frozen_operational_context_from_selection,
    sync_inventory_context_from_backend,
)
from recognition import RecognitionService, SelectionError
from scanner_test_isolation import (
    cleanup_all_registered_scanner_stacks,
    register_scanner_test_stack,
)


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


class Din737PolicyCoherenceTests(unittest.TestCase):
    def setUp(self) -> None:
        path = Path(tempfile.mkdtemp()) / "snapshot.json"
        self.config = ConfigService(SnapshotRepository(path), None)
        self.config._snapshot = _revision_a_snapshot()
        self.recognition = RecognitionService(self.config)
        self.recognition.select("c", "s", scanning=False)
        self.recognition.begin_capture_freeze(inventory_id="inv-1")

    def test_selection_matches_process_after_global_snapshot_change(self) -> None:
        selection = self.recognition.selection()
        self.assertEqual(selection.get("item_source"), "SUPPLIER")
        self.config._snapshot = _revision_b_snapshot()
        selection_after = self.recognition.selection()
        self.assertEqual(selection_after.get("item_source"), "SUPPLIER")
        self.assertEqual(
            selection_after.get("capture_bundle_revision"),
            "revision-a",
        )
        result = self.recognition.process("SKU-A-123")
        self.assertTrue(result["accepted"])


class Din737CaptureBindingLifecycleTests(unittest.TestCase):
    def test_release_skipped_while_capture_active(self) -> None:
        path = Path(tempfile.mkdtemp()) / "snapshot.json"
        config = ConfigService(SnapshotRepository(path), None)
        config._snapshot = _revision_a_snapshot()
        recognition = RecognitionService(config)
        recognition.select("c", "s", scanning=False)
        recognition.begin_capture_freeze(inventory_id="inv-1")
        cleared = {"value": False}

        def _clear() -> None:
            cleared["value"] = True
            clear_frozen_operational_context()

        released = release_capture_freeze_if_terminal(
            "ACTIVE",
            end_recognition_freeze=recognition.end_capture_freeze,
            clear_inventory_freeze=_clear,
        )
        self.assertFalse(released)
        self.assertFalse(cleared["value"])
        self.assertTrue(recognition.capture_binding_status()["capture_active"])


class Din737SnapshotArchiveTests(unittest.TestCase):
    def test_revision_archive_detects_content_collision(self) -> None:
        root = Path(tempfile.mkdtemp())
        archive = SnapshotRevisionArchive(root)
        first = _revision_a_snapshot()
        second = RecognitionSnapshot.from_dict(
            {
                **first.as_dict(),
                "generated_at": "2026-01-09T00:00:00Z",
            }
        )
        archive.remember(first)
        with self.assertRaises(SnapshotRevisionArchiveConflict):
            archive.remember(second)


class Din737InventoryContextArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_EXPORT_DIRECTORY"] = str(self.root / "exports")

    def tearDown(self) -> None:
        os.environ.pop("DINAMIC_EXPORT_DIRECTORY", None)
        clear_frozen_operational_context()

    def test_restore_sidecar_survives_catalog_mutation(self) -> None:
        original = InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "inv-1",
                "client_id": "client-a",
                "aisles": [{"aisle_id": "aisle-1", "aisle_code": "A1"}],
            }
        )
        begin_frozen_operational_context(original)
        from inventory_context import capture_selection_extensions

        selection = capture_selection_extensions()
        mutated = InventoryCatalogRepository(default_catalog_path())
        doc = mutated.load()
        doc.contexts["inv-1"] = InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "inv-1",
                "client_id": "client-a",
                "aisles": [{"aisle_id": "aisle-9", "aisle_code": "Z9"}],
            }
        )
        mutated.save(doc)
        clear_frozen_operational_context()
        outcome = restore_frozen_operational_context_from_selection(selection)
        self.assertTrue(outcome["inventory_context_restored"])
        restored = peek_frozen_operational_context()
        assert restored is not None
        self.assertEqual(restored.aisles[0][1], "aisle-1")

    def test_operational_config_prefers_catalog_over_network(self) -> None:
        os.environ.pop("DINAMIC_BACKEND_URL", None)
        os.environ.pop("DINAMIC_DEVICE_TOKEN", None)
        catalog = InventoryCatalogRepository(default_catalog_path())
        doc = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "inv-local": InventoryCatalogEntry(
                    inventory_id="inv-local",
                    name="Local",
                    client_id="client-a",
                    status="imported",
                )
            },
            contexts={
                "inv-local": InventoryOperationalConfig.from_dict(
                    {
                        "inventory_id": "inv-local",
                        "client_id": "client-a",
                        "aisles": [{"aisle_id": "a1", "aisle_code": "A1"}],
                    }
                )
            },
        )
        catalog.save(doc)
        config = operational_config_for_capture_start(
            inventory_id="inv-local",
            client_id="client-a",
        )
        self.assertEqual(config.inventory_id, "inv-local")
        self.assertEqual(config.aisles[0][1], "a1")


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


class _StoppedScannerSession:
    def __init__(self) -> None:
        self._scanning = False

    def snapshot(self) -> dict[str, object]:
        return {
            "scanning": self._scanning,
            "scanner_state": "stopped",
            "error": None,
            "listener_error": None,
            "acquisition_halted": False,
            "count": 0,
            "readings": [],
        }

    def start(self) -> dict[str, object]:
        self._scanning = True
        return self.snapshot()

    def stop(self) -> dict[str, object]:
        self._scanning = False
        return self.snapshot()


class Din737HttpIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        os.environ["DINAMIC_EXPORT_DIRECTORY"] = str(self.root / "exports")
        os.environ.pop("DINAMIC_BACKEND_URL", None)
        os.environ.pop("DINAMIC_DEVICE_TOKEN", None)
        self.repo = SnapshotRepository(self.root / "snapshot.json")
        self.config = ConfigService(self.repo, None)
        self.config._snapshot = _revision_a_snapshot()
        self.config.remember_snapshot_revision(_revision_a_snapshot())
        self.recognition = RecognitionService(self.config)
        self.recognition.select("c", "s", scanning=False)
        catalog = InventoryCatalogRepository(default_catalog_path())
        doc = InventoryCatalogDocument(
            catalog_schema_version=1,
            inventories={
                "inv-1": InventoryCatalogEntry(
                    inventory_id="inv-1",
                    name="Inv",
                    client_id="c",
                    status="imported",
                )
            },
            contexts={
                "inv-1": InventoryOperationalConfig.from_dict(
                    {
                        "inventory_id": "inv-1",
                        "client_id": "c",
                        "aisles": [{"aisle_id": "aisle-1", "aisle_code": "A1"}],
                    }
                )
            },
        )
        catalog.save(doc)
        self.store = CaptureSessionStore(self.root / "sessions")
        self.photos_root = self.root / "photos"
        self.packages = self.root / "packages"
        self.upload_store = PackageUploadStore(self.root / "upload-state")
        self.capture = CaptureService(
            self.recognition,
            self.root / "exports",
            camera=FakeCamera(),
            session_store=self.store,
            photos_root=self.photos_root,
        )
        self.session = _StoppedScannerSession()
        self.handler_class = make_handler(
            self.session,
            self.config,
            self.recognition,
            self.capture,
            self.root / "exports",
            package_session_store=self.store,
            package_photos_root=self.photos_root,
            package_export_directory=self.packages,
            package_upload_store=self.upload_store,
        )
        register_scanner_test_stack(self.capture, self.session)

    def tearDown(self) -> None:
        cleanup_all_registered_scanner_stacks()
        clear_frozen_operational_context()
        try:
            self.recognition.end_capture_freeze()
        except Exception:
            pass
        os.environ.pop("DINAMIC_EXPORT_DIRECTORY", None)

    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
    ) -> tuple[int, dict[str, object]]:
        handler = object.__new__(self.handler_class)
        status: list[int] = []
        body = io.BytesIO()
        handler.path = path
        handler.wfile = body
        handler.headers = {"Content-Length": "0"}
        handler.send_response = lambda value: status.append(int(value))
        handler.send_header = lambda key, value: None
        handler.end_headers = lambda: None
        if payload is not None:
            encoded = json.dumps(payload).encode("utf-8")
            handler.headers = {"Content-Length": str(len(encoded))}
            handler.rfile = io.BytesIO(encoded)
        if method == "GET":
            handler.do_GET()
        else:
            handler.do_POST()
        raw = body.getvalue()
        parsed: dict[str, object] = (
            json.loads(raw.decode("utf-8")) if raw else {}
        )
        return status[0], parsed

    def _begin_active_frozen_capture(self) -> None:
        operational = operational_config_for_capture_start(
            inventory_id="inv-1",
            client_id="c",
        )
        begin_frozen_operational_context(operational)
        self.recognition.begin_capture_freeze(inventory_id="inv-1")
        self.capture.start("A1", inventory_id="inv-1")

    def test_http_capture_start_freeze_in_exported_manifest(self) -> None:
        status, start = self._request(
            "POST",
            "/api/capture/start",
            {"aisle_code": "A1", "inventory_id": "inv-1"},
        )
        self.assertEqual(status, 200)
        session_id = str(start.get("capture_session_id"))
        stored = self.store.load_session(session_id)
        assert stored is not None
        selection = stored.selection
        self.assertEqual(selection.get("capture_bundle_revision"), "revision-a")
        freeze_revision = selection.get("capture_inventory_context_revision")
        self.assertTrue(isinstance(freeze_revision, str) and freeze_revision.strip())
        generation = selection.get("capture_freeze_generation")
        self.assertIsInstance(generation, int)
        assert isinstance(generation, int)
        self.assertGreaterEqual(generation, 1)

        valid = build_product_label_payload(
            label_id="A1B2C3D4E5", internal_code="SKU", quantity=1
        )
        self.capture.record(position_reading(1))
        self.capture.record(item_reading(2, valid))
        self.capture.wait_for_photo_pipeline_idle()

        finish_status, finish = self._request("POST", "/api/capture/finish")
        self.assertEqual(finish_status, 200)
        zip_name = finish.get("package_filename") or finish.get("filename")
        assert isinstance(zip_name, str)
        zip_path = self.packages / zip_name
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path, "r") as zf:
            manifest = json.loads(zf.read("manifest.json"))
        self.assertEqual(manifest.get("freeze_id"), freeze_revision)
        self.assertEqual(manifest.get("freeze_generation"), generation)

    def test_http_finish_failure_keeps_freeze_and_process_uses_revision_a(self) -> None:
        self._begin_active_frozen_capture()
        self.config._snapshot = _revision_b_snapshot()
        with patch.object(
            self.capture,
            "finish",
            side_effect=CaptureError("capture_photos_not_terminal"),
        ):
            status, payload = self._request("POST", "/api/capture/finish")
        self.assertEqual(status, 409)
        self.assertTrue(payload.get("capture_binding", {}).get("capture_active"))
        self.assertEqual(
            payload.get("capture_binding", {}).get("capture_bundle_revision"),
            "revision-a",
        )
        result = self.recognition.process("SKU-A-999")
        self.assertTrue(result["accepted"])
        rejected = self.recognition.process("SKU-B-999")
        self.assertFalse(rejected["accepted"])

    def test_http_config_sync_during_active_does_not_change_classification(self) -> None:
        self._begin_active_frozen_capture()

        class Backend:
            def fetch(self):
                return _revision_b_snapshot()

        syncing = ConfigService(self.repo, Backend())
        syncing._snapshot = _revision_a_snapshot()
        handler_class = make_handler(
            self.session,
            syncing,
            self.recognition,
            self.capture,
            self.root / "exports",
            package_session_store=self.store,
        )
        handler = object.__new__(handler_class)
        status: list[int] = []
        body = io.BytesIO()
        handler.path = "/api/config/sync"
        handler.wfile = body
        handler.headers = {"Content-Length": "0"}
        handler.rfile = io.BytesIO(b"")
        handler.send_response = lambda value: status.append(int(value))
        handler.send_header = lambda key, value: None
        handler.end_headers = lambda: None
        handler.do_POST()
        self.assertEqual(status[0], 200)
        selection = self.recognition.selection()
        self.assertEqual(selection.get("capture_bundle_revision"), "revision-a")
        self.assertEqual(selection.get("item_source"), "SUPPLIER")
        accepted = self.recognition.process("SKU-A-111")
        self.assertTrue(accepted["accepted"])

    def test_http_inventory_context_post_blocked_during_active_capture(self) -> None:
        self._begin_active_frozen_capture()
        status, payload = self._request(
            "POST",
            "/api/inventory-context",
            {"inventory_id": "inv-1"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload.get("error"), "selection_locked_while_capture_active")

    def test_restart_active_session_restores_archived_recognition_revision(self) -> None:
        self._begin_active_frozen_capture()
        active = self.store.load_active()
        assert active is not None
        selection = active.selection
        assert isinstance(selection, dict)
        self.config._snapshot = _revision_b_snapshot()
        reloaded_recognition = RecognitionService(self.config)
        reloaded = CaptureService(
            reloaded_recognition,
            self.root / "exports",
            session_store=self.store,
        )
        self.assertEqual(reloaded.snapshot()["state"], "ACTIVE")
        reloaded_recognition.restore_capture_freeze_from_session(selection)
        restore_frozen_operational_context_from_selection(selection)
        self.assertEqual(
            reloaded_recognition.capture_binding_status()["capture_bundle_revision"],
            "revision-a",
        )
        self.assertIsNotNone(peek_frozen_operational_context())
        accepted = reloaded_recognition.process("SKU-A-222")
        self.assertTrue(accepted["accepted"])

    def test_restore_without_revision_uses_single_inventory_archive(self) -> None:
        config = InventoryOperationalConfig.from_dict(
            {
                "inventory_id": "legacy-inv",
                "client_id": "c",
                "aisles": [{"aisle_id": "a1", "aisle_code": "A1"}],
            }
        )
        begin_frozen_operational_context(config)
        from inventory_context import capture_selection_extensions

        extensions = capture_selection_extensions()
        clear_frozen_operational_context()
        legacy_selection = {
            "client_id": "c",
            "supplier_id": "s",
            "capture_inventory_id": "legacy-inv",
        }
        outcome = restore_frozen_operational_context_from_selection(legacy_selection)
        self.assertTrue(outcome["inventory_context_restored"])
        self.assertEqual(
            outcome.get("reason"),
            "CAPTURE_INVENTORY_CONTEXT_INFERRED_FROM_ARCHIVE",
        )
        restored = peek_frozen_operational_context()
        assert restored is not None
        self.assertEqual(restored.aisles[0][1], "a1")
        self.assertEqual(
            outcome["capture_inventory_context_revision"],
            extensions["capture_inventory_context_revision"],
        )

    def test_concurrent_offline_import_and_catalog_register(self) -> None:
        root = Path(tempfile.mkdtemp())
        snap_repo = SnapshotRepository(root / "snapshot.json")
        cat_repo = InventoryCatalogRepository(root / "catalog.json")
        snap_repo.save(_revision_a_snapshot())
        cat_repo.save(
            InventoryCatalogDocument(
                catalog_schema_version=1,
                inventories={},
                contexts={},
            )
        )
        importer = OfflinePackageImporter(snap_repo, cat_repo)
        package_bytes = json.dumps(
            {
                "package_schema_version": 1,
                "generated_at": "2026-01-03T00:00:00Z",
                "recognition": _revision_b_snapshot().as_dict(),
                "inventories": [],
                "inventory_recognition_configs": [],
            }
        ).encode("utf-8")
        errors: list[BaseException] = []

        def run_import() -> None:
            try:
                importer.import_json_bytes(package_bytes)
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def run_register() -> None:
            try:
                with patch(
                    "config.inventory_catalog.default_catalog_path",
                    return_value=root / "catalog.json",
                ):
                    from config.coordination import CONFIG_CATALOG_LOCK

                    with CONFIG_CATALOG_LOCK:
                        cat_repo.register_local_inventory(
                            client_id="c",
                            name="local",
                        )
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [
            threading.Thread(target=run_import),
            threading.Thread(target=run_register),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertTrue((root / "snapshot.json").is_file())


if __name__ == "__main__":
    unittest.main()