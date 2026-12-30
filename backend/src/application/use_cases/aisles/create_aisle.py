"""
CreateAisle use case — v3.0 (Épica 3).

Creates an aisle in an inventory. Fails if inventory does not exist or code is duplicate within that inventory.
Raises application exceptions for API to map to 404/409.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from src.application.errors import (
    ClientSupplierClientMismatchError,
    ClientSupplierNotFoundError,
    ClientSupplierRequiredForAisleError,
    DuplicateAisleCodeError,
    InventoryClientRequiredForAisleError,
    InventoryNotFoundError,
)
from src.application.ports.clock import Clock
from src.application.ports.repositories import (
    AisleRepository,
    ClientSupplierRepository,
    InventoryRepository,
)
from src.application.services.inventory_status_reconciler import InventoryStatusReconciler
from src.domain.aisle.entities import Aisle, AisleStatus


@dataclass
class CreateAisleCommand:
    inventory_id: str
    code: str
    client_supplier_id: str | None = None
    """When true, allow creating an aisle without client_supplier_id (scanner free-aisle import)."""
    allow_unassigned_client_supplier: bool = False


class CreateAisleUseCase:
    def __init__(
        self,
        inventory_repo: InventoryRepository,
        aisle_repo: AisleRepository,
        client_supplier_repo: ClientSupplierRepository,
        clock: Clock,
        status_reconciler: InventoryStatusReconciler,
    ) -> None:
        self._inventory_repo = inventory_repo
        self._aisle_repo = aisle_repo
        self._client_supplier_repo = client_supplier_repo
        self._clock = clock
        self._status_reconciler = status_reconciler

    def execute(self, command: CreateAisleCommand) -> Aisle:
        code = (command.code or "").strip()
        inventory = self._inventory_repo.get_by_id(command.inventory_id)
        if inventory is None:
            raise InventoryNotFoundError(f"Inventory not found: {command.inventory_id}")

        existing = self._aisle_repo.get_by_inventory_and_code(command.inventory_id, code)
        if existing is not None:
            raise DuplicateAisleCodeError(
                f"An aisle with code {code!r} already exists in this inventory"
            )

        raw_supplier = command.client_supplier_id
        client_supplier_id = raw_supplier.strip() if raw_supplier is not None else None

        inv_client_id = inventory.client_id
        if inv_client_id is None:
            raise InventoryClientRequiredForAisleError(
                "Inventory must be associated with a client before creating aisles"
            )

        if not client_supplier_id:
            if command.allow_unassigned_client_supplier:
                client_supplier_id = None
            else:
                raise ClientSupplierRequiredForAisleError(
                    "Client supplier is required for new aisles when the inventory has a client"
                )

        if not client_supplier_id:
            now = self._clock.now()
            aisle = Aisle(
                id=str(uuid4()),
                inventory_id=command.inventory_id,
                code=code,
                status=AisleStatus.CREATED,
                client_supplier_id=None,
                created_at=now,
                updated_at=now,
            )
            self._aisle_repo.save(aisle)
            self._status_reconciler.reconcile(command.inventory_id)
            return aisle

        supplier = self._client_supplier_repo.get_by_id(client_supplier_id)
        if supplier is None:
            raise ClientSupplierNotFoundError(f"Client supplier not found: {client_supplier_id}")
        if supplier.client_id != inv_client_id:
            raise ClientSupplierClientMismatchError(
                "Client supplier does not belong to the inventory client"
            )

        now = self._clock.now()
        aisle = Aisle(
            id=str(uuid4()),
            inventory_id=command.inventory_id,
            code=code,
            status=AisleStatus.CREATED,
            created_at=now,
            updated_at=now,
            client_supplier_id=client_supplier_id,
        )
        self._aisle_repo.save(aisle)
        self._status_reconciler.reconcile(command.inventory_id)
        return aisle
