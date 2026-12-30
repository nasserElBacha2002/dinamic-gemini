"""API schemas for local inventory ZIP package import."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from src.api.schemas.local_csv_import_schemas import LocalCsvImportResponse


class ConfirmLocalInventoryPackageRequest(BaseModel):
    export_id: str = Field(..., min_length=1)
    conflict_policy: Literal["SKIP", "REJECT"] = "SKIP"
    client_supplier_id: str | None = Field(default=None, min_length=1)


class LocalInventoryPackageRawEventResponse(BaseModel):
    event_id: str
    sequence: int
    scanner_sequence: int | None = None
    received_at_utc: str
    record_type: str
    payload_bytes_b64: str
    payload_text: str | None = None
    payload_utf8_valid: bool
    payload_sha256: str
    transport_kind: str | None = None
    transport_detail: str | None = None
    classification: str | None = None
    accepted: bool | None = None
    capture_photo_id: str | None = None
    photo_status: str
    recognition_error: str | None = None


class LocalInventoryPackagePhotoResponse(BaseModel):
    capture_photo_id: str
    client_file_id: str
    sequence_number: int | None
    file_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    width: int | None
    height: int | None
    asset_variant: str
    source_asset_id: str | None = None


class LocalInventoryPackageResponse(BaseModel):
    package_id: str
    export_id: str
    inventory_id: str
    aisle_code: str | None = None
    aisle_will_be_created: bool = False
    manifest_client_supplier_id: str | None = None
    csv_import_id: str
    package_kind: str
    package_version: int
    status: str
    expected_photo_count: int
    included_photo_count: int
    package_checksum_sha256: str | None
    csv_checksum_sha256: str
    aisle_id: str | None
    capture_session_id: str | None
    freeze_id: str | None
    duplicate: bool = False
    created_at: datetime
    confirmed_at: datetime | None = None
    confirmed_by_user_id: str | None = None
    photos: list[LocalInventoryPackagePhotoResponse]
    csv_import: LocalCsvImportResponse | None = None
    raw_event_count: int = 0
    raw_events_checksum_sha256: str | None = None
    raw_events: list[LocalInventoryPackageRawEventResponse] = Field(default_factory=list)
