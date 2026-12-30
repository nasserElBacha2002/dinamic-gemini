"""Central HTTP mapping for local inventory package import errors."""

from src.api.errors import mapped_http_exception
from src.api.errors.structured_api_http import StructuredApiHttpError
from src.domain.local_inventory_package.errors import (
    PACKAGE_NOT_FOUND,
    LocalInventoryPackageImportError,
)


def test_supplier_ambiguous_maps_to_422_with_code() -> None:
    exc = LocalInventoryPackageImportError(
        "DINAMIC_SCANNER_TXT_SUPPLIER_AMBIGUOUS",
        "Multiple client suppliers exist; specify supplier explicitly before creating aisles",
    )
    mapped = mapped_http_exception(exc)
    assert isinstance(mapped, StructuredApiHttpError)
    assert mapped.status_code == 422
    assert mapped.error_code == "DINAMIC_SCANNER_TXT_SUPPLIER_AMBIGUOUS"


def test_package_not_found_maps_to_404() -> None:
    exc = LocalInventoryPackageImportError(PACKAGE_NOT_FOUND, "Package not found for export_id")
    mapped = mapped_http_exception(exc)
    assert isinstance(mapped, StructuredApiHttpError)
    assert mapped.status_code == 404
