"""DIN-757 — catalog publisher and heartbeat payload."""

from __future__ import annotations

import json
from pathlib import Path

from device_catalog_publisher import build_device_catalog_payload
from package_upload_store import PackageUploadRecord, PackageUploadStore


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
        package_upload_store=store,
    )
    assert payload["client_id"] == "client-a"
    assert len(payload["packages"]) == 1
    assert payload["packages"][0]["export_id"] == "exp-1"
    assert payload["packages"][0]["zip_available"] is True


def test_build_device_catalog_uses_id_key_from_catalog_rows(tmp_path: Path) -> None:
    from config.inventory_catalog import InventoryCatalogDocument, InventoryCatalogEntry, InventoryCatalogRepository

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
    )
    assert len(payload["packages"]) == 1
    assert payload["packages"][0]["inventory_id"] == "prov-1"