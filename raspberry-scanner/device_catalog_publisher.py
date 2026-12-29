"""Build heartbeat catalog payload from local inventory + package state (DIN-757)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from config.inventory_catalog import InventoryCatalogRepository, default_catalog_path
from config.inventory_catalog_sync import catalog_inventory_list_rows
from package_upload_store import PackageUploadRecord, PackageUploadStore


def _list_upload_records(store: PackageUploadStore) -> list[PackageUploadRecord]:
    root = store._root  # noqa: SLF001 — intentional for stdlib scanner
    records: list[PackageUploadRecord] = []
    if not root.is_dir():
        return records
    for path in sorted(root.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        try:
            records.append(PackageUploadRecord.from_dict(raw))
        except (KeyError, TypeError, ValueError):
            continue
    return records


def build_device_catalog_payload(
    *,
    client_id: str,
    catalog_repository: InventoryCatalogRepository | None = None,
    package_upload_store: PackageUploadStore,
) -> dict[str, Any]:
    repo = catalog_repository or InventoryCatalogRepository(default_catalog_path())
    inventories = catalog_inventory_list_rows(client_id, repo, include_retired=False)
    packages: list[dict[str, Any]] = []
    for record in _list_upload_records(package_upload_store):
        if record.state not in {"EXPORTED", "PREVIEWED", "CONFIRMED"}:
            continue
        zip_path = Path(record.zip_path)
        packages.append(
            {
                "capture_session_id": record.capture_session_id,
                "export_id": record.export_id,
                "inventory_id": record.inventory_id,
                "aisle_id": record.aisle_id,
                "upload_state": record.state,
                "zip_available": zip_path.is_file(),
                "package_checksum_sha256": record.package_checksum_sha256,
                "csv_checksum_sha256": record.csv_checksum_sha256,
            }
        )
    return {"client_id": client_id, "inventories": inventories, "packages": packages}