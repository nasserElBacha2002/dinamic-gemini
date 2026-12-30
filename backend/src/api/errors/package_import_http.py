"""HTTP mapping for local inventory package import errors (ZIP confirm/preview)."""

from __future__ import annotations

from src.api.errors.structured_api_http import StructuredApiHttpError
from src.domain.local_inventory_package.errors import (
    PACKAGE_EXPORT_CONFLICT,
    PACKAGE_IMPORT_DISABLED,
    PACKAGE_NOT_FOUND,
    LocalInventoryPackageImportError,
)

_NOT_FOUND_CODES = frozenset(
    {
        PACKAGE_IMPORT_DISABLED,
        PACKAGE_NOT_FOUND,
        "INVENTORY_NOT_FOUND",
        "PACKAGE_AISLE_NOT_FOUND",
    }
)
_CONFLICT_CODES = frozenset({PACKAGE_EXPORT_CONFLICT, "LOCAL_CSV_SECONDARY_CONFLICT"})
_TOO_LARGE_CODES = frozenset({"PACKAGE_UNCOMPRESSED_TOO_LARGE", "PACKAGE_FILE_TOO_LARGE"})


def package_import_http_status(code: str) -> int:
    normalized = (code or "").strip()
    if normalized in _NOT_FOUND_CODES:
        return 404
    if normalized in _CONFLICT_CODES:
        return 409
    if normalized in _TOO_LARGE_CODES:
        return 413
    return 422


def package_import_http_exception(
    exc: LocalInventoryPackageImportError,
) -> StructuredApiHttpError:
    return StructuredApiHttpError(
        package_import_http_status(exc.code),
        error_code=exc.code,
        detail=str(exc),
    )


def raise_package_import_error(exc: LocalInventoryPackageImportError) -> None:
    raise package_import_http_exception(exc) from exc
