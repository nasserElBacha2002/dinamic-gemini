"""DIN-757 — catalog publisher and heartbeat payload."""

from __future__ import annotations

from pathlib import Path

from config.inventory_catalog import (
    InventoryCatalogDocument,
    InventoryCatalogEntry,
    InventoryCatalogRepository,
)
from device_catalog_publisher import build_device_catalog_payload
from package_upload_store import PackageUploadRecord, PackageUploadStore


def _session_client_factory(client_id: str):
    def resolver(_session_id: str) -> str:
        return client_id

    return resolver


def _catalog_with_inventory(tmp_path: Path, *, inventory_id: str) -> InventoryCatalogRepository:
    catalog_path = tmp_path / "catalog.json"
    repo = InventoryCatalogRepository(catalog_path)
    doc = InventoryCatalogDocument.empty()
    doc.inventories[inventory_id] = InventoryCatalogEntry(
        inventory_id=inventory_id,
        name="Inv",
        client_id="client-a",
        status="active",
        selectable=True,
    )
    repo.save(doc)
    return repo


def test_build_device_catalog_payload_lists_finished_packages(tmp_path: Path) -> None:
    store = PackageUploadStore(tmp_path / "uploads")
    store.save(
        PackageUploadRecord(
            capture_session_id="sess-1",
            export_id="exp-1",
            inventory_id="inv-1",
            aisle_id="aisle-1",
            zip_path=str(tmp_path / "pkg.zip"),
            state="EXPORTED",
        )
    )
    (tmp_path / "pkg.zip").write_bytes(b"zip")
    payload = build_device_catalog_payload(
        client_id="client-a",
        catalog_repository=_catalog_with_inventory(tmp_path, inventory_id="inv-1"),
        package_upload_store=store,
        capture_session_client_id=_session_client_factory("client-a"),
    )
    assert payload["client_id"] == "client-a"
    assert len(payload["packages"]) == 1
    assert payload["packages"][0]["export_id"] == "exp-1"
    assert payload["packages"][0]["zip_available"] is True


def test_build_device_catalog_uses_id_key_from_catalog_rows(tmp_path: Path) -> None:
    catalog_path = tmp_path / "catalog.json"
    repo = InventoryCatalogRepository(catalog_path)
    doc = InventoryCatalogDocument.empty()
    doc.inventories["prov-1"] = InventoryCatalogEntry(
        inventory_id="prov-1",
        name="Provisional",
        client_id="client-a",
        status="local_provisional",
        selectable=True,
    )
    repo.save(doc)
    store = PackageUploadStore(tmp_path / "uploads")
    store.save(
        PackageUploadRecord(
            capture_session_id="sess-2",
            export_id="exp-2",
            inventory_id="prov-1",
            aisle_id="aisle-1",
            zip_path=str(tmp_path / "pkg2.zip"),
            state="EXPORTED",
        )
    )
    (tmp_path / "pkg2.zip").write_bytes(b"zip")
    payload = build_device_catalog_payload(
        client_id="client-a",
        catalog_repository=repo,
        package_upload_store=store,
        capture_session_client_id=_session_client_factory("client-a"),
    )
    assert len(payload["packages"]) == 1
    assert payload["packages"][0]["inventory_id"] == "prov-1"


def test_build_device_catalog_default_deny_without_known_inventory(tmp_path: Path) -> None:
    store = PackageUploadStore(tmp_path / "uploads")
    store.save(
        PackageUploadRecord(
            capture_session_id="sess-3",
            export_id="exp-3",
            inventory_id="not-in-catalog",
            aisle_id="aisle-1",
            zip_path=str(tmp_path / "pkg3.zip"),
            state="EXPORTED",
        )
    )
    (tmp_path / "pkg3.zip").write_bytes(b"zip")
    payload = build_device_catalog_payload(
        client_id="client-a",
        catalog_repository=_catalog_with_inventory(tmp_path, inventory_id="inv-ok"),
        package_upload_store=store,
        capture_session_client_id=_session_client_factory("client-a"),
    )
    assert payload["packages"] == []


def test_build_device_catalog_default_deny_foreign_session_client(tmp_path: Path) -> None:
    store = PackageUploadStore(tmp_path / "uploads")
    store.save(
        PackageUploadRecord(
            capture_session_id="sess-4",
            export_id="exp-4",
            inventory_id="inv-1",
            aisle_id="aisle-1",
            zip_path=str(tmp_path / "pkg4.zip"),
            state="EXPORTED",
        )
    )
    (tmp_path / "pkg4.zip").write_bytes(b"zip")

    def foreign_session(_session_id: str) -> str:
        return "client-b"

    payload = build_device_catalog_payload(
        client_id="client-a",
        catalog_repository=_catalog_with_inventory(tmp_path, inventory_id="inv-1"),
        package_upload_store=store,
        capture_session_client_id=foreign_session,
    )
    assert payload["packages"] == []