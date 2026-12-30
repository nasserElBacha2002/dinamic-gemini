"""Local inventory list + per-inventory aisle context for offline operation."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config.inventory_context_sync import InventoryListEntry
from durable_io import fsync_directory
from inventory_context import InventoryContextError, InventoryOperationalConfig


CATALOG_SCHEMA_VERSION = 1


class InventoryCatalogError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class InventoryCatalogEntry:
    inventory_id: str
    name: str
    client_id: str
    status: str
    selectable: bool = True
    linked_backend_inventory_id: str | None = None

    @classmethod
    def from_dict(cls, data: Any) -> InventoryCatalogEntry:
        if not isinstance(data, dict):
            raise InventoryCatalogError(
                "CATALOG_INVALID",
                "inventory entry must be an object",
            )
        inventory_id = str(data.get("id") or data.get("inventory_id") or "").strip()
        name = str(data.get("name") or "").strip()
        client_id = str(data.get("client_id") or "").strip()
        status = str(data.get("status") or "imported").strip()
        selectable_raw = data.get("selectable")
        selectable = True if selectable_raw is None else bool(selectable_raw)
        linked_raw = data.get("linked_backend_inventory_id")
        linked_backend_inventory_id = (
            str(linked_raw).strip() if linked_raw is not None and str(linked_raw).strip() else None
        )
        if not inventory_id or not client_id:
            raise InventoryCatalogError(
                "CATALOG_INVALID",
                "inventory requires id and client_id",
            )
        return cls(
            inventory_id=inventory_id,
            name=name or inventory_id,
            client_id=client_id,
            status=status or "imported",
            selectable=selectable,
            linked_backend_inventory_id=linked_backend_inventory_id,
        )

    def as_dict(self) -> dict[str, object]:
        body: dict[str, object] = {
            "id": self.inventory_id,
            "name": self.name,
            "client_id": self.client_id,
            "status": self.status,
        }
        if not self.selectable:
            body["selectable"] = False
        if self.linked_backend_inventory_id:
            body["linked_backend_inventory_id"] = self.linked_backend_inventory_id
        return body


@dataclass
class InventoryCatalogDocument:
    catalog_schema_version: int
    inventories: dict[str, InventoryCatalogEntry]
    contexts: dict[str, InventoryOperationalConfig]

    @classmethod
    def empty(cls) -> InventoryCatalogDocument:
        return cls(
            catalog_schema_version=CATALOG_SCHEMA_VERSION,
            inventories={},
            contexts={},
        )

    @classmethod
    def from_dict(cls, data: Any) -> InventoryCatalogDocument:
        if not isinstance(data, dict):
            raise InventoryCatalogError(
                "CATALOG_INVALID",
                "catalog document must be an object",
            )
        version = data.get("catalog_schema_version")
        if version != CATALOG_SCHEMA_VERSION:
            raise InventoryCatalogError(
                "CATALOG_UNSUPPORTED_SCHEMA",
                f"unsupported catalog_schema_version: {version}",
            )
        raw_inventories = data.get("inventories")
        raw_contexts = data.get("contexts")
        if not isinstance(raw_inventories, dict):
            raise InventoryCatalogError(
                "CATALOG_INVALID",
                "inventories must be an object",
            )
        if not isinstance(raw_contexts, dict):
            raise InventoryCatalogError(
                "CATALOG_INVALID",
                "contexts must be an object",
            )
        inventories: dict[str, InventoryCatalogEntry] = {}
        for key, row in raw_inventories.items():
            entry = InventoryCatalogEntry.from_dict(row)
            inventories[entry.inventory_id] = entry
        contexts: dict[str, InventoryOperationalConfig] = {}
        for inventory_id, row in raw_contexts.items():
            try:
                config = InventoryOperationalConfig.from_dict(row)
            except InventoryContextError as exc:
                raise InventoryCatalogError(exc.code, str(exc)) from exc
            contexts[str(inventory_id).strip()] = config
        return cls(
            catalog_schema_version=CATALOG_SCHEMA_VERSION,
            inventories=inventories,
            contexts=contexts,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "catalog_schema_version": self.catalog_schema_version,
            "inventories": {
                key: entry.as_dict()
                for key, entry in sorted(self.inventories.items())
            },
            "contexts": {
                key: _context_as_dict(config)
                for key, config in sorted(self.contexts.items())
            },
        }


def _context_as_dict(config: InventoryOperationalConfig) -> dict[str, object]:
    body: dict[str, object] = {
        "inventory_id": config.inventory_id,
        "aisles": [
            {"aisle_id": aisle_id, "aisle_code": aisle_code}
            for aisle_code, aisle_id in config.aisles
        ],
    }
    if config.client_id:
        body["client_id"] = config.client_id
    return body


def default_catalog_path() -> Path:
    raw = (os.environ.get("DINAMIC_INVENTORY_CATALOG_PATH") or "").strip()
    if raw:
        return Path(raw)
    from inventory_context import default_export_directory

    return default_export_directory().parent / "inventory-catalog.json"


class InventoryCatalogRepository:
    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> InventoryCatalogDocument:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return InventoryCatalogDocument.empty()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise InventoryCatalogError(
                "CATALOG_UNREADABLE",
                f"invalid catalog JSON: {exc}",
            ) from exc
        return InventoryCatalogDocument.from_dict(data)

    def save(self, document: InventoryCatalogDocument) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            document.as_dict(),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            dir=self._path.parent,
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self._path)
            fsync_directory(self._path.parent)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    def list_for_client(
        self,
        client_id: str,
        *,
        selectable_only: bool = True,
    ) -> tuple[InventoryListEntry, ...]:
        wanted = (client_id or "").strip()
        if not wanted:
            return ()
        document = self.load()
        items = [
            InventoryListEntry(
                inventory_id=entry.inventory_id,
                name=entry.name,
                client_id=entry.client_id,
                status=entry.status,
            )
            for entry in document.inventories.values()
            if entry.client_id == wanted
            and (not selectable_only or entry.selectable)
        ]
        return tuple(sorted(items, key=lambda row: row.name.casefold()))

    def register_local_inventory(
        self,
        *,
        client_id: str,
        name: str,
    ) -> InventoryCatalogEntry:
        wanted_client = (client_id or "").strip()
        label = (name or "").strip()
        if not wanted_client:
            raise InventoryCatalogError(
                "INVENTORY_CLIENT_REQUIRED",
                "client_id is required",
            )
        if not label:
            raise InventoryCatalogError(
                "INVENTORY_NAME_REQUIRED",
                "inventory name is required",
            )
        inventory_id = str(uuid.uuid4())
        entry = InventoryCatalogEntry(
            inventory_id=inventory_id,
            name=label,
            client_id=wanted_client,
            status="local_provisional",
            selectable=True,
        )
        context = InventoryOperationalConfig(
            inventory_id=inventory_id,
            aisles=(),
            client_id=wanted_client,
        )
        document = self.load()
        document.inventories[inventory_id] = entry
        document.contexts[inventory_id] = context
        self.save(document)
        return entry


def merge_inventory_list_items(
    *,
    catalog_items: list[dict[str, str | None]],
    remote_items: list[dict[str, str | None]] | None,
) -> list[dict[str, str | None]]:
    """Merge catalog and backend rows by stable inventory id for selection UI."""
    if remote_items is None:
        return _sorted_inventory_rows(
            [
                dict(row)
                for row in catalog_items
                if row.get("selectable", True) is not False
                and str(row.get("id") or "").strip()
            ]
        )

    merged: dict[str, dict[str, str | None]] = {}
    catalog_by_id: dict[str, dict[str, str | None]] = {}
    for row in catalog_items:
        inventory_id = str(row.get("id") or "").strip()
        if inventory_id:
            catalog_by_id[inventory_id] = dict(row)

    for row in remote_items:
        inventory_id = str(row.get("id") or "").strip()
        if not inventory_id:
            continue
        existing = catalog_by_id.get(inventory_id)
        if existing is not None and existing.get("status") == "local_provisional":
            merged[inventory_id] = {
                **dict(row),
                "status": "local_provisional",
                "name": existing.get("name") or row.get("name"),
            }
        else:
            merged[inventory_id] = dict(row)

    for inventory_id, row in catalog_by_id.items():
        if inventory_id in merged:
            continue
        if row.get("status") != "local_provisional":
            continue
        if row.get("selectable", True) is False:
            continue
        merged[inventory_id] = dict(row)

    linked_pairs = [
        (row.get("id"), row.get("linked_backend_inventory_id"))
        for row in catalog_by_id.values()
        if row.get("status") == "local_provisional"
        and row.get("linked_backend_inventory_id")
    ]
    for provisional_id, backend_id in linked_pairs:
        provisional_key = str(provisional_id or "").strip()
        backend_key = str(backend_id or "").strip()
        if not provisional_key or not backend_key:
            continue
        if backend_key in merged and provisional_key in merged:
            merged.pop(provisional_key, None)

    return _sorted_inventory_rows(list(merged.values()))


def _sorted_inventory_rows(
    rows: list[dict[str, str | None]],
) -> list[dict[str, str | None]]:
    keyed: dict[str, dict[str, str | None]] = {}
    for row in rows:
        inventory_id = str(row.get("id") or "").strip()
        if inventory_id:
            keyed[inventory_id] = row
    return [
        keyed[key]
        for key in sorted(
            keyed.keys(),
            key=lambda value: (keyed[value].get("name") or value).casefold(),
        )
    ]


def merge_catalog_documents(
    base: InventoryCatalogDocument,
    incoming: InventoryCatalogDocument,
) -> tuple[InventoryCatalogDocument, dict[str, int]]:
    inventories = dict(base.inventories)
    contexts = dict(base.contexts)
    stats = {
        "inventories_added": 0,
        "inventories_updated": 0,
        "contexts_added": 0,
        "contexts_updated": 0,
    }
    for entry in incoming.inventories.values():
        existing = inventories.get(entry.inventory_id)
        if existing is not None and existing.status == "local_provisional":
            stats["inventories_updated"] += 1
            inventories[entry.inventory_id] = InventoryCatalogEntry(
                inventory_id=entry.inventory_id,
                name=existing.name or entry.name,
                client_id=existing.client_id,
                status="local_provisional",
                selectable=True,
                linked_backend_inventory_id=existing.linked_backend_inventory_id,
            )
            continue
        if entry.inventory_id in inventories:
            stats["inventories_updated"] += 1
        else:
            stats["inventories_added"] += 1
        inventories[entry.inventory_id] = entry
    for inventory_id, config in incoming.contexts.items():
        if inventory_id in contexts:
            stats["contexts_updated"] += 1
        else:
            stats["contexts_added"] += 1
        contexts[inventory_id] = config
    merged = InventoryCatalogDocument(
        catalog_schema_version=CATALOG_SCHEMA_VERSION,
        inventories=inventories,
        contexts=contexts,
    )
    return merged, stats


@dataclass(frozen=True)
class CatalogReconcileStats:
    inventories_added: int = 0
    inventories_updated: int = 0
    inventories_retired_from_selection: int = 0
    inventories_reactivated: int = 0


def reconcile_client_inventories(
    document: InventoryCatalogDocument,
    *,
    client_id: str,
    remote_items: tuple[InventoryListEntry, ...],
    protected_inventory_ids: frozenset[str],
) -> tuple[InventoryCatalogDocument, CatalogReconcileStats]:
    """Apply an authoritative backend list for one client without deleting history."""
    wanted_client = (client_id or "").strip()
    if not wanted_client:
        return document, CatalogReconcileStats()

    remote_by_id = {
        entry.inventory_id: entry
        for entry in remote_items
        if (entry.client_id or "").strip() in {"", wanted_client}
    }
    inventories = dict(document.inventories)
    stats = CatalogReconcileStats()

    for remote in remote_by_id.values():
        existing = inventories.get(remote.inventory_id)
        remote_status = (remote.status or "imported").strip() or "imported"
        if existing is None:
            inventories[remote.inventory_id] = InventoryCatalogEntry(
                inventory_id=remote.inventory_id,
                name=remote.name or remote.inventory_id,
                client_id=wanted_client,
                status=remote_status,
                selectable=True,
            )
            stats = CatalogReconcileStats(
                inventories_added=stats.inventories_added + 1,
                inventories_updated=stats.inventories_updated,
                inventories_retired_from_selection=stats.inventories_retired_from_selection,
                inventories_reactivated=stats.inventories_reactivated,
            )
            continue
        if existing.client_id != wanted_client:
            continue
        if existing.status == "local_provisional":
            inventories[remote.inventory_id] = InventoryCatalogEntry(
                inventory_id=existing.inventory_id,
                name=remote.name or existing.name,
                client_id=existing.client_id,
                status=remote_status,
                selectable=True,
                linked_backend_inventory_id=None,
            )
            stats = CatalogReconcileStats(
                inventories_added=stats.inventories_added,
                inventories_updated=stats.inventories_updated + 1,
                inventories_retired_from_selection=stats.inventories_retired_from_selection,
                inventories_reactivated=stats.inventories_reactivated,
            )
            continue
        reactivated = not existing.selectable
        inventories[remote.inventory_id] = InventoryCatalogEntry(
            inventory_id=existing.inventory_id,
            name=remote.name or existing.name,
            client_id=existing.client_id,
            status=remote_status,
            selectable=True,
            linked_backend_inventory_id=existing.linked_backend_inventory_id,
        )
        stats = CatalogReconcileStats(
            inventories_added=stats.inventories_added,
            inventories_updated=stats.inventories_updated + 1,
            inventories_retired_from_selection=stats.inventories_retired_from_selection,
            inventories_reactivated=stats.inventories_reactivated + (1 if reactivated else 0),
        )

    for inventory_id, entry in list(inventories.items()):
        if entry.client_id != wanted_client:
            continue
        if inventory_id in remote_by_id:
            continue
        if inventory_id in protected_inventory_ids:
            continue
        if entry.status == "local_provisional":
            continue
        if not entry.selectable:
            continue
        inventories[inventory_id] = InventoryCatalogEntry(
            inventory_id=entry.inventory_id,
            name=entry.name,
            client_id=entry.client_id,
            status=entry.status,
            selectable=False,
            linked_backend_inventory_id=entry.linked_backend_inventory_id,
        )
        stats = CatalogReconcileStats(
            inventories_added=stats.inventories_added,
            inventories_updated=stats.inventories_updated,
            inventories_retired_from_selection=stats.inventories_retired_from_selection + 1,
            inventories_reactivated=stats.inventories_reactivated,
        )

    return (
        InventoryCatalogDocument(
            catalog_schema_version=document.catalog_schema_version,
            inventories=inventories,
            contexts=dict(document.contexts),
        ),
        stats,
    )


def catalog_inventory_selectable(
    repository: InventoryCatalogRepository,
    *,
    inventory_id: str,
    client_id: str | None = None,
) -> bool:
    wanted_id = (inventory_id or "").strip()
    if not wanted_id:
        return False
    try:
        entry = repository.load().inventories.get(wanted_id)
    except (InventoryCatalogError, OSError):
        return False
    if entry is None:
        return True
    if client_id and entry.client_id != client_id.strip():
        return False
    return entry.selectable


def catalog_entry_as_list_row(entry: InventoryCatalogEntry) -> dict[str, str | None]:
    row: dict[str, str | None] = {
        "id": entry.inventory_id,
        "name": entry.name,
        "client_id": entry.client_id,
        "status": entry.status,
    }
    if not entry.selectable:
        row["selectable"] = False  # type: ignore[assignment]
    if entry.linked_backend_inventory_id:
        row["linked_backend_inventory_id"] = entry.linked_backend_inventory_id
    return row
