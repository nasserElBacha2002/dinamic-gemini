"""Resolve inventory/aisle UUIDs for a captured aisle code from durable local config."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from durable_io import fsync_directory

LOGGER = logging.getLogger(__name__)


class InventoryContextError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ResolvedInventoryAisle:
    inventory_id: str
    aisle_id: str
    aisle_code: str


@dataclass(frozen=True)
class InventoryOperationalConfig:
    inventory_id: str
    aisles: tuple[tuple[str, str], ...]  # (aisle_code, aisle_id)
    client_id: str | None = None

    @classmethod
    def from_dict(cls, data: Any) -> InventoryOperationalConfig:
        if not isinstance(data, dict):
            raise InventoryContextError(
                "INVENTORY_CONTEXT_INVALID",
                "inventory context must be a JSON object",
            )
        inventory_id = str(data.get("inventory_id") or "").strip()
        if not inventory_id:
            raise InventoryContextError(
                "INVENTORY_CONTEXT_INVALID",
                "inventory_id is required",
            )
        client_raw = data.get("client_id")
        client_id = str(client_raw).strip() if client_raw is not None else ""
        raw_aisles = data.get("aisles")
        if not isinstance(raw_aisles, list):
            raise InventoryContextError(
                "INVENTORY_CONTEXT_INVALID",
                "aisles must be an array",
            )
        if not raw_aisles:
            return cls(
                inventory_id=inventory_id,
                aisles=(),
                client_id=client_id or None,
            )
        pairs: list[tuple[str, str]] = []
        seen_codes: set[str] = set()
        for row in raw_aisles:
            if not isinstance(row, dict):
                raise InventoryContextError(
                    "INVENTORY_CONTEXT_INVALID",
                    "aisle entry must be an object",
                )
            aisle_id = str(row.get("aisle_id") or "").strip()
            aisle_code = str(row.get("aisle_code") or "").strip()
            if not aisle_id or not aisle_code:
                raise InventoryContextError(
                    "INVENTORY_CONTEXT_INVALID",
                    "each aisle requires aisle_id and aisle_code",
                )
            normalized = aisle_code.casefold()
            if normalized in seen_codes:
                raise InventoryContextError(
                    "INVENTORY_CONTEXT_INVALID",
                    f"duplicate aisle_code in context: {aisle_code}",
                )
            seen_codes.add(normalized)
            pairs.append((aisle_code, aisle_id))
        return cls(
            inventory_id=inventory_id,
            aisles=tuple(pairs),
            client_id=client_id or None,
        )

    def resolve_aisle(self, aisle_code: str) -> ResolvedInventoryAisle:
        target = aisle_code.strip()
        if not target:
            raise InventoryContextError("AISLE_CODE_REQUIRED", "aisle_code is required")
        for code, aisle_id in self.aisles:
            if code == target:
                return ResolvedInventoryAisle(
                    inventory_id=self.inventory_id,
                    aisle_id=aisle_id,
                    aisle_code=code,
                )
        raise InventoryContextError(
            "AISLE_NOT_IN_INVENTORY_CONTEXT",
            f"aisle_code {target!r} is not configured for inventory {self.inventory_id}",
        )


_CAPTURE_CONTEXT_LOCK = threading.Lock()
_FROZEN_OPERATIONAL_CONTEXT: InventoryOperationalConfig | None = None
_FROZEN_CONTEXT_REVISION: str | None = None


def frozen_operational_context_archive_directory() -> Path:
    return default_export_directory().parent / "frozen-inventory-contexts"


def _operational_context_payload(config: InventoryOperationalConfig) -> dict[str, object]:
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


def operational_context_fingerprint(config: InventoryOperationalConfig) -> str:
    canonical = json.dumps(
        _operational_context_payload(config),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def archive_frozen_operational_context(config: InventoryOperationalConfig) -> str:
    revision = operational_context_fingerprint(config)
    directory = frozen_operational_context_archive_directory()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{revision}.json"
    payload = json.dumps(
        _operational_context_payload(config),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    if target.is_file():
        try:
            existing = target.read_text(encoding="utf-8")
        except OSError as exc:
            LOGGER.warning(
                "frozen inventory context archive unreadable %s: %s",
                target,
                exc,
            )
            return revision
        if existing != payload:
            LOGGER.error(
                "frozen inventory context archive %s content drift (fingerprint %s)",
                target,
                revision,
            )
        return revision
    fd, temp_name = tempfile.mkstemp(prefix=f".{revision}.", dir=directory)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
        fsync_directory(directory)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
    return revision


def load_archived_operational_context(revision: str) -> InventoryOperationalConfig | None:
    wanted = (revision or "").strip()
    if not wanted:
        return None
    path = frozen_operational_context_archive_directory() / f"{wanted}.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    try:
        return InventoryOperationalConfig.from_dict(data)
    except InventoryContextError:
        return None


def begin_frozen_operational_context(config: InventoryOperationalConfig) -> str:
    revision = archive_frozen_operational_context(config)
    with _CAPTURE_CONTEXT_LOCK:
        global _FROZEN_OPERATIONAL_CONTEXT, _FROZEN_CONTEXT_REVISION
        _FROZEN_OPERATIONAL_CONTEXT = config
        _FROZEN_CONTEXT_REVISION = revision
    return revision


def clear_frozen_operational_context() -> None:
    with _CAPTURE_CONTEXT_LOCK:
        global _FROZEN_OPERATIONAL_CONTEXT, _FROZEN_CONTEXT_REVISION
        _FROZEN_OPERATIONAL_CONTEXT = None
        _FROZEN_CONTEXT_REVISION = None


def peek_frozen_operational_context() -> InventoryOperationalConfig | None:
    with _CAPTURE_CONTEXT_LOCK:
        return _FROZEN_OPERATIONAL_CONTEXT


def capture_selection_extensions() -> dict[str, object]:
    with _CAPTURE_CONTEXT_LOCK:
        frozen = _FROZEN_OPERATIONAL_CONTEXT
        revision = _FROZEN_CONTEXT_REVISION
    if frozen is None or not revision:
        return {}
    return {
        "capture_inventory_context_revision": revision,
        "capture_inventory_id": frozen.inventory_id,
    }


def _archived_context_candidates_for_inventory(
    inventory_id: str,
) -> list[InventoryOperationalConfig]:
    target = (inventory_id or "").strip()
    if not target:
        return []
    directory = frozen_operational_context_archive_directory()
    if not directory.is_dir():
        return []
    matches: list[InventoryOperationalConfig] = []
    for path in sorted(directory.glob("*.json")):
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
            config = InventoryOperationalConfig.from_dict(data)
        except (OSError, json.JSONDecodeError, InventoryContextError):
            continue
        if config.inventory_id == target:
            matches.append(config)
    return matches


def restore_frozen_operational_context_from_selection(
    selection_payload: dict[str, object],
) -> dict[str, object]:
    global _FROZEN_OPERATIONAL_CONTEXT, _FROZEN_CONTEXT_REVISION
    revision_raw = selection_payload.get("capture_inventory_context_revision")
    revision = str(revision_raw).strip() if revision_raw else ""
    if not revision:
        inventory_raw = selection_payload.get("capture_inventory_id")
        inventory_id = str(inventory_raw).strip() if inventory_raw else ""
        candidates = _archived_context_candidates_for_inventory(inventory_id)
        if len(candidates) == 1:
            config = candidates[0]
            revision = operational_context_fingerprint(config)
            LOGGER.warning(
                "active capture restore inferred inventory context revision %s "
                "from single archive for inventory %s",
                revision,
                inventory_id,
            )
            with _CAPTURE_CONTEXT_LOCK:
                _FROZEN_OPERATIONAL_CONTEXT = config
                _FROZEN_CONTEXT_REVISION = revision
            return {
                "inventory_context_restored": True,
                "capture_inventory_context_revision": revision,
                "inventory_id": config.inventory_id,
                "reason": "CAPTURE_INVENTORY_CONTEXT_INFERRED_FROM_ARCHIVE",
            }
        if len(candidates) > 1:
            LOGGER.error(
                "active capture restore ambiguous archives for inventory %s",
                inventory_id,
            )
            return {
                "inventory_context_restored": False,
                "reason": "CAPTURE_INVENTORY_CONTEXT_ARCHIVE_AMBIGUOUS",
                "capture_inventory_id": inventory_id,
            }
        LOGGER.warning(
            "active capture restore missing capture_inventory_context_revision"
        )
        return {
            "inventory_context_restored": False,
            "reason": "CAPTURE_INVENTORY_CONTEXT_REVISION_MISSING",
            "capture_inventory_id": inventory_id or None,
        }
    config = load_archived_operational_context(revision)
    if config is None:
        LOGGER.error(
            "archived inventory context %s unavailable after restart",
            revision,
        )
        return {
            "inventory_context_restored": False,
            "reason": "CAPTURE_INVENTORY_CONTEXT_UNAVAILABLE",
            "capture_inventory_context_revision": revision,
        }
    with _CAPTURE_CONTEXT_LOCK:
        _FROZEN_OPERATIONAL_CONTEXT = config
        _FROZEN_CONTEXT_REVISION = revision
    return {
        "inventory_context_restored": True,
        "capture_inventory_context_revision": revision,
        "inventory_id": config.inventory_id,
    }


def default_export_directory() -> Path:
    return Path(
        os.environ.get(
            "DINAMIC_EXPORT_DIRECTORY",
            "/var/lib/dinamic-raspberry-scanner/exports",
        )
    )


def inventory_context_path() -> Path:
    """Durable inventory context file; override with DINAMIC_INVENTORY_CONTEXT_PATH."""
    raw = (
        os.environ.get("DINAMIC_INVENTORY_CONTEXT_PATH")
        or os.environ.get("DINAMIC_INVENTORY_CONFIG_PATH")
        or ""
    ).strip()
    if raw:
        return Path(raw)
    return default_export_directory().parent / "inventory-context.json"


def inventory_context_path_from_environment() -> Path:
    """Alias for :func:`inventory_context_path` (default path under local storage)."""
    return inventory_context_path()


def _device_sync_credentials() -> tuple[str, str] | None:
    base_url = (os.environ.get("DINAMIC_BACKEND_URL") or "").strip()
    device_token = (os.environ.get("DINAMIC_DEVICE_TOKEN") or "").strip()
    if base_url and device_token:
        return base_url, device_token
    return None


def _backend_url_configured() -> bool:
    return bool((os.environ.get("DINAMIC_BACKEND_URL") or "").strip())


_AUTH_ERROR_CODES = frozenset(
    {
        "INVENTORY_CONTEXT_AUTH_FAILED",
        "INVENTORY_CONTEXT_FORBIDDEN",
    }
)
_NO_CACHE_FALLBACK_CODES = _AUTH_ERROR_CODES | frozenset(
    {
        "INVENTORY_NOT_FOUND",
        "INVENTORY_CLIENT_MISMATCH",
        "INVENTORY_CLIENT_REQUIRED",
        "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
        "INVENTORY_CONTEXT_SYNC_FAILED",
    }
)


def _optional_env_inventory_id() -> str | None:
    inventory_id = (os.environ.get("DINAMIC_INVENTORY_ID") or "").strip()
    return inventory_id or None


def _cached_config_usable(
    cached: InventoryOperationalConfig | None,
    *,
    inventory_id: str | None,
    client_id: str | None,
) -> bool:
    if cached is None:
        return False
    if inventory_id and cached.inventory_id != inventory_id:
        return False
    if client_id and cached.client_id and cached.client_id != client_id:
        return False
    return True


def _offline_unavailable_error(*, had_unusable_cache: bool) -> InventoryContextError:
    if had_unusable_cache:
        return InventoryContextError(
            "INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
            "el contexto cacheado no corresponde al inventario o cliente "
            "seleccionado y no hay conexión para sincronizar uno nuevo",
        )
    return InventoryContextError(
        "INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
        "no hay contexto de inventario disponible offline; "
        "sincronizá un inventario estando en línea antes de operar sin conexión",
    )


def peek_inventory_operational_config(
    path: Path | None = None,
) -> InventoryOperationalConfig | None:
    """Return cached context without syncing. None if the file is absent."""
    from config.inventory_context_repository import InventoryContextRepository

    return InventoryContextRepository(path or inventory_context_path()).load()


def inventory_context_status() -> dict[str, object]:
    frozen = peek_frozen_operational_context()
    try:
        cached = peek_inventory_operational_config()
    except InventoryContextError as exc:
        return {
            "available": False,
            "inventory_id": None,
            "client_id": None,
            "aisle_count": 0,
            "error": exc.code,
            "message": str(exc),
            "capture_context_frozen": frozen is not None,
            "capture_inventory_id": frozen.inventory_id if frozen else None,
        }
    if cached is None:
        return {
            "available": False,
            "inventory_id": None,
            "client_id": None,
            "aisle_count": 0,
            "capture_context_frozen": frozen is not None,
            "capture_inventory_id": frozen.inventory_id if frozen else None,
        }
    return {
        "available": True,
        "inventory_id": cached.inventory_id,
        "client_id": cached.client_id,
        "aisle_count": len(cached.aisles),
        "source": "active_pointer",
        "capture_context_frozen": frozen is not None,
        "capture_inventory_id": frozen.inventory_id if frozen else None,
    }


def _operational_config_from_catalog(
    inventory_id: str,
    *,
    expected_client_id: str | None,
) -> InventoryOperationalConfig | None:
    from config.inventory_catalog import InventoryCatalogRepository, default_catalog_path

    config = InventoryCatalogRepository(default_catalog_path()).load().contexts.get(
        inventory_id.strip()
    )
    if config is None:
        return None
    expected = (expected_client_id or "").strip()
    if expected and config.client_id and config.client_id != expected:
        raise InventoryContextError(
            "INVENTORY_CLIENT_MISMATCH",
            "el inventario no pertenece al cliente seleccionado",
        )
    return config


def operational_config_for_capture_start(
    *,
    inventory_id: str | None,
    client_id: str | None,
) -> InventoryOperationalConfig:
    """Resolve inventory context offline-first without blocking on remote sync."""
    target_inventory = (inventory_id or "").strip() or None
    target_client = (client_id or "").strip() or None
    if target_inventory:
        if _catalog_local_provisional_inventory(target_inventory):
            return activate_inventory_context_from_catalog(
                target_inventory,
                expected_client_id=target_client,
            )
        catalog_config = _operational_config_from_catalog(
            target_inventory,
            expected_client_id=target_client,
        )
        if catalog_config is not None:
            return catalog_config
        cached = peek_inventory_operational_config()
        if _cached_config_usable(
            cached, inventory_id=target_inventory, client_id=target_client
        ):
            assert cached is not None
            return cached
        if _device_sync_credentials() is not None:
            try:
                return sync_inventory_context_from_backend(
                    inventory_id=target_inventory,
                    expected_client_id=target_client,
                )
            except InventoryContextError as exc:
                if exc.code in _CATALOG_FALLBACK_CODES:
                    return activate_inventory_context_from_catalog(
                        target_inventory,
                        expected_client_id=target_client,
                    )
                raise
        return activate_inventory_context_from_catalog(
            target_inventory,
            expected_client_id=target_client,
        )
    cached = peek_inventory_operational_config()
    if _cached_config_usable(cached, inventory_id=None, client_id=target_client):
        assert cached is not None
        return cached
    raise InventoryContextError(
        "INVENTORY_SELECTION_REQUIRED",
        "seleccioná un inventario antes de iniciar captura",
    )


def auto_sync_inventory_context_targets() -> tuple[str | None, str | None]:
    """Return (inventory_id, client_id) for background inventory-context sync."""
    frozen = peek_frozen_operational_context()
    if frozen is not None:
        return frozen.inventory_id, frozen.client_id
    try:
        cached = peek_inventory_operational_config()
    except InventoryContextError:
        cached = None
    if cached is not None:
        return cached.inventory_id, cached.client_id
    return _optional_env_inventory_id(), None


def load_inventory_operational_config(
    path: Path | None = None,
    *,
    inventory_id: str | None = None,
    client_id: str | None = None,
) -> InventoryOperationalConfig:
    from config.inventory_context_repository import InventoryContextRepository

    config_path = path or inventory_context_path()
    repo = InventoryContextRepository(config_path)
    cached = repo.load()
    requested_id = (inventory_id or "").strip() or None
    requested_client = (client_id or "").strip() or None

    if path is not None:
        if cached is None:
            raise InventoryContextError(
                "INVENTORY_CONTEXT_NOT_FOUND",
                f"inventory context file not found: {config_path}",
            )
        if not _cached_config_usable(
            cached, inventory_id=requested_id, client_id=requested_client
        ):
            raise InventoryContextError(
                "INVENTORY_CONTEXT_MISMATCH",
                "explicit inventory context does not match the requested inventory",
            )
        return cached

    cached_usable = _cached_config_usable(
        cached, inventory_id=requested_id, client_id=requested_client
    )
    credentials = _device_sync_credentials()
    target_id = requested_id
    if target_id is None and cached_usable and cached is not None:
        target_id = cached.inventory_id
    if target_id is None:
        target_id = _optional_env_inventory_id()

    if credentials is not None and target_id:
        try:
            return sync_inventory_context_from_backend(
                inventory_id=target_id,
                expected_client_id=requested_client,
            )
        except InventoryContextError as exc:
            if exc.code in _NO_CACHE_FALLBACK_CODES:
                raise
            if cached_usable and cached is not None:
                return cached
            raise

    if cached_usable and cached is not None:
        return cached

    if credentials is None:
        if _backend_url_configured():
            raise InventoryContextError(
                "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
                "DINAMIC_BACKEND_URL and DINAMIC_DEVICE_TOKEN are required",
            )
        raise _offline_unavailable_error(had_unusable_cache=cached is not None)

    raise InventoryContextError(
        "INVENTORY_SELECTION_REQUIRED",
        "seleccioná un inventario para sincronizar el contexto local",
    )


def resolve_inventory_aisle_for_capture(
    aisle_code: str,
    *,
    config: InventoryOperationalConfig | None = None,
    inventory_id: str | None = None,
    client_id: str | None = None,
) -> ResolvedInventoryAisle:
    operational = config or load_inventory_operational_config(
        inventory_id=inventory_id,
        client_id=client_id,
    )
    return operational.resolve_aisle(aisle_code)


def resolve_or_provision_aisle_for_capture(
    aisle_code: str,
    *,
    config: InventoryOperationalConfig | None = None,
    inventory_id: str | None = None,
    client_id: str | None = None,
) -> ResolvedInventoryAisle:
    """Bind aisle by context or provision a pending local aisle for later import."""
    from provisional_ids import PENDING_AISLE_ID

    frozen = peek_frozen_operational_context()
    if config is None and frozen is not None:
        target_inventory = (inventory_id or "").strip() or None
        if target_inventory and frozen.inventory_id != target_inventory:
            raise InventoryContextError(
                "INVENTORY_CONTEXT_MISMATCH",
                "el contexto congelado de captura no coincide con el inventario solicitado",
            )
        config = frozen

    if config is not None:
        try:
            return config.resolve_aisle(aisle_code)
        except InventoryContextError as exc:
            if exc.code != "AISLE_NOT_IN_INVENTORY_CONTEXT":
                raise
            return ResolvedInventoryAisle(
                inventory_id=config.inventory_id,
                aisle_id=PENDING_AISLE_ID,
                aisle_code=aisle_code.strip(),
            )

    target_inventory = (inventory_id or "").strip() or None
    target_client = (client_id or "").strip() or None
    operational: InventoryOperationalConfig | None = None
    try:
        operational = load_inventory_operational_config(
            inventory_id=target_inventory,
            client_id=target_client,
        )
    except InventoryContextError as exc:
        if exc.code not in {
            "INVENTORY_SELECTION_REQUIRED",
            "INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
        }:
            raise
        if not target_inventory:
            raise
        operational = activate_inventory_context_from_catalog(
            target_inventory,
            expected_client_id=target_client,
        )
    if operational is None:
        raise InventoryContextError(
            "INVENTORY_SELECTION_REQUIRED",
            "seleccioná un inventario antes de iniciar captura",
        )
    try:
        return operational.resolve_aisle(aisle_code)
    except InventoryContextError as exc:
        if exc.code != "AISLE_NOT_IN_INVENTORY_CONTEXT":
            raise
        return ResolvedInventoryAisle(
            inventory_id=operational.inventory_id,
            aisle_id=PENDING_AISLE_ID,
            aisle_code=aisle_code.strip(),
        )


def activate_inventory_context_from_catalog(
    inventory_id: str,
    *,
    expected_client_id: str | None = None,
) -> InventoryOperationalConfig:
    from config.inventory_catalog import (
        InventoryCatalogRepository,
        default_catalog_path,
    )
    from config.inventory_context_repository import InventoryContextRepository

    target = (inventory_id or "").strip()
    if not target:
        raise InventoryContextError(
            "INVENTORY_SELECTION_REQUIRED",
            "seleccioná un inventario para cargar el contexto local",
        )
    catalog = InventoryCatalogRepository(default_catalog_path()).load()
    config = catalog.contexts.get(target)
    if config is None:
        raise InventoryContextError(
            "INVENTORY_CONTEXT_NOT_FOUND",
            f"no hay contexto importado para el inventario {target}",
        )
    expected = (expected_client_id or "").strip()
    if expected and config.client_id and config.client_id != expected:
        raise InventoryContextError(
            "INVENTORY_CLIENT_MISMATCH",
            "el inventario no pertenece al cliente seleccionado",
        )
    InventoryContextRepository(inventory_context_path()).save(config)
    return config


_CATALOG_FALLBACK_CODES = frozenset(
    {
        "INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
        "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
        "INVENTORY_CONTEXT_SYNC_FAILED",
        "CLIENT_NOT_FOUND",
    }
)


def _catalog_local_provisional_inventory(inventory_id: str) -> bool:
    from config.inventory_catalog import (
        InventoryCatalogRepository,
        default_catalog_path,
    )

    entry = InventoryCatalogRepository(default_catalog_path()).load().inventories.get(
        inventory_id.strip()
    )
    return entry is not None and entry.status == "local_provisional"


def sync_or_load_inventory_context(
    inventory_id: str,
    *,
    expected_client_id: str | None = None,
) -> InventoryOperationalConfig:
    if _catalog_local_provisional_inventory(inventory_id):
        return activate_inventory_context_from_catalog(
            inventory_id,
            expected_client_id=expected_client_id,
        )
    if _device_sync_credentials() is None:
        return activate_inventory_context_from_catalog(
            inventory_id,
            expected_client_id=expected_client_id,
        )
    try:
        return sync_inventory_context_from_backend(
            inventory_id=inventory_id,
            expected_client_id=expected_client_id,
        )
    except InventoryContextError as exc:
        if exc.code in _CATALOG_FALLBACK_CODES:
            return activate_inventory_context_from_catalog(
                inventory_id,
                expected_client_id=expected_client_id,
            )
        raise


def sync_inventory_context_from_backend(
    inventory_id: str | None = None,
    *,
    expected_client_id: str | None = None,
) -> InventoryOperationalConfig:
    """Fetch aisle bindings from v3 recognition-config and persist locally as cache."""
    from config.inventory_context_repository import InventoryContextRepository
    from config.inventory_context_sync import (
        InventoryContextBackendClient,
        InventoryContextSyncError,
    )

    credentials = _device_sync_credentials()
    if credentials is None:
        raise InventoryContextError(
            "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
            "DINAMIC_BACKEND_URL and DINAMIC_DEVICE_TOKEN are required",
        )
    base_url, device_token = credentials
    target = (inventory_id or "").strip()
    if not target:
        cached = peek_inventory_operational_config()
        if cached is not None:
            target = cached.inventory_id
    if not target:
        target = _optional_env_inventory_id() or ""
    if not target:
        raise InventoryContextError(
            "INVENTORY_CONTEXT_SYNC_NOT_CONFIGURED",
            "inventory_id is required to sync inventory context",
        )
    resolved_client = (expected_client_id or "").strip()
    if not resolved_client:
        cached = peek_inventory_operational_config()
        if cached is not None and cached.client_id:
            resolved_client = cached.client_id
    if not resolved_client:
        raise InventoryContextError(
            "INVENTORY_CLIENT_REQUIRED",
            "client_id is required to sync inventory context",
        )
    client = InventoryContextBackendClient(base_url, device_token)
    try:
        config = client.fetch_operational_config(
            target,
            client_id=resolved_client,
        )
    except InventoryContextSyncError as exc:
        if exc.code in {
            "INVENTORY_CONTEXT_AUTH_FAILED",
            "INVENTORY_CONTEXT_FORBIDDEN",
            "INVENTORY_CLIENT_MISMATCH",
            "INVENTORY_NOT_FOUND",
        }:
            raise InventoryContextError(
                exc.code or "INVENTORY_CONTEXT_SYNC_FAILED",
                str(exc),
            ) from exc
        cached = peek_inventory_operational_config()
        if cached is not None and cached.inventory_id == target:
            return cached
        raise InventoryContextError(
            exc.code or "INVENTORY_CONTEXT_SYNC_FAILED",
            str(exc),
        ) from exc
    expected = (expected_client_id or "").strip()
    if expected and config.client_id and config.client_id != expected:
        raise InventoryContextError(
            "INVENTORY_CLIENT_MISMATCH",
            "el inventario sincronizado no pertenece al cliente seleccionado",
        )
    InventoryContextRepository(inventory_context_path()).save(config)
    return config
