"""Regression: ZIP identity validation must leave stream at offset 0 for preview."""

from __future__ import annotations

import io
from tempfile import SpooledTemporaryFile

import pytest

from src.application.services.local_inventory_package_parser import (
    LocalInventoryPackageTransferExpectations,
    parse_local_inventory_package,
    validate_local_inventory_package_zip_identity,
)
from tests.unit.test_local_inventory_package import _build_zip


def test_validate_identity_rewinds_spooled_tempfile_for_second_parse() -> None:
    zip_bytes = _build_zip(export_id="exp-stream-1")
    spooled: SpooledTemporaryFile[bytes] = SpooledTemporaryFile(max_size=512 * 1024, mode="w+b")
    spooled.write(zip_bytes)
    spooled.seek(0)
    expectations = LocalInventoryPackageTransferExpectations(
        export_id="exp-stream-1",
        inventory_id="inventory-1",
        target_inventory_id="inventory-1",
        package_checksum_sha256="abc",
    )
    validate_local_inventory_package_zip_identity(spooled, expectations=expectations)
    assert spooled.tell() == 0
    second = parse_local_inventory_package(spooled)
    assert second.export_id == "exp-stream-1"


def test_validate_identity_rewinds_bytesio() -> None:
    zip_bytes = _build_zip(export_id="exp-stream-2")
    buf = io.BytesIO(zip_bytes)
    expectations = LocalInventoryPackageTransferExpectations(
        export_id="exp-stream-2",
        inventory_id="inventory-1",
        target_inventory_id="inventory-1",
        package_checksum_sha256="abc",
    )
    validate_local_inventory_package_zip_identity(buf, expectations=expectations)
    assert buf.tell() == 0
    assert parse_local_inventory_package(buf).inventory_id == "inventory-1"