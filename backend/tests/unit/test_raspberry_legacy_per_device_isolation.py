"""Per-device Raspberry tokens cannot access another client's legacy config APIs."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.api.deps.inventory import get_list_raspberry_inventories_use_case
from src.api.server import app
from src.application.use_cases.inventories.list_raspberry_inventories import (
    ListRaspberryInventoriesUseCase,
)
from src.domain.client.entities import Client, ClientStatus
from src.domain.inventory.entities import Inventory, InventoryStatus
from src.infrastructure.repositories.memory_client_repository import MemoryClientRepository
from src.infrastructure.repositories.memory_inventory_repository import MemoryInventoryRepository
from src.application.services.raspberry_device_token_crypto import hash_raspberry_device_token
from src.domain.raspberry_scanner.entities import RaspberryScannerDevice
from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
    MemoryRaspberryScannerRepository,
)
from src.runtime.app_container import get_app_container

client = TestClient(app)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def test_per_device_cannot_list_other_client_inventories() -> None:
    repo = MemoryRaspberryScannerRepository()
    token_a = "device-a-legacy-isolation-token!!"
    now = _now()
    repo.save_device(
        RaspberryScannerDevice(
            device_id="pi-a",
            client_id="client-a",
            display_name="Pi A",
            token_hash=hash_raspberry_device_token(token_a),
            created_at=now,
            updated_at=now,
        )
    )
    container = get_app_container()
    with patch.object(container, "get_raspberry_scanner_repo", lambda: repo):
        resp = client.get(
            "/api/v3/raspberry/inventories",
            params={"client_id": "client-b"},
            headers={"X-Device-Token": token_a, "X-Device-Id": "pi-a"},
        )
    assert resp.status_code == 404, resp.text


def test_per_device_can_list_own_client_inventories_when_authorized() -> None:
    repo = MemoryRaspberryScannerRepository()
    token_a = "device-a-own-client-token-value!!!"
    now = _now()
    repo.save_device(
        RaspberryScannerDevice(
            device_id="pi-a",
            client_id="client-a",
            display_name="Pi A",
            token_hash=hash_raspberry_device_token(token_a),
            created_at=now,
            updated_at=now,
        )
    )
    clients = MemoryClientRepository()
    inventories = MemoryInventoryRepository()
    clients.save(
        Client(
            id="client-a",
            name="A",
            status=ClientStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
    )
    inventories.save(
        Inventory(
            id="inv-a",
            name="Warehouse",
            status=InventoryStatus.DRAFT,
            created_at=now,
            updated_at=now,
            client_id="client-a",
        )
    )
    list_uc = ListRaspberryInventoriesUseCase(
        client_repo=clients,
        inventory_repo=inventories,
    )
    container = get_app_container()
    app.dependency_overrides[get_list_raspberry_inventories_use_case] = lambda: list_uc
    with patch.object(container, "get_raspberry_scanner_repo", lambda: repo):
        try:
            resp = client.get(
                "/api/v3/raspberry/inventories",
                params={"client_id": "client-a"},
                headers={"X-Device-Token": token_a, "X-Device-Id": "pi-a"},
            )
        finally:
            app.dependency_overrides.pop(get_list_raspberry_inventories_use_case, None)
    assert resp.status_code == 200, resp.text
    items = resp.json().get("items") or []
    assert len(items) == 1
    assert items[0]["id"] == "inv-a"
