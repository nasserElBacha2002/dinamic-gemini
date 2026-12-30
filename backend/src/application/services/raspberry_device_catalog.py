"""Normalize and scope Raspberry heartbeat catalog payloads (DIN-757)."""

from __future__ import annotations

from typing import Any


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
    if isinstance(packages_raw, list):
        for entry in packages_raw:
            if not isinstance(entry, dict):
                continue
            inventory_id = str(entry.get("inventory_id") or "").strip()
            if inventory_id and known_inventory_ids and inventory_id not in known_inventory_ids:
                continue
            packages.append(dict(entry))

    return {"client_id": cid, "inventories": inventories, "packages": packages}
