"""Normalize and scope Raspberry heartbeat catalog payloads (DIN-757)."""

from __future__ import annotations

from typing import Any

from src.domain.raspberry_scanner.entities import RaspberryScannerDevice


def _inventory_row_id(row: dict[str, Any]) -> str:
    return str(row.get("inventory_id") or row.get("id") or "").strip()


def normalize_inventory_catalog_row(row: dict[str, Any]) -> dict[str, Any]:
    inventory_id = _inventory_row_id(row)
    normalized = dict(row)
    if inventory_id:
        normalized["id"] = inventory_id
        normalized["inventory_id"] = inventory_id
    return normalized


def sanitize_device_catalog_for_client(
    catalog: dict[str, Any] | None, *, client_id: str
) -> dict[str, Any] | None:
    if catalog is None:
        return None
    cid = client_id.strip()
    catalog_client = str(catalog.get("client_id") or cid).strip()
    if catalog_client != cid:
        return {"client_id": cid, "inventories": [], "packages": []}

    inventories_raw = catalog.get("inventories")
    inventories: list[dict[str, Any]] = []
    known_inventory_ids: set[str] = set()
    if isinstance(inventories_raw, list):
        for entry in inventories_raw:
            if not isinstance(entry, dict):
                continue
            row_client = str(entry.get("client_id") or cid).strip()
            if row_client and row_client != cid:
                continue
            normalized = normalize_inventory_catalog_row(entry)
            inv_id = _inventory_row_id(normalized)
            if inv_id:
                known_inventory_ids.add(inv_id)
            inventories.append(normalized)

    packages_raw = catalog.get("packages")
    packages: list[dict[str, Any]] = []
    if isinstance(packages_raw, list) and known_inventory_ids:
        for entry in packages_raw:
            if not isinstance(entry, dict):
                continue
            inventory_id = str(entry.get("inventory_id") or "").strip()
            if not inventory_id or inventory_id not in known_inventory_ids:
                continue
            packages.append(dict(entry))

    return {"client_id": cid, "inventories": inventories, "packages": packages}


def provisional_inventory_in_device_catalog(
    device: RaspberryScannerDevice, inventory_id: str
) -> bool:
    """True when the device catalog lists inventory_id as a local provisional row."""
    inv_id = inventory_id.strip()
    if not inv_id:
        return False
    meta = device.metadata or {}
    catalog = meta.get("catalog")
    if not isinstance(catalog, dict):
        return False
    scoped = sanitize_device_catalog_for_client(catalog, client_id=device.client_id)
    if scoped is None:
        return False
    inventories_raw = scoped.get("inventories")
    if not isinstance(inventories_raw, list):
        return False
    for entry in inventories_raw:
        if not isinstance(entry, dict):
            continue
        row_id = _inventory_row_id(entry)
        if row_id != inv_id:
            continue
        status = str(entry.get("status") or "").strip()
        return status == "local_provisional"
    return False


def catalog_known_inventory_ids(catalog: dict[str, Any] | None) -> set[str]:
    if not catalog:
        return set()
    raw = catalog.get("inventories")
    if not isinstance(raw, list):
        return set()
    out: set[str] = set()
    cid = str(catalog.get("client_id") or "").strip()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        row_client = str(entry.get("client_id") or cid).strip()
        if cid and row_client and row_client != cid:
            continue
        inv_id = _inventory_row_id(entry)
        if inv_id:
            out.add(inv_id)
    return out


def _normalize_checksum(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def catalog_checksum_fields(catalog_package: dict[str, Any]) -> tuple[str | None, str | None]:
    return (
        _normalize_checksum(catalog_package.get("package_checksum_sha256")),
        _normalize_checksum(catalog_package.get("csv_checksum_sha256")),
    )


def find_device_catalog_package(
    catalog: dict[str, Any] | None,
    *,
    client_id: str,
    source_export_id: str,
    source_capture_session_id: str,
    source_inventory_id: str | None,
) -> dict[str, Any] | None:
    if catalog is None:
        return None
    cid = client_id.strip()
    catalog_client = str(catalog.get("client_id") or cid).strip()
    if catalog_client != cid:
        return None
    known = catalog_known_inventory_ids(catalog)
    export_id = source_export_id.strip()
    session_id = source_capture_session_id.strip()
    inventory_id = (source_inventory_id or "").strip()
    packages_raw = catalog.get("packages")
    if not isinstance(packages_raw, list):
        return None
    for entry in packages_raw:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("export_id") or "").strip() != export_id:
            continue
        if str(entry.get("capture_session_id") or "").strip() != session_id:
            continue
        row_inv = str(entry.get("inventory_id") or "").strip()
        if inventory_id and row_inv != inventory_id:
            continue
        if not row_inv or row_inv not in known:
            continue
        return dict(entry)
    return None
