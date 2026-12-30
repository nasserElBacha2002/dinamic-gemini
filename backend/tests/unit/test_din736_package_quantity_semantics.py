"""DIN-736: quantity, quantity_status, and label_id from scanner results.csv / ZIP."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone

from src.application.services.local_csv_parser import parse_local_csv
from src.application.services.local_inventory_package_parser import (
    parse_local_inventory_package,
)
from tests.unit.test_local_inventory_package import HEADERS, JPEG_BYTES

NOW = datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc)
LATE_PHOTO_ID = "photo-late"


def _din736_csv_bytes(
    *,
    detection_status: str = "RESOLVED",
    requires_review: str = "false",
    error_code: str = "",
    quantity: str = "2",
    quantity_status: str = "PRESENT",
    label_id: str = "6YD0S6WVMM",
) -> bytes:
    headers = HEADERS + ("label_id",)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\r\n")
    writer.writeheader()
    writer.writerow(
        {
            "schema_version": "1.1",
            "export_id": "export-din736",
            "exported_at": "2026-08-04T10:00:00Z",
            "device_id": "device-1",
            "inventory_id": "inventory-1",
            "aisle_id": "aisle-1",
            "capture_session_id": "session-1",
            "capture_photo_id": LATE_PHOTO_ID,
            "client_file_id": LATE_PHOTO_ID,
            "capture_order": "1",
            "captured_at": "2026-08-04T09:59:00Z",
            "position_code": "A-01",
            "internal_code": "SKU-736",
            "quantity": quantity,
            "quantity_status": quantity_status,
            "detection_status": detection_status,
            "source": "LOCAL_CODE_SCAN",
            "requires_review": requires_review,
            "error_code": error_code,
            "notes": "",
            "label_id": label_id,
        }
    )
    return output.getvalue().encode("utf-8")


def _build_late_association_zip() -> bytes:
    csv_bytes = _din736_csv_bytes(
        detection_status="RESOLVED",
        requires_review="true",
        error_code="PHOTO_ASSOCIATION_LATE",
    )
    photo_bytes = JPEG_BYTES
    sha = hashlib.sha256(photo_bytes).hexdigest()
    file_name = f"0001_{LATE_PHOTO_ID}.jpg"
    manifest = {
        "package_kind": "DINAMIC_LOCAL_AISLE_EXPORT",
        "package_version": 2,
        "status": "COMPLETE",
        "schema_version": "1.1",
        "export_id": "export-din736",
        "exported_at": "2026-08-04T10:00:00Z",
        "inventory_id": "inventory-1",
        "aisle_id": "aisle-1",
        "capture_session_id": "session-1",
        "freeze_id": "revision-a",
        "freeze_generation": 1,
        "expected_photo_count": 1,
        "included_photo_count": 1,
        "csv_checksum_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "checksum_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "checksum_algorithm": "sha256",
        "package_checksum_sha256": "din736-pkg",
        "photos": [
            {
                "capture_photo_id": LATE_PHOTO_ID,
                "client_file_id": LATE_PHOTO_ID,
                "sequence_number": 1,
                "file_name": file_name,
                "mime_type": "image/jpeg",
                "size_bytes": len(photo_bytes),
                "sha256": sha,
                "width": 1,
                "height": 1,
                "asset_variant": "ORIGINAL",
                "association_state": "LATE_POTENTIALLY_INCORRECT",
            }
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("results.csv", csv_bytes)
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr(f"photos/{file_name}", photo_bytes)
    return buf.getvalue()


def test_parse_local_csv_reads_quantity_label_and_status() -> None:
    parsed = parse_local_csv(_din736_csv_bytes(quantity="", quantity_status="MISSING"))
    row = parsed.rows[0]
    assert row.quantity is None
    assert row.values["quantity_status"] == "MISSING"
    assert row.values["label_id"] == "6YD0S6WVMM"
    assert row.requires_review is False

    productive = parse_local_csv(_din736_csv_bytes())
    prod_row = productive.rows[0]
    assert prod_row.quantity == 2
    assert prod_row.values["quantity_status"] == "PRESENT"
    assert prod_row.values["label_id"] == "6YD0S6WVMM"


def test_package_parser_accepts_late_photo_with_review_csv_row() -> None:
    package = parse_local_inventory_package(_build_late_association_zip())
    assert package.export_id == "export-din736"
    assert package.photos[0].capture_photo_id == LATE_PHOTO_ID
    csv_doc = parse_local_csv(package.csv_bytes)
    csv_row = csv_doc.rows[0]
    assert csv_row.values["detection_status"] == "RESOLVED"
    assert csv_row.values["error_code"] == "PHOTO_ASSOCIATION_LATE"
    assert csv_row.requires_review is True
    assert csv_row.quantity == 2
    assert csv_row.values["label_id"] == "6YD0S6WVMM"
