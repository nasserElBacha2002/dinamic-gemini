"""Sync inventory aisle bindings from Raspberry device APIs."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from inventory_context import InventoryContextError, InventoryOperationalConfig


class InventoryContextSyncError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        code: str | None = None,
    ) -> None:
        self.http_status = http_status
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class InventoryListEntry:
    inventory_id: str
    name: str
    client_id: str | None
    status: str


@dataclass(frozen=True)
class InventoryListFetchResult:
    items: tuple[InventoryListEntry, ...]
    complete: bool


def operational_config_from_recognition_bundle(data: Any) -> InventoryOperationalConfig:
    if not isinstance(data, dict):
        raise InventoryContextSyncError("recognition-config response must be a JSON object")
    inventory_id = str(data.get("inventory_id") or "").strip()
    if not inventory_id:
        raise InventoryContextSyncError("recognition-config missing inventory_id")
    client_id = str(data.get("client_id") or "").strip() or None
    raw_aisles = data.get("aisles")
    if not isinstance(raw_aisles, list) or not raw_aisles:
        raise InventoryContextSyncError("recognition-config missing aisles")
    aisles: list[dict[str, str]] = []
    for row in raw_aisles:
        if not isinstance(row, dict):
            continue
        aisle_id = str(row.get("aisle_id") or "").strip()
        aisle_code = str(row.get("aisle_code") or "").strip()
        if aisle_id and aisle_code:
            aisles.append({"aisle_id": aisle_id, "aisle_code": aisle_code})
    if not aisles:
        raise InventoryContextSyncError("recognition-config has no aisle_id/aisle_code rows")
    payload: dict[str, Any] = {"inventory_id": inventory_id, "aisles": aisles}
    if client_id:
        payload["client_id"] = client_id
    return InventoryOperationalConfig.from_dict(payload)


class InventoryContextBackendClient:
    """Device-token client for Raspberry inventory endpoints (X-Device-Token)."""

    def __init__(
        self,
        base_url: str,
        device_token: str,
        *,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._device_token = device_token.strip()
        self._timeout_seconds = timeout_seconds

    def fetch_operational_config(
        self,
        inventory_id: str,
        *,
        client_id: str | None = None,
    ) -> InventoryOperationalConfig:
        wanted_client = (client_id or "").strip()
        if not wanted_client:
            raise InventoryContextSyncError(
                "client_id is required to sync inventory recognition-config",
                code="INVENTORY_CLIENT_REQUIRED",
            )
        url = (
            f"{self._base_url}/api/v3/raspberry/inventories/"
            f"{urllib.parse.quote(inventory_id, safe='')}/recognition-config"
            f"?{urllib.parse.urlencode({'client_id': wanted_client})}"
        )
        data = self._get_json(url)
        try:
            return operational_config_from_recognition_bundle(data)
        except InventoryContextError as exc:
            raise InventoryContextSyncError(str(exc)) from exc

    def list_inventories(self, *, client_id: str) -> tuple[InventoryListEntry, ...]:
        return self.fetch_inventories_for_client(client_id=client_id).items

    def fetch_inventories_for_client(self, *, client_id: str) -> InventoryListFetchResult:
        wanted = (client_id or "").strip()
        if not wanted:
            raise InventoryContextSyncError(
                "client_id is required to list inventories",
                code="INVENTORY_CLIENT_REQUIRED",
            )
        collected_by_id: dict[str, InventoryListEntry] = {}
        cursor: str | None = None
        seen_cursors: set[str] = set()
        page_guard = 0
        while True:
            page_guard += 1
            if page_guard > 256:
                return InventoryListFetchResult(
                    items=tuple(collected_by_id.values()),
                    complete=False,
                )
            query_params: dict[str, str] = {"client_id": wanted}
            if cursor:
                query_params["cursor"] = cursor
            query = urllib.parse.urlencode(query_params)
            data = self._get_json(
                f"{self._base_url}/api/v3/raspberry/inventories?{query}"
            )
            if not isinstance(data, dict):
                raise InventoryContextSyncError(
                    "inventory list response must be a JSON object"
                )
            raw_items = data.get("items")
            if not isinstance(raw_items, list):
                raise InventoryContextSyncError("inventory list missing items")
            for row in raw_items:
                entry = _inventory_list_entry(row, expected_client_id=wanted)
                existing = collected_by_id.get(entry.inventory_id)
                if existing is not None:
                    if not _inventory_entries_equivalent(existing, entry):
                        raise InventoryContextSyncError(
                            f"contradicting duplicate inventory list row for {entry.inventory_id}",
                            code="INVENTORY_LIST_DUPLICATE_CONFLICT",
                        )
                    continue
                collected_by_id[entry.inventory_id] = entry
            has_more, next_cursor = _validate_inventory_list_page_footer(data)
            if has_more is False:
                return InventoryListFetchResult(
                    items=tuple(collected_by_id.values()),
                    complete=True,
                )
            if next_cursor:
                next_value = next_cursor
                if next_value in seen_cursors:
                    return InventoryListFetchResult(
                        items=tuple(collected_by_id.values()),
                        complete=False,
                    )
                seen_cursors.add(next_value)
                cursor = next_value
                continue
            if has_more is True:
                return InventoryListFetchResult(
                    items=tuple(collected_by_id.values()),
                    complete=False,
                )
            return InventoryListFetchResult(
                items=tuple(collected_by_id.values()),
                complete=True,
            )

    def probe_backend_api(self) -> None:
        """Lightweight authenticated availability check (HEAD, no snapshot body)."""
        url = f"{self._base_url}/api/v3/raspberry/recognition-config"
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "X-Device-Token": self._device_token,
            },
            method="HEAD",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            raise _http_sync_error(exc, url=url) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise InventoryContextSyncError(
                f"backend unavailable: {exc}",
                code="INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
            ) from exc
        if status < 200 or status >= 300:
            raise InventoryContextSyncError(
                f"backend returned HTTP {status}",
                http_status=status,
                code="INVENTORY_CONTEXT_SYNC_FAILED",
            )

    def _get_json(self, url: str) -> Any:
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "X-Device-Token": self._device_token,
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise _http_sync_error(exc, url=url) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise InventoryContextSyncError(
                f"backend unavailable: {exc}",
                code="INVENTORY_CONTEXT_UNAVAILABLE_OFFLINE",
            ) from exc
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InventoryContextSyncError("backend returned invalid JSON") from exc


def _http_sync_error(exc: urllib.error.HTTPError, *, url: str) -> InventoryContextSyncError:
    status = int(exc.code)
    if status in {401, 403}:
        code = (
            "INVENTORY_CONTEXT_AUTH_FAILED"
            if status == 401
            else "INVENTORY_CONTEXT_FORBIDDEN"
        )
        return InventoryContextSyncError(
            f"backend returned HTTP {status}",
            http_status=status,
            code=code,
        )
    if status == 404:
        code = (
            "INVENTORY_NOT_FOUND"
            if "/recognition-config" in url
            else "CLIENT_NOT_FOUND"
        )
        return InventoryContextSyncError(
            f"backend returned HTTP {status}",
            http_status=status,
            code=code,
        )
    return InventoryContextSyncError(
        f"backend returned HTTP {status}",
        http_status=status,
        code="INVENTORY_CONTEXT_SYNC_FAILED",
    )


def _inventory_entries_equivalent(
    left: InventoryListEntry,
    right: InventoryListEntry,
) -> bool:
    return (
        left.inventory_id == right.inventory_id
        and left.name == right.name
        and (left.client_id or "").strip() == (right.client_id or "").strip()
        and left.status == right.status
    )


def _require_inventory_list_string(field: str, value: Any) -> str:
    if not isinstance(value, str):
        raise InventoryContextSyncError(
            f"inventory list item field {field} must be a string",
            code="INVENTORY_LIST_MALFORMED",
        )
    stripped = value.strip()
    if not stripped:
        raise InventoryContextSyncError(
            f"inventory list item field {field} must be non-empty",
            code="INVENTORY_LIST_MALFORMED",
        )
    return stripped


def _validate_inventory_list_page_footer(
    data: dict[str, Any],
) -> tuple[bool | None, str | None]:
    has_more_raw = data.get("has_more")
    has_more: bool | None = None
    if "has_more" in data:
        if not isinstance(has_more_raw, bool):
            raise InventoryContextSyncError(
                "inventory list has_more must be a boolean when present",
                code="INVENTORY_LIST_PAGINATION_MALFORMED",
            )
        has_more = has_more_raw

    next_cursor_raw = data.get("next_cursor")
    next_cursor: str | None = None
    if "next_cursor" in data and next_cursor_raw is not None:
        if not isinstance(next_cursor_raw, str):
            raise InventoryContextSyncError(
                "inventory list next_cursor must be a string when present",
                code="INVENTORY_LIST_PAGINATION_MALFORMED",
            )
        stripped = next_cursor_raw.strip()
        if not stripped:
            raise InventoryContextSyncError(
                "inventory list next_cursor must be non-empty when present",
                code="INVENTORY_LIST_PAGINATION_MALFORMED",
            )
        next_cursor = stripped

    if has_more is True and next_cursor is None:
        raise InventoryContextSyncError(
            "inventory list has_more=true requires next_cursor",
            code="INVENTORY_LIST_PAGINATION_CONFLICT",
        )
    if has_more is False and next_cursor is not None:
        raise InventoryContextSyncError(
            "inventory list has_more=false cannot include next_cursor",
            code="INVENTORY_LIST_PAGINATION_CONFLICT",
        )
    return has_more, next_cursor


def _inventory_list_entry(
    row: Any,
    *,
    expected_client_id: str | None = None,
) -> InventoryListEntry:
    if not isinstance(row, dict):
        raise InventoryContextSyncError(
            "inventory list item must be an object",
            code="INVENTORY_LIST_MALFORMED",
        )
    for key in ("id", "name", "client_id", "status"):
        if key not in row:
            raise InventoryContextSyncError(
                f"inventory list item missing required field {key}",
                code="INVENTORY_LIST_MALFORMED",
            )
    inventory_id = _require_inventory_list_string("id", row["id"])
    name = _require_inventory_list_string("name", row["name"])
    client_id = _require_inventory_list_string("client_id", row["client_id"])
    status = _require_inventory_list_string("status", row["status"])
    if expected_client_id:
        wanted = expected_client_id.strip()
        if client_id != wanted:
            raise InventoryContextSyncError(
                f"inventory list item client_id mismatch for {inventory_id}",
                code="INVENTORY_LIST_CLIENT_MISMATCH",
            )
    return InventoryListEntry(
        inventory_id=inventory_id,
        name=name,
        client_id=client_id,
        status=status,
    )


def validate_inventory_list_fetch(
    *,
    client_id: str,
    fetch: InventoryListFetchResult,
) -> InventoryListFetchResult:
    wanted = (client_id or "").strip()
    items: list[InventoryListEntry] = []
    for entry in fetch.items:
        if entry.client_id and entry.client_id.strip() != wanted:
            raise InventoryContextSyncError(
                f"inventory list contains foreign client row {entry.inventory_id}",
                code="INVENTORY_LIST_CLIENT_MISMATCH",
            )
        items.append(entry)
    return InventoryListFetchResult(items=tuple(items), complete=fetch.complete)
