"""sanitize_device_catalog_for_client — DIN-757 catalog isolation."""

from __future__ import annotations

from src.application.services.raspberry_device_catalog import (
    sanitize_device_catalog_for_client,
)


def test_sanitize_drops_foreign_client_packages() -> None:
    catalog = {
        "client_id": "client-a",
        "inventories": [{"id": "inv-a", "client_id": "client-a", "name": "A"}],
        "packages": [
            {"inventory_id": "inv-a", "export_id": "e1"},
            {"inventory_id": "inv-b", "export_id": "e2"},
        ],
    }
    out = sanitize_device_catalog_for_client(catalog, client_id="client-a")
    assert out is not None
    assert len(out["packages"]) == 1
    assert out["packages"][0]["export_id"] == "e1"


def test_sanitize_empty_catalog_client_mismatch() -> None:
    catalog = {"client_id": "client-b", "inventories": [], "packages": [{"export_id": "x"}]}
    out = sanitize_device_catalog_for_client(catalog, client_id="client-a")
    assert out == {"client_id": "client-a", "inventories": [], "packages": []}


def test_sanitize_empty_inventories_drops_all_packages() -> None:
    catalog = {
        "client_id": "client-a",
        "inventories": [],
        "packages": [{"inventory_id": "orphan-inv", "export_id": "e1"}],
    }
    out = sanitize_device_catalog_for_client(catalog, client_id="client-a")
    assert out is not None
    assert out["packages"] == []


def test_sanitize_drops_packages_for_unknown_inventory() -> None:
    catalog = {
        "client_id": "client-a",
        "inventories": [{"id": "inv-a", "client_id": "client-a"}],
        "packages": [
            {"inventory_id": "inv-a", "export_id": "ok"},
            {"inventory_id": "inv-unknown", "export_id": "leak"},
        ],
    }
    out = sanitize_device_catalog_for_client(catalog, client_id="client-a")
    assert len(out["packages"]) == 1
    assert out["packages"][0]["export_id"] == "ok"
